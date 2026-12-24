import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from json_repair import loads as repair_json_loads

from . import kept_recipes
from .api_client import MealieApiClient
from .atomic_write import atomic_write_text
from .categorize_preview import PROMPT_VERSION, SuggestionCache, digest, load_preview, save_preview
from .config import env_or_config, require_float, require_int
from .recipe_text_cache import stamp
from .reporting import Progress, emit_items, emit_summary, load_apply_plan

RUN_ID_ENV = "COOKDEX_RUN_ID"


class ProviderUnavailableError(RuntimeError):
    """Raised when an AI provider rejects or cannot complete requests.

    Signals the caller to abort immediately rather than retrying further.
    """


def parse_json_response(result_text):
    """Parse JSON from an LLM response with progressive cleaning stages."""
    if not result_text or not isinstance(result_text, str):
        return None

    trimmed = result_text.strip()

    # Stage 0: try raw text directly (fast path for well-formed responses).
    result = _parse_stage(trimmed, repair=True)
    if result is not None:
        return result

    # Stage 1: strip markdown code fences.
    defenced = re.sub(r"^```(?:json)?\s*\n?", "", trimmed, count=1, flags=re.IGNORECASE)
    defenced = re.sub(r"\n?\s*```\s*$", "", defenced).strip()
    if defenced != trimmed:
        result = _parse_stage(defenced, repair=True)
        if result is not None:
            return result

    # Stage 2: extract outermost JSON array/object from surrounding prose.
    text = defenced
    extracted = _extract_json_block(text)
    if extracted is not None and extracted != text:
        result = _parse_stage(extracted, repair=True)
        if result is not None:
            return result
        text = extracted

    # Stage 3: fix smart (curly) double quotes and trailing commas.
    cleaned = _fix_smart_quotes(text)
    cleaned = re.sub(r",(\s*[\]}])", r"\1", cleaned)
    result = _parse_stage(cleaned, repair=True)
    if result is not None:
        return result

    # Stage 4: quote bare keys and replace single-quoted strings.
    fixed = _replace_single_quoted_strings(_quote_bare_keys(cleaned))
    if fixed != cleaned:
        result = _parse_stage(fixed, repair=True)
        if result is not None:
            return result

    # Stage 5: attempt to repair truncated JSON.
    repaired = _repair_truncated_json(fixed)
    if repaired is not None:
        result = _parse_stage(repaired)
        if result is not None:
            return result

    # Ollama can stop mid-object when num_predict is too low. Preserve any
    # complete top-level array entries so batch fallback can re-query the rest.
    salvaged = _salvage_complete_array_prefix(fixed)
    if salvaged is not None:
        result = _parse_stage(salvaged)
        if result is not None:
            return result

    return None


def _try_json_loads(text):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


def _try_json_repair_loads(text):
    try:
        parsed = repair_json_loads(text)
    except Exception:
        return None
    if parsed == "":
        return None
    if not _json_repair_result_is_plausible(parsed):
        return None
    return parsed


def _has_meaningful_json_value(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def _json_repair_item_is_plausible(value):
    if not isinstance(value, dict):
        return False
    return any(_has_meaningful_json_value(item) for item in value.values())


def _json_repair_result_is_plausible(parsed):
    if isinstance(parsed, dict):
        return _json_repair_item_is_plausible(parsed)
    if isinstance(parsed, list):
        return bool(parsed) and all(_json_repair_item_is_plausible(item) for item in parsed)
    return False


def _balanced_json_delimiters(text):
    stack = []
    quote_char = None
    escape_next = False
    pairs = {"[": "]", "{": "}"}

    for ch in text:
        if escape_next:
            escape_next = False
            continue
        if quote_char:
            if ch == "\\":
                escape_next = True
            elif ch == quote_char:
                quote_char = None
            continue
        if ch in ("'", '"'):
            quote_char = ch
            continue
        if ch in pairs:
            stack.append(pairs[ch])
            continue
        if ch in ("]", "}"):
            if not stack or stack[-1] != ch:
                return False
            stack.pop()

    return not stack and quote_char is None


def _should_attempt_json_repair(text):
    stripped = text.strip()
    if not stripped or stripped[0] not in ("[", "{"):
        return False
    return _balanced_json_delimiters(stripped)


def _unwrap_if_needed(parsed):
    """Turn the shapes models answer in into the list of entries callers expect.

    Handles OpenAI json_object mode returning {"results": [...]} instead of
    [...], and a lone entry for one recipe ({"slug": ..., ...}) instead of a
    list holding it, which models often send when asked about one recipe.
    """
    if isinstance(parsed, dict) and len(parsed) == 1:
        value = next(iter(parsed.values()))
        if isinstance(value, list):
            return value
    if isinstance(parsed, dict) and "slug" in parsed:
        return [parsed]
    return parsed


def _parse_stage(text, *, repair=False):
    result = _try_json_loads(text)
    if result is not None:
        return _unwrap_if_needed(result)
    if repair and _should_attempt_json_repair(text):
        result = _try_json_repair_loads(text)
        if result is not None:
            return _unwrap_if_needed(result)
    return None


def _chars_outside_strings(text, start):
    """Yield (index, char) from ``start`` on, skipping JSON strings and their quotes."""
    in_string = False
    escape_next = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        yield i, ch


def _extract_json_block(text):
    """Find the outermost JSON array or object using bracket-depth counting.

    Tries array first. If the first JSON-significant character is '[' but the
    array is incomplete (truncated), returns None so truncation repair can run.
    """
    first_bracket = text.find("[")
    first_brace = text.find("{")

    pairs = [("[", "]"), ("{", "}")]
    # If '[' appears before '{', only try array extraction so truncated arrays
    # are not short-circuited by a complete inner object.
    if first_bracket != -1 and (first_brace == -1 or first_bracket < first_brace):
        pairs = [("[", "]")]

    for open_char, close_char in pairs:
        start = text.find(open_char)
        if start == -1:
            continue
        depth = 0
        for i, ch in _chars_outside_strings(text, start):
            if ch == open_char:
                depth += 1
            elif ch == close_char:
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None


def _fix_smart_quotes(text):
    """Replace curly double-quotes with straight double-quotes.

    Single curly quotes (apostrophes) are left alone to avoid corrupting values.
    """
    return text.replace("\u201c", '"').replace("\u201d", '"')


def _quote_bare_keys(text):
    """Quote unquoted JSON object keys without corrupting already-quoted keys."""
    return re.sub(r'(?<=[{\[,])\s*(\w+)\s*:', r' "\1":', text)


def _replace_single_quoted_strings(text):
    """Replace single-quoted JSON strings with double-quoted ones."""
    return re.sub(r"'((?:[^'\\]|\\.)*)'", r'"\1"', text)


def _repair_truncated_json(text):
    """Close unclosed brackets/braces in JSON truncated by token limits."""
    if not text or text[0] not in ("[", "{"):
        return None

    stack = []
    in_string = False
    escape_next = False

    for ch in text:
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in ("[", "{"):
            stack.append("]" if ch == "[" else "}")
        elif ch in ("]", "}"):
            if stack and stack[-1] == ch:
                stack.pop()

    if not stack:
        return None  # already balanced

    # Trim back to last complete value boundary if we're mid-string.
    base = text
    if in_string:
        last_quote = base.rfind('"')
        if last_quote >= 0:
            base = base[:last_quote]

    base = base.rstrip().rstrip(",")
    return base + "".join(reversed(stack))


def _salvage_complete_array_prefix(text):
    """Return a JSON array containing complete top-level items before truncation."""
    if not text:
        return None

    start = text.find("[")
    if start == -1:
        return None

    depth = 0
    last_item_end = None

    for i, ch in _chars_outside_strings(text, start):
        if ch in ("[", "{"):
            depth += 1
            continue
        if ch == "}":
            if depth <= 0:
                return None
            depth -= 1
            if depth == 1:
                last_item_end = i + 1
            continue
        if ch == "]":
            if depth == 1:
                return None
            if depth <= 0:
                return None
            depth -= 1

    if last_item_end is None:
        return None

    return text[start:last_item_end].rstrip().rstrip(",") + "]"


class MealieCategorizer:
    def __init__(
        self,
        mealie_url,
        mealie_api_key,
        batch_size,
        max_workers,
        replace_existing,
        cache_file,
        query_text,
        provider_name,
        target_mode="missing-either",
        tag_max_name_length=24,
        tag_min_usage=0,
        dry_run=False,
        inter_request_delay=0.0,
        provider_heartbeat_seconds=None,
        max_recipes=None,
    ):
        self.mealie_url = mealie_url.rstrip("/")
        self.batch_size = batch_size
        self.max_workers = max_workers
        self.replace_existing = replace_existing
        self.cache_file = Path(cache_file)
        self.query_text = query_text
        self.provider_name = provider_name
        self.target_mode = target_mode
        self.tag_max_name_length = tag_max_name_length
        self.tag_min_usage = tag_min_usage
        self.dry_run = dry_run
        self.inter_request_delay = inter_request_delay
        self.max_recipes = max_recipes if max_recipes and max_recipes > 0 else None
        if provider_heartbeat_seconds is None:
            provider_heartbeat_seconds = env_or_config(
                "AI_BATCH_HEARTBEAT_SECONDS",
                30,
                float,
            )
        self.provider_heartbeat_seconds = max(
            0.0,
            require_float(provider_heartbeat_seconds, "categorizer.provider_heartbeat_seconds"),
        )
        self.query_retries = max(
            1,
            require_int(
                env_or_config("QUERY_RETRIES", 3, int),
                "categorizer.query_retries",
            ),
        )
        self.query_retry_base_seconds = require_float(
            env_or_config("QUERY_RETRY_BASE_SECONDS", 1.25, float),
            "categorizer.query_retry_base_seconds",
        )
        # All Mealie traffic goes through the shared client (auth, retries,
        # pagination, the tools route fallback).
        self.client = MealieApiClient(base_url=self.mealie_url, api_key=mealie_api_key)

        self.progress = {"done": 0, "total": 0, "start": time.time()}
        self.progress_lock = threading.Lock()
        self.progress_stop_event = threading.Event()
        self.cache_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.stats_lock = threading.Lock()
        self._throttle_lock = threading.Lock()
        self._last_request_time = 0.0
        self.cache_enabled = True
        self._provider_unavailable = False
        self._consecutive_failures = 0
        self._consecutive_failure_limit = 3
        self.stats = {
            "query_retry_warnings": 0,
            "query_failures": 0,
            "excluded_tag_candidates": 0,
            "cached_skipped": 0,
            "batch_parse_failures": 0,
            "fallback_batches": 0,
            "per_recipe_fallback_attempts": 0,
            "per_recipe_no_classification": 0,
            "unknown_slug_count": 0,
            "model_missing_entry_count": 0,
            "recipes_updated": 0,
            "recipes_planned": 0,
            "recipes_no_change": 0,
            "update_failures": 0,
            "batch_crashes": 0,
            "batch_crash_recipes": 0,
            "categories_added": 0,
            "tags_added": 0,
            "tools_added": 0,
            "suggestions_reused": 0,
            "skipped_since_preview": 0,
        }
        self.cache = self.load_cache()
        # AI answers by prompt input, so a re-run (e.g. applying after a
        # preview) doesn't pay for the same answer twice. See categorize_preview.
        suggestion_name = "suggestions_" + self.cache_file.name.removeprefix("results_")
        self.suggestions = SuggestionCache(self.cache_file.with_name(suggestion_name), log=self.log)
        self.lists_key = None
        self._reviewing = False
        self.items_lock = threading.Lock()
        self.items = []
        self.preview_items = []

    def load_cache(self):
        if self.cache_file.exists():
            try:
                with self.cache_file.open("r", encoding="utf-8") as f:
                    try:
                        return json.load(f)
                    except Exception:
                        return {}
            except OSError as exc:
                self.cache_enabled = False
                self.log(f"[warn] Cache disabled: cannot read '{self.cache_file}': {exc}")
                return {}
        return {}

    def save_cache(self):
        if not self.cache_enabled:
            return
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            # Saved after every recipe, and only decides what to skip: not worth a disk sync.
            atomic_write_text(self.cache_file, json.dumps(self.cache, indent=2), durable=False)
        except OSError as exc:
            self.cache_enabled = False
            self.log(f"[warn] Cache disabled: cannot write '{self.cache_file}': {exc}")

    def set_progress_total(self, total):
        with self.progress_lock:
            self.progress.update(total=total, done=0, start=time.time())
        self.progress_stop_event.clear()

    def advance_progress(self, count):
        if not count:
            return
        with self.progress_lock:
            self.progress["done"] += count

    def progress_snapshot(self):
        with self.progress_lock:
            return self.progress["done"], self.progress["total"], self.progress["start"]

    def increment_stat(self, key, amount=1):
        if amount == 0:
            return
        with self.stats_lock:
            self.stats[key] = self.stats.get(key, 0) + amount

    def stats_snapshot(self):
        with self.stats_lock:
            return dict(self.stats)

    def reset_stats(self):
        with self.stats_lock:
            for key in self.stats:
                self.stats[key] = 0

    def log(self, message):
        with self.print_lock:
            print(message, flush=True)

    def render_progress_line(self, done, total, start_time):
        elapsed = max(time.time() - start_time, 1e-9)
        rate = done / elapsed
        remaining = (max(total - done, 0) / rate) if rate else float("inf")
        eta = f"{(remaining / 60):.1f} min" if rate else "inf min"
        return f"[info] {done}/{total} ({rate:.2f}/s) ETA: {eta}"

    @staticmethod
    def _format_wait_duration(seconds):
        seconds = max(0.0, seconds)
        if seconds < 60:
            return f"{seconds:.0f}s"
        minutes = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{minutes}m {secs:02d}s"

    def _provider_label(self):
        name = str(self.provider_name or "").strip()
        return name.split(" (", 1)[0] if name else "AI provider"

    @staticmethod
    def _batch_label(batch_number=None, batch_total=None):
        if batch_number is not None and batch_total is not None:
            return f"Batch {batch_number}/{batch_total}"
        return "Batch"

    def _start_provider_heartbeat(self, batch_label, recipe_count, started_at):
        if self.provider_heartbeat_seconds <= 0:
            return None, None

        stop_event = threading.Event()
        provider = self._provider_label()
        if provider.lower() == "ollama":
            wait_note = "This is normal for local Ollama batches; progress updates when this batch returns."
        else:
            wait_note = "The provider request is still in flight; progress updates when this batch returns."

        def report_waiting():
            while not stop_event.wait(self.provider_heartbeat_seconds):
                elapsed = self._format_wait_duration(time.time() - started_at)
                done, total, _ = self.progress_snapshot()
                self.log(
                    f"[info] {batch_label} still waiting on {provider} after {elapsed}; "
                    f"{recipe_count} recipe(s) in flight; completed {done}/{total}. "
                    f"{wait_note}"
                )

        thread = threading.Thread(target=report_waiting, daemon=True)
        thread.start()
        return stop_event, thread

    @staticmethod
    def _stop_provider_heartbeat(stop_event, thread):
        if stop_event is not None:
            stop_event.set()
        if thread is not None:
            thread.join(timeout=1)

    def eta_reporter(self):
        last_done = -1
        while True:
            if self.progress_stop_event.is_set():
                break
            done, total, start_time = self.progress_snapshot()
            if total == 0:
                break
            if done != last_done:
                self.log(self.render_progress_line(done, total, start_time))
                last_done = done
            if done >= total:
                break
            self.progress_stop_event.wait(5)

    def print_summary(self):
        done, total, start_time = self.progress_snapshot()
        elapsed = max(time.time() - start_time, 1e-9)
        rate = done / elapsed if elapsed else 0.0
        stats = self.stats_snapshot()
        summary = {
            "__title__": "AI Categorizer",
            "Recipes Processed": f"{done}/{total}",
            "Updated": stats["recipes_updated"],
            "Planned": stats["recipes_planned"],
            "Unchanged": stats["recipes_no_change"],
            "Cached Skipped": stats["cached_skipped"],
            "Suggestions Reused": stats["suggestions_reused"],
            "Skipped Since Preview": stats["skipped_since_preview"],
            "Unclassified": stats["per_recipe_no_classification"],
            "Categories Added": stats["categories_added"],
            "Tags Added": stats["tags_added"],
            "Tools Added": stats["tools_added"],
            "Update Failures": stats["update_failures"],
            "Crashed Batches": stats["batch_crashes"],
            "Recipes In Crashed Batches": stats["batch_crash_recipes"],
            "Retries": stats["query_retry_warnings"],
            "Exhausted Queries": stats["query_failures"],
            "Batch Parse Failures": stats["batch_parse_failures"],
            "Fallback Batches": stats["fallback_batches"],
            "Per-Recipe Fallbacks": stats["per_recipe_fallback_attempts"],
            "Unknown Slugs": stats["unknown_slug_count"],
            "Model Missing Entries": stats["model_missing_entry_count"],
            "Excluded Tag Candidates": stats["excluded_tag_candidates"],
            "Duration": f"{(elapsed / 60):.1f} min",
            "Avg Rate": f"{rate:.2f}/s",
        }
        if stats.get("changed_during_run"):
            summary["Changed During Run"] = stats["changed_during_run"]
        unclassified = stats["per_recipe_no_classification"]
        if unclassified:
            # The run still finishes, but shows that it didn't do all of it.
            summary["__warning__"] = (
                f"{unclassified} recipe{'s' if unclassified != 1 else ''} couldn't be classified: "
                f"the AI's answers for {'them' if unclassified != 1 else 'it'} couldn't be used. "
                "Run it again, or try another model."
            )
        emit_summary(summary)

    def with_details(self, recipes):
        """Full recipes (ingredients, description) for the prompt; the list has neither.

        A recipe that can't be opened comes back as the very object the list
        had (an opened one is always a new dict), so a caller can tell.
        """
        if not recipes:
            return recipes
        progress = Progress("Reading recipe details", len(recipes))

        def fetch(recipe):
            try:
                full = self.client.get_recipe(recipe["slug"])
            except Exception:
                full = None
            progress.advance()
            return {**recipe, **full} if isinstance(full, dict) else recipe

        with ThreadPoolExecutor(max_workers=8) as pool:
            return list(pool.map(fetch, recipes))

    def get_all_recipes(self):
        return self.client.get_recipes(per_page=1000)

    def get_all_categories(self):
        return self.client.get_organizer_items("categories")

    def get_all_tags(self):
        return self.client.get_organizer_items("tags")

    @staticmethod
    def _sanitize_field(value: str, max_len: int | None = 200) -> str:
        """Strip control chars and truncate to limit prompt injection surface."""
        cleaned = re.sub(r"[\x00-\x1f\x7f]", "", str(value))
        # Collapse sequences that look like prompt injection boundaries
        cleaned = re.sub(r"(?i)(system|user|assistant)\s*:", "", cleaned)
        cleaned = re.sub(r"(?i)ignore\s+(all\s+)?previous\s+instructions", "", cleaned)
        return cleaned[:max_len]

    @classmethod
    def _ingredients_of(cls, recipe):
        # Full Mealie recipes carry recipeIngredient; "ingredients" is the older shape.
        return list(recipe.get("recipeIngredient") or recipe.get("ingredients") or [])

    @staticmethod
    def _ingredient_text(item):
        if isinstance(item, str):
            return item
        if not isinstance(item, dict):
            return ""
        food = item.get("food") if isinstance(item.get("food"), dict) else {}
        return str(item.get("display") or item.get("note") or item.get("originalText") or item.get("title") or food.get("name") or "")

    @classmethod
    def _format_recipe_lines(cls, recipes):
        lines = ""
        for recipe in recipes:
            # Never shortened: the answer is matched to the recipe by slug.
            slug = cls._sanitize_field(recipe.get("slug", ""), None)
            name = cls._sanitize_field(recipe.get("name", ""), 200)
            description = cls._sanitize_field(recipe.get("description") or "", 160)
            ingredients = ", ".join(
                text for text in (cls._sanitize_field(cls._ingredient_text(i), 100) for i in cls._ingredients_of(recipe)[:10]) if text
            )
            lines += f"\n- slug={slug} | name=\"{name}\" | about: {description} | ingredients: {ingredients}"
        return lines

    @staticmethod
    def _single_organizer_prompt(recipes, field, role, names, example, recipe_lines):
        names_text = ", ".join(names)
        return f"""
You are a food recipe {role}.

Select one or more {field} for each recipe from THIS LIST ONLY: {names_text}

Return ONLY valid JSON. [{{"slug": "recipe-slug", {example}}}]
Use empty arrays when nothing fits. No commentary.

Recipes:
{recipe_lines}""".strip()

    @classmethod
    def make_prompt(cls, recipes, category_names, tag_names, tool_names):
        categories_text = ", ".join(category_names)
        tags_text = ", ".join(tag_names)
        tools_text = ", ".join(tool_names)
        recipe_lines = cls._format_recipe_lines(recipes)
        return f"""
You are a food recipe classifier.

For each recipe below, select matching items FROM THESE LISTS ONLY:
1) Categories  2) Tags  3) Kitchen tools
Categories are the course or meal: give every recipe the one category that fits best (a second only if it
clearly belongs to two). Leave categories empty only for things that aren't dishes. Tags and tools: only
ones that clearly apply; empty is fine. Never invent names that aren't in the lists. Return ONLY valid JSON.

[{{"slug": "recipe-slug", "categories": ["Dinner"], "tags": ["Quick"], "tools": ["Cast Iron Skillet"]}}]

Categories: {categories_text}
Tags: {tags_text}
Tools: {tools_text}

Recipes:
{recipe_lines}""".strip()

    @classmethod
    def make_category_prompt(cls, recipes, category_names):
        return cls._single_organizer_prompt(
            recipes, "categories", "category selector", category_names,
            '"categories": ["Dinner"]', cls._format_recipe_lines(recipes),
        ).replace(
            "Use empty arrays when nothing fits.",
            "Give every dish the one course or meal that fits best; leave it empty only for things that aren't dishes.",
        )

    @classmethod
    def make_tag_prompt(cls, recipes, tag_names):
        return cls._single_organizer_prompt(
            recipes, "tags", "tagging assistant", tag_names,
            '"tags": ["Quick", "Weeknight"]', cls._format_recipe_lines(recipes),
        )

    @classmethod
    def make_tool_prompt(cls, recipes, tool_names):
        return cls._single_organizer_prompt(
            recipes, "tools", "kitchen tool selector", tool_names,
            '"tools": ["Dutch Oven", "Immersion Blender"]', cls._format_recipe_lines(recipes),
        )

    def get_all_tools(self):
        return self.client.list_tools()

    def _changed_since_read(self, recipe):
        """Whether Mealie changed *recipe* since this run read it (re-read just before saving).

        A recipe that can't be read again, or has no change time, counts as
        unchanged: the PATCH below then reports what happens.
        """
        before = stamp(recipe)
        if not before:
            return False
        try:
            fresh = self.client.get_recipe(recipe["slug"])
        except requests.RequestException:
            return False
        return isinstance(fresh, dict) and stamp(fresh) != before

    def _patch_recipe(self, recipe_slug, payload):
        """PATCH a recipe; returns the raw response so callers can report status.

        Raises requests.RequestException when Mealie can't be reached at all.
        """
        return kept_recipes.own_edit(
            self.client,
            recipe_slug,
            lambda: self.client.request("PATCH", f"/recipes/{recipe_slug}", json=payload, timeout=60),
            lambda response: response.json() if response.status_code == 200 else None,
        )

    def _throttle(self):
        """Enforce minimum delay between API requests across all threads."""
        if self.inter_request_delay <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            elapsed = now - self._last_request_time
            if elapsed < self.inter_request_delay:
                time.sleep(self.inter_request_delay - elapsed)
            self._last_request_time = time.monotonic()

    def safe_query_with_retry(self, prompt_text, retries=None):
        """Ask the provider and parse its JSON, asking again only when the reply
        isn't valid JSON. The provider call already retried rate limits, server
        errors and dropped connections, so no reply at all isn't asked again."""
        attempts = retries if retries is not None else self.query_retries
        for attempt in range(attempts):
            self._throttle()
            # ProviderUnavailableError propagates: no point retrying a hard quota limit.
            result = self.query_text(prompt_text)
            if not result:
                self.log("[warn] No answer from the provider after its retries.")
                break
            parsed = parse_json_response(result)
            if parsed is not None:
                return parsed
            snippet = result[:200].replace("\n", "\\n")
            if len(result) > 200:
                snippet += f"... ({len(result)} chars total)"
            self.log(f"[retry] Retry {attempt + 1}/{attempts} failed: invalid JSON in response: {snippet}")
            self.increment_stat("query_retry_warnings")
            if attempt < attempts - 1:
                sleep_for = (self.query_retry_base_seconds * (2**attempt)) + random.uniform(0, 0.75)
                time.sleep(sleep_for)
        self.increment_stat("query_failures")
        return None

    @staticmethod
    def build_tag_usage(recipes):
        usage = {}
        for recipe in recipes:
            for tag in recipe.get("tags") or []:
                name = (tag.get("name") or "").strip()
                if name:
                    usage[name] = usage.get(name, 0) + 1
        return usage

    def filter_tag_candidates(self, tags, recipes):
        usage = self.build_tag_usage(recipes)
        noisy_phrases = ["how to make", "recipe", "without drippings", "from drippings", "from scratch"]
        candidate_names = []
        excluded = []
        for tag in tags:
            name = (tag.get("name") or "").strip()
            if not name:
                continue
            count = usage.get(name, 0)
            too_long = self.tag_max_name_length > 0 and len(name) > self.tag_max_name_length
            too_rare = self.tag_min_usage > 0 and count < self.tag_min_usage
            noisy_name = any(phrase in name.lower() for phrase in noisy_phrases)
            if too_long or too_rare or noisy_name:
                excluded.append((name, count))
                continue
            candidate_names.append(name)

        if excluded:
            preview = ", ".join(f"{name}({count})" for name, count in sorted(excluded)[:10])
            self.log(f"[info] Excluding {len(excluded)} low-quality tag candidates from prompting: {preview}")
            self.increment_stat("excluded_tag_candidates", len(excluded))

        return sorted(set(candidate_names))

    def select_targets(self, all_recipes):
        if self.replace_existing:
            return all_recipes
        if self.target_mode == "missing-categories":
            return [r for r in all_recipes if not (r.get("recipeCategory") or [])]
        if self.target_mode == "missing-tags":
            return [r for r in all_recipes if not (r.get("tags") or [])]
        if self.target_mode == "missing-tools":
            return [r for r in all_recipes if not (r.get("tools") or r.get("recipeTool") or [])]
        return [
            r
            for r in all_recipes
            if not (r.get("recipeCategory") or []) or not (r.get("tags") or []) or not (r.get("tools") or r.get("recipeTool") or [])
        ]

    def _ensure_field_for_entries(self, entries, recipes_by_slug, field, names, make_prompt_fn, alt_keys=()):
        """Fill in a missing field (tags or tools) by querying the AI with a focused prompt."""
        # Model output: skip items that aren't objects, and don't trust the slug's type.
        missing_slugs = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            slug = str(entry.get("slug") or "").strip()
            if slug and slug in recipes_by_slug and not entry.get(field):
                missing_slugs.append(slug)

        if not missing_slugs:
            return

        deduped = []
        seen = set()
        for slug in missing_slugs:
            if slug not in seen:
                seen.add(slug)
                deduped.append(recipes_by_slug[slug])

        results = self.safe_query_with_retry(make_prompt_fn(deduped, names))
        if not isinstance(results, list):
            return

        result_map = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip()
            values = item.get(field)
            for alt in alt_keys:
                if values is None:
                    values = item.get(alt)
            if slug and isinstance(values, list):
                result_map[slug] = values

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            slug = str(entry.get("slug") or "").strip()
            if slug in result_map and not (entry.get(field) or []):
                entry[field] = result_map[slug]

    def ensure_tags_for_entries(self, entries, recipes_by_slug, tag_names):
        self._ensure_field_for_entries(entries, recipes_by_slug, "tags", tag_names, self.make_tag_prompt)

    def ensure_tools_for_entries(self, entries, recipes_by_slug, tool_names):
        self._ensure_field_for_entries(entries, recipes_by_slug, "tools", tool_names, self.make_tool_prompt, alt_keys=("tool",))

    @staticmethod
    def _existing_tools(recipe):
        return list(recipe.get("tools") or recipe.get("recipeTool") or [])

    @staticmethod
    def _tool_payload_key(recipe):
        if "recipeTool" in recipe and "tools" not in recipe:
            return "recipeTool"
        return "tools"

    def _content_key(self, recipe):
        """Fingerprint of the recipe text the AI is shown (see _format_recipe_lines)."""
        return digest(self._format_recipe_lines([recipe]))

    def _suggestion_key(self, recipe):
        return digest(PROMPT_VERSION, self.provider_name, self.lists_key, self._content_key(recipe))

    @classmethod
    def _taxonomy_state(cls, recipe):
        """The recipe's current categories, tags and tools, as sorted slugs."""
        def slugs(values):
            return sorted(str(v.get("slug") or "") for v in values if isinstance(v, dict))
        return {
            "categories": slugs(recipe.get("recipeCategory") or []),
            "tags": slugs(recipe.get("tags") or []),
            "tools": slugs(cls._existing_tools(recipe)),
        }

    def remember_suggestion(self, recipe, categories, tags, tools):
        if self.lists_key and recipe.get("slug"):
            self.suggestions.put(recipe["slug"], self._suggestion_key(recipe), categories, tags, tools)

    def _record_item(self, recipe, status, added=None, error=None, suggested=None, removed=None):
        """Note one recipe's outcome for the run's results (and a preview's saved plan).

        With "Re-categorize All", ``removed`` lists what the update takes off,
        as ``{"categories": [...], "tags": [...], "tools": [...]}``.
        """
        item = {"status": status, "slug": recipe.get("slug"), "name": recipe.get("name") or recipe.get("slug")}
        for field, names in zip(("categories", "tags", "tools"), added or ([], [], [])):
            item[field] = list(names)
        if self.replace_existing:
            item["replace"] = True
            if removed is not None:
                item["removed"] = dict(zip(("categories", "tags", "tools"), (list(v) for v in removed)))
        if error:
            item["error"] = error
        with self.items_lock:
            self.items.append(item)
            if suggested is not None:
                self.preview_items.append(
                    {
                        "slug": recipe.get("slug"),
                        "content_key": self._content_key(recipe),
                        "before": self._taxonomy_state(recipe),
                        "suggested": dict(zip(("categories", "tags", "tools"), (list(v) for v in suggested))),
                    }
                )

    def update_recipe_metadata(
        self,
        recipe,
        category_names,
        tag_names,
        tool_names,
        categories_by_name,
        tags_by_name,
        tools_by_name,
    ):
        recipe_slug = recipe["slug"]
        existing_categories = [] if self.replace_existing else list(recipe.get("recipeCategory") or [])
        existing_tags = [] if self.replace_existing else list(recipe.get("tags") or [])
        existing_tools = [] if self.replace_existing else self._existing_tools(recipe)

        cat_slugs = {c.get("slug") for c in existing_categories}
        tag_slugs = {t.get("slug") for t in existing_tags}
        tool_slugs = {t.get("slug") for t in existing_tools}
        updated_categories = list(existing_categories)
        updated_tags = list(existing_tags)
        updated_tools = list(existing_tools)

        def append_matches(names, lookup, existing_set, target_list):
            changed = False
            added_names = []
            for name in names or []:
                key = name.strip().lower()
                match = lookup.get(key)
                if not match:
                    continue
                slug = match.get("slug")
                if slug in existing_set:
                    continue
                target_list.append(
                    {
                        "id": match.get("id"),
                        "name": match.get("name"),
                        "slug": slug,
                        "groupId": match.get("groupId"),
                    }
                )
                existing_set.add(slug)
                changed = True
                added_names.append(match.get("name"))
            return changed, added_names

        cats_changed, cats_added = append_matches(category_names, categories_by_name, cat_slugs, updated_categories)
        tags_changed, tags_added = append_matches(tag_names, tags_by_name, tag_slugs, updated_tags)
        tools_changed, tools_added = append_matches(tool_names, tools_by_name, tool_slugs, updated_tools)

        if not cats_changed and not tags_changed and not tools_changed:
            self.increment_stat("recipes_no_change")
            if self._reviewing:
                self._record_item(recipe, "skipped", error="Nothing new to add now.")
            self.advance_progress(1)
            return False
        added = (cats_added, tags_added, tools_added)
        removed = None
        if self.replace_existing:
            # A changed list replaces the recipe's whole list; say what that takes off.
            def taken_off(before, after, changed):
                if not changed:
                    return []
                kept = {item.get("slug") for item in after}
                return [item.get("name") for item in before if item.get("slug") not in kept]

            removed = (
                taken_off(recipe.get("recipeCategory") or [], updated_categories, cats_changed),
                taken_off(recipe.get("tags") or [], updated_tags, tags_changed),
                taken_off(self._existing_tools(recipe), updated_tools, tools_changed),
            )

        payload = {}
        if cats_changed:
            payload["recipeCategory"] = updated_categories
        if tags_changed:
            payload["tags"] = updated_tags
        if tools_changed:
            payload[self._tool_payload_key(recipe)] = updated_tools

        summary_bits = []
        if cats_changed:
            summary_bits.append(f"cats={', '.join(cats_added or [c.get('name') for c in updated_categories])}")
        if tags_changed:
            summary_bits.append(f"tags={', '.join(tags_added or [t.get('name') for t in updated_tags])}")
        if tools_changed:
            summary_bits.append(f"tools={', '.join(tools_added or [t.get('name') for t in updated_tools])}")

        detail = "; ".join(summary_bits)

        if self.dry_run:
            self.log(f"[plan] {recipe_slug}: {detail}")
            self.increment_stat("recipes_planned")
            self.increment_stat("categories_added", len(cats_added))
            self.increment_stat("tags_added", len(tags_added))
            self.increment_stat("tools_added", len(tools_added))
            self._record_item(recipe, "planned", added, suggested=(category_names or [], tag_names or [], tool_names or []), removed=removed)
            self.advance_progress(1)
            return True

        if not self._reviewing and self._changed_since_read(recipe):
            # Someone edited it in Mealie while the AI was thinking; the lists
            # above came from the older copy, so saving them would undo that.
            self.log(f"[skip] {recipe_slug}: changed in Mealie during the run; left alone.")
            self.increment_stat("changed_during_run")
            self._record_item(recipe, "skipped", added, error="Changed in Mealie during the run.", removed=removed)
            self.advance_progress(1)
            return False

        try:
            response = self._patch_recipe(recipe_slug, payload)
        except requests.RequestException as exc:
            # One unreachable PATCH is one failed recipe, not a crashed batch.
            self.log(f"[error] Update failed '{recipe_slug}': {exc}")
            self.increment_stat("update_failures")
            self._record_item(recipe, "error", added, error="Mealie couldn't be reached.", removed=removed)
            self.advance_progress(1)
            return False
        if response.status_code == 403:
            self.log(
                f"[warn] PATCH '{recipe_slug}' returned 403 (Mealie slug-mismatch bug: "
                f"stored slug differs from name-derived slug; see mealie#4915)"
            )
            self.increment_stat("update_failures")
            self._record_item(recipe, "error", added, error="Mealie refused the update (its slug doesn't match its name).", removed=removed)
            self.advance_progress(1)
            return False
        if response.status_code != 200:
            self.log(f"[error] Update failed '{recipe_slug}': {response.status_code} {response.text}")
            self.increment_stat("update_failures")
            self._record_item(recipe, "error", added, error=f"Mealie answered {response.status_code}.", removed=removed)
            self.advance_progress(1)
            return False

        self.increment_stat("recipes_updated")
        self._record_item(recipe, "applied", added, removed=removed)
        self.increment_stat("categories_added", len(cats_added))
        self.increment_stat("tags_added", len(tags_added))
        self.increment_stat("tools_added", len(tools_added))
        self.advance_progress(1)
        done, total, _ = self.progress_snapshot()
        self.log(f"[ok] {done}/{total} {recipe_slug} {detail}")

        with self.cache_lock:
            self.cache[recipe_slug] = {
                "categories": [c.get("name") for c in updated_categories],
                "tags": [t.get("name") for t in updated_tags],
                "tools": [t.get("name") for t in updated_tools],
            }
            self.save_cache()
        return True

    @staticmethod
    def batch_recipes(recipes, size):
        for i in range(0, len(recipes), size):
            yield recipes[i : i + size]

    @staticmethod
    def normalize_name_list(value):
        if isinstance(value, str):
            return [item.strip() for item in re.split(r"[;,]", value) if item.strip()]
        if isinstance(value, list):
            normalized = []
            for item in value:
                text = str(item).strip()
                if text:
                    normalized.append(text)
            return normalized
        return []

    def extract_entry_for_slug(self, parsed, slug):
        if not isinstance(parsed, list):
            return None
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            if str(entry.get("slug") or "").strip() == slug:
                return entry
        return None

    def parse_entry_labels(self, entry):
        categories = self.normalize_name_list(entry.get("categories"))
        tags_field = entry.get("tags")
        if tags_field is None:
            tags_field = entry.get("tag") or entry.get("labels")
        tags = self.normalize_name_list(tags_field)
        tools_field = entry.get("tools")
        if tools_field is None:
            tools_field = entry.get("tool")
        tools = self.normalize_name_list(tools_field)
        return categories, tags, tools

    def apply_parsed_entries_to_batch(
        self,
        batch,
        parsed,
        category_names,
        tag_names,
        tool_names,
        categories_by_name,
        tags_by_name,
        tools_by_name,
    ):
        recipes_by_slug = {r.get("slug"): r for r in batch if r.get("slug")}
        processed = set()
        self.ensure_tags_for_entries(parsed, recipes_by_slug, tag_names)
        self.ensure_tools_for_entries(parsed, recipes_by_slug, tool_names)

        for entry in parsed:
            if not isinstance(entry, dict):
                continue

            slug = str(entry.get("slug") or "").strip()
            if not slug:
                continue
            if slug in processed:
                self.log(f"[warn] Ignoring a second answer from the model for: {slug}")
                continue
            recipe = recipes_by_slug.get(slug)
            if not recipe:
                self.log(f"[warn] Ignoring unknown slug from model: {slug}")
                self.increment_stat("unknown_slug_count")
                continue

            categories, tags, tools = self.parse_entry_labels(entry)
            self.remember_suggestion(recipe, categories, tags, tools)
            self.update_recipe_metadata(recipe, categories, tags, tools, categories_by_name, tags_by_name, tools_by_name)
            processed.add(slug)

        missing = sorted(set(recipes_by_slug) - processed)
        if missing:
            self.log(f"[warn] Model returned no data for: {', '.join(missing)}")
            self.increment_stat("model_missing_entry_count", len(missing))
            self.process_batch_with_fallback(
                [recipes_by_slug[slug] for slug in missing],
                category_names,
                tag_names,
                tool_names,
                categories_by_name,
                tags_by_name,
                tools_by_name,
            )

    def classify_single_recipe_with_fallback(self, recipe, category_names, tag_names, tool_names):
        slug = (recipe.get("slug") or "").strip()
        if not slug:
            return None

        parsed = self.safe_query_with_retry(self.make_prompt([recipe], category_names, tag_names, tool_names))
        entry = self.extract_entry_for_slug(parsed, slug)
        if entry:
            categories, tags, tools = self.parse_entry_labels(entry)
            return {"slug": slug, "categories": categories, "tags": tags, "tools": tools}

        self.log(f"[retry] Per-recipe classify failed for {slug}; trying split category/tag/tool prompts.")

        categories = []
        category_results = self.safe_query_with_retry(self.make_category_prompt([recipe], category_names))
        category_entry = self.extract_entry_for_slug(category_results, slug)
        if category_entry:
            categories = self.normalize_name_list(category_entry.get("categories"))

        tags = []
        tag_results = self.safe_query_with_retry(self.make_tag_prompt([recipe], tag_names))
        tag_entry = self.extract_entry_for_slug(tag_results, slug)
        if tag_entry:
            tags_field = tag_entry.get("tags")
            if tags_field is None:
                tags_field = tag_entry.get("tag") or tag_entry.get("labels")
            tags = self.normalize_name_list(tags_field)

        tools = []
        tool_results = self.safe_query_with_retry(self.make_tool_prompt([recipe], tool_names))
        tool_entry = self.extract_entry_for_slug(tool_results, slug)
        if tool_entry:
            tools_field = tool_entry.get("tools")
            if tools_field is None:
                tools_field = tool_entry.get("tool")
            tools = self.normalize_name_list(tools_field)

        if not categories and not tags and not tools:
            return None

        return {"slug": slug, "categories": categories, "tags": tags, "tools": tools}

    def process_batch_with_fallback(
        self,
        batch,
        category_names,
        tag_names,
        tool_names,
        categories_by_name,
        tags_by_name,
        tools_by_name,
    ):
        """Classify each recipe on its own. Returns how many got an answer."""
        self.log("[retry] Falling back to per-recipe classification for this batch.")
        self.increment_stat("fallback_batches")
        classified = 0
        for recipe in batch:
            if self._provider_unavailable:
                self.advance_progress(1)
                continue
            slug = (recipe.get("slug") or "").strip() or "(missing slug)"
            self.increment_stat("per_recipe_fallback_attempts")
            try:
                entry = self.classify_single_recipe_with_fallback(recipe, category_names, tag_names, tool_names)
            except ProviderUnavailableError as exc:
                self._provider_unavailable = True
                self.log(f"[error] Provider unavailable — aborting: {exc}")
                self.advance_progress(1)
                continue
            if not entry:
                self.log(f"[warn] No classification returned for {slug} after fallback attempts.")
                self.increment_stat("per_recipe_no_classification")
                self.advance_progress(1)
                continue

            classified += 1
            categories = self.normalize_name_list(entry.get("categories"))
            tags = self.normalize_name_list(entry.get("tags"))
            tools = self.normalize_name_list(entry.get("tools"))
            self.remember_suggestion(recipe, categories, tags, tools)
            self.update_recipe_metadata(
                recipe,
                categories,
                tags,
                tools,
                categories_by_name,
                tags_by_name,
                tools_by_name,
            )
        return classified

    def _apply_saved_suggestions(self, batch, categories_by_name, tags_by_name, tools_by_name):
        """Use saved answers for recipes whose prompt input hasn't changed; return the rest."""
        if not self.lists_key:
            return batch
        remaining = []
        reused = 0
        for recipe in batch:
            saved = self.suggestions.get(recipe.get("slug"), self._suggestion_key(recipe))
            if saved is None:
                remaining.append(recipe)
                continue
            reused += 1
            self.update_recipe_metadata(
                recipe, saved["categories"], saved["tags"], saved["tools"],
                categories_by_name, tags_by_name, tools_by_name,
            )
        if reused:
            self.increment_stat("suggestions_reused", reused)
            self.log(f"[info] Reused saved AI suggestions for {reused} recipe(s) that haven't changed since they were asked about.")
        return remaining

    def process_batch(
        self,
        batch,
        category_names,
        tag_names,
        tool_names,
        categories_by_name,
        tags_by_name,
        tools_by_name,
        batch_number=None,
        batch_total=None,
    ):
        if not batch or self._provider_unavailable:
            return

        if not self.replace_existing and not self.dry_run:
            cached_slugs = [
                r["slug"]
                for r in batch
                if r.get("slug") in self.cache
                and (r.get("recipeCategory") or [])
                and (r.get("tags") or [])
                and self._existing_tools(r)
            ]
            if cached_slugs:
                self.advance_progress(len(cached_slugs))
                self.increment_stat("cached_skipped", len(cached_slugs))
            batch = [
                r
                for r in batch
                if not (
                    r.get("slug") in self.cache
                    and (r.get("recipeCategory") or [])
                    and (r.get("tags") or [])
                    and self._existing_tools(r)
                )
            ]
            if not batch:
                return

        batch = self._apply_saved_suggestions(batch, categories_by_name, tags_by_name, tools_by_name)
        if not batch:
            return

        batch_label = self._batch_label(batch_number, batch_total)
        provider = self._provider_label()
        started_at = time.time()
        self.log(
            f"[info] {batch_label} started: sending {len(batch)} recipe(s) to {provider}; "
            "completed progress updates when this batch returns."
        )
        heartbeat_stop, heartbeat_thread = self._start_provider_heartbeat(batch_label, len(batch), started_at)
        provider_error = None
        try:
            parsed = self.safe_query_with_retry(self.make_prompt(batch, category_names, tag_names, tool_names))
        except ProviderUnavailableError as exc:
            provider_error = exc
            parsed = None
        finally:
            self._stop_provider_heartbeat(heartbeat_stop, heartbeat_thread)
        if provider_error is not None:
            self._provider_unavailable = True
            self.log(f"[error] Provider unavailable — aborting: {provider_error}")
            self.advance_progress(len(batch))
            return
        self.log(
            f"[info] {batch_label} finished waiting on {provider} after "
            f"{self._format_wait_duration(time.time() - started_at)}; processing response."
        )

        if not isinstance(parsed, list):
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._consecutive_failure_limit:
                self._provider_unavailable = True
                self.log(
                    f"[error] {self._consecutive_failures} consecutive batch failures — "
                    "provider appears down, aborting remaining batches."
                )
                self.advance_progress(len(batch))
                return
            self.log("[retry] Batch failed parsing after retries.")
            self.increment_stat("batch_parse_failures")
            if self.process_batch_with_fallback(
                batch,
                category_names,
                tag_names,
                tool_names,
                categories_by_name,
                tags_by_name,
                tools_by_name,
            ):
                # The provider answers, one recipe at a time (small local models).
                self._consecutive_failures = 0
            return

        self._consecutive_failures = 0  # reset on success
        self.apply_parsed_entries_to_batch(
            batch,
            parsed,
            category_names,
            tag_names,
            tool_names,
            categories_by_name,
            tags_by_name,
            tools_by_name,
        )

    def run(self):
        self.reset_stats()
        plan = load_apply_plan("categorize")
        if plan is not None:
            if not plan.get("from_run"):
                # A reviewed-changes plan for other jobs approves nothing here.
                self.log("[skip] AI Categorizer: no reviewed changes to apply for this step.")
                return None
            return self.run_reviewed(plan)
        mode = (
            "RE-CATEGORIZATION (All Recipes)"
            if self.replace_existing
            else {
                "missing-categories": "Categorize Missing Categories",
                "missing-tags": "Tag Missing Tags",
                "missing-tools": "Assign Missing Tools",
                "missing-either": "Categorize/Tag/Tool Missing Categories Or Tags Or Tools",
            }.get(self.target_mode, "Categorize/Tag/Tool Missing Categories Or Tags Or Tools")
        )
        self.log(f"[start] AI Categorizer — {mode}")
        self.log(f"[info] Provider: {self.provider_name}")
        self.log(f"[info] Dry-run: {'ON' if self.dry_run else 'OFF'}")

        all_recipes = self.get_all_recipes()
        categories = self.get_all_categories()
        tags = self.get_all_tags()
        tools = self.get_all_tools()

        categories_by_name = {c.get("name", "").strip().lower(): c for c in categories if c.get("name")}
        tags_by_name = {t.get("name", "").strip().lower(): t for t in tags if t.get("name")}
        tools_by_name = {t.get("name", "").strip().lower(): t for t in tools if t.get("name")}
        category_names = sorted(name for name in {c.get("name", "").strip() for c in categories} if name)
        tag_names = self.filter_tag_candidates(tags, all_recipes)
        tool_names = sorted(name for name in {t.get("name", "").strip() for t in tools} if name)
        if not tag_names:
            tag_names = sorted(name for name in {t.get("name", "").strip() for t in tags} if name)
            self.log("[warn] Tag candidate filtering removed everything; using full tag list.")
        self.lists_key = digest(category_names, tag_names, tool_names)

        targets = self.select_targets(all_recipes)
        if self.max_recipes and len(targets) > self.max_recipes:
            self.log(f"[info] {len(targets)} recipes qualify; trying the first {self.max_recipes} this run.")
            targets = targets[: self.max_recipes]
        targets = self.with_details(targets)
        self.log(f"[info] {len(targets)} recipes to process.")

        self.set_progress_total(len(targets))
        if not targets:
            self.log("[done] Categorization complete.")
            self.report_items()
            self.print_summary()
            return

        reporter = threading.Thread(target=self.eta_reporter, daemon=True)
        reporter.start()

        batches = list(self.batch_recipes(targets, self.batch_size))
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = [
                executor.submit(
                    self.process_batch,
                    batch,
                    category_names,
                    tag_names,
                    tool_names,
                    categories_by_name,
                    tags_by_name,
                    tools_by_name,
                    batch_number=index,
                    batch_total=len(batches),
                )
                for index, batch in enumerate(batches, start=1)
            ]
            batch_for = dict(zip(futures, batches))
            for future in as_completed(futures):
                self.suggestions.save()
                try:
                    future.result()
                except ProviderUnavailableError as exc:
                    self._provider_unavailable = True
                    self.log(f"[error] Provider unavailable — aborting: {exc}")
                except Exception as exc:
                    # Count the whole batch as failed; which of its recipes were
                    # already written before the crash isn't known here.
                    self.log(f"[error] Batch crashed: {exc}")
                    self.increment_stat("batch_crashes")
                    self.increment_stat("batch_crash_recipes", len(batch_for[future]))
        self.progress_stop_event.set()
        reporter.join(timeout=1)
        self.suggestions.save()
        done, total, start_time = self.progress_snapshot()
        self.log(self.render_progress_line(done, total, start_time))
        self.report_items()
        if self._provider_unavailable:
            self.log(
                "[error] Categorization ABORTED - AI provider is unavailable or rejected the request; "
                "check API key, model access, quota/rate limits, and provider dashboard."
            )
            self.print_summary()
            raise SystemExit(1)
        stats = self.stats_snapshot()
        if stats["update_failures"] or stats["batch_crashes"]:
            # A nonzero exit is what tells the tag pipeline this layer didn't finish.
            self.log(
                f"[error] Categorization finished with failures: {stats['update_failures']} update(s) failed, "
                f"{stats['batch_crashes']} batch(es) crashed."
            )
            self.print_summary()
            raise SystemExit(1)
        self.log("[done] Categorization complete.")
        self.print_summary()

    def report_items(self):
        """Record each recipe's outcome; a preview also saves its plan for a later apply."""
        with self.items_lock:
            items = sorted(self.items, key=lambda item: str(item.get("slug") or ""))
            preview_items = list(self.preview_items)
        if items:
            emit_items("recipe_categorize", items)
        run_id = os.environ.get(RUN_ID_ENV, "").strip()
        if self.dry_run and run_id and not self._reviewing:
            save_preview(
                self.cache_file,
                run_id,
                {
                    "target_mode": self.target_mode,
                    "replace_existing": self.replace_existing,
                    "provider": self.provider_name,
                    "items": preview_items,
                },
                log=self.log,
            )

    def run_reviewed(self, plan):
        """Apply a reviewed preview: exactly its planned changes, no AI calls.

        Each recipe is re-read first. One that was deleted, whose text changed
        (so the AI judged an older version), or that no longer needs filling in
        is skipped and reported. Changes are added to the recipe as it is now,
        so anything added since the preview is kept.
        """
        self._reviewing = True
        run_id = str(plan.get("from_run") or "")
        exclude = {str(slug) for slug in plan.get("exclude") or []}
        record = load_preview(self.cache_file, run_id)
        self.log("[start] AI Categorizer — applying a reviewed preview")
        if record is None:
            self.log(
                "[error] The preview to apply isn't saved any more (previews are kept for 30 days), "
                "or it was made before previews could be applied. Run the preview again."
            )
            self.print_summary()
            raise SystemExit(1)
        self.replace_existing = bool(record.get("replace_existing"))
        self.target_mode = str(record.get("target_mode") or self.target_mode)
        self.log(f"[info] Dry-run: {'ON' if self.dry_run else 'OFF'}")

        all_recipes = self.get_all_recipes()
        categories_by_name = {c.get("name", "").strip().lower(): c for c in self.get_all_categories() if c.get("name")}
        tags_by_name = {t.get("name", "").strip().lower(): t for t in self.get_all_tags() if t.get("name")}
        tools_by_name = {t.get("name", "").strip().lower(): t for t in self.get_all_tools() if t.get("name")}
        by_slug = {r.get("slug"): r for r in all_recipes if r.get("slug")}

        chosen = []
        for planned in record["items"]:
            if not isinstance(planned, dict) or not planned.get("slug"):
                continue
            slug = str(planned["slug"])
            recipe = by_slug.get(slug)
            if slug in exclude:
                self._record_item(recipe or {"slug": slug}, "skipped", error="Not selected in the review.")
            elif recipe is None:
                self.increment_stat("skipped_since_preview")
                self._record_item({"slug": slug}, "skipped", error="The recipe was deleted after the preview.")
            else:
                chosen.append(planned)
        self.log(f"[info] {len(chosen)} reviewed recipe(s) to update; {len(exclude)} left out in the review.")

        listed = [by_slug[str(p["slug"])] for p in chosen]
        details = self.with_details(listed)
        self.set_progress_total(len(chosen))
        for planned, summary_row, recipe in zip(chosen, listed, details):
            if recipe is summary_row:
                # Not "changed since the preview": it couldn't be read at all.
                self.log(f"[error] Couldn't read '{recipe.get('slug')}' from Mealie to check it before updating.")
                self.increment_stat("update_failures")
                self._record_item(recipe, "error", error="Mealie couldn't be reached to read it.")
                self.advance_progress(1)
                continue
            reason = None
            if self._content_key(recipe) != planned.get("content_key"):
                reason = "The recipe changed after the preview, so its suggestions may not fit any more."
            elif self.replace_existing and self._taxonomy_state(recipe) != planned.get("before"):
                reason = "Its categories, tags or tools changed after the preview."
            elif not self.replace_existing and not self.select_targets([recipe]):
                reason = "It was filled in after the preview."
            if reason:
                self.increment_stat("skipped_since_preview")
                self._record_item(recipe, "skipped", error=reason)
                self.advance_progress(1)
                continue
            suggested = planned.get("suggested") if isinstance(planned.get("suggested"), dict) else {}
            self.update_recipe_metadata(
                recipe,
                self.normalize_name_list(suggested.get("categories")),
                self.normalize_name_list(suggested.get("tags")),
                self.normalize_name_list(suggested.get("tools")),
                categories_by_name,
                tags_by_name,
                tools_by_name,
            )

        self.report_items()
        stats = self.stats_snapshot()
        if stats["update_failures"]:
            self.log(f"[error] Applied with failures: {stats['update_failures']} update(s) failed.")
            self.print_summary()
            raise SystemExit(1)
        self.log("[done] Reviewed changes applied.")
        self.print_summary()
