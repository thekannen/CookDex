from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from . import kept_recipes
from .api_client import MealieApiClient, _short_text, mealie_unreachable
from .atomic_write import atomic_write_text
from .config import env_or_config, preview_only, resolve_mealie_api_key, resolve_mealie_url, to_bool
from .config import require_float, require_int
from .local_ingredient_parser import LocalIngredientParser, LocalParserUnavailable
from .recipe_text_cache import stamp
from .reporting import Progress, emit_summary

DEFAULT_PARSER_STRATEGIES = ("nlp", "brute", "openai")
# Parses in CookDex (see local_ingredient_parser) instead of asking Mealie.
LOCAL_STRATEGY = "local"
SERVING_PHRASES = {"for serving", "for garnish", "for dipping"}
NON_INGREDIENT_PREFIX_RE = re.compile(r"^(for|to)\s+", re.IGNORECASE)
ZERO_QTY_ALLOWED_UNITS = {"pinch", "dash"}
# Each gets a space before it, so "1½ cups" reads "1 1/2 cups". Escaped so an
# editor that drops non-ASCII text cannot turn the keys back into "1/2".
FRACTION_TEXT_REPLACEMENTS = {
    "\u00bd": "1/2",  # ½
    "\u00bc": "1/4",  # ¼
    "\u00be": "3/4",  # ¾
    "\u2153": "1/3",  # ⅓
    "\u2154": "2/3",  # ⅔
    "\u215b": "1/8",  # ⅛
    "\u215c": "3/8",  # ⅜
    "\u215d": "5/8",  # ⅝
    "\u215e": "7/8",  # ⅞
}


class AlreadyParsed(Exception):
    pass


class ReviewTagManager:
    """Lazily resolve (or create) a Mealie tag and add/remove it on recipes."""

    def __init__(self, client: MealieApiClient, tag_name: str, dry_run: bool) -> None:
        self._client = client
        self._tag_name = tag_name
        self._dry_run = dry_run
        self._tag: dict[str, str] | None = None  # {"id": ..., "name": ...}
        self._resolved = False

    def _resolve_tag(self) -> dict[str, str] | None:
        if self._resolved:
            return self._tag
        self._resolved = True
        if not self._tag_name:
            return None
        try:
            all_tags = self._client.get_organizer_items("tags")
        except requests.RequestException as exc:
            print(f"[warn] ReviewTagManager: failed to list tags: {_short_text(str(exc))}", flush=True)
            return None
        name_lower = self._tag_name.strip().lower()
        for tag in all_tags:
            if str(tag.get("name", "")).strip().lower() == name_lower:
                self._tag = {"id": str(tag["id"]), "name": str(tag["name"]), "slug": str(tag.get("slug") or "")}
                return self._tag
        # Tag doesn't exist — create it
        if self._dry_run:
            print(f"[dry-run] Would create tag '{self._tag_name}'", flush=True)
            return None
        try:
            created = self._client.create_organizer_item("tags", {"name": self._tag_name})
            self._tag = {"id": str(created["id"]), "name": str(created["name"]), "slug": str(created.get("slug") or "")}
            print(f"[tag] Created review tag '{self._tag_name}'", flush=True)
        except requests.RequestException as exc:
            print(f"[warn] ReviewTagManager: failed to create tag: {_short_text(str(exc))}", flush=True)
        return self._tag

    def has_tag(self, recipe_tags: list[dict[str, Any]]) -> bool | None:
        """Whether the recipe has the review tag; None when the tag can't be resolved."""
        tag = self._resolve_tag()
        if tag is None:
            return None
        return any(str(t.get("id", "")) == tag["id"] for t in recipe_tags)

    def ensure_tagged(self, slug: str, recipe_tags: list[dict[str, Any]]) -> bool:
        """Add the review tag to the recipe if not already present. Returns True if tag was added."""
        if self.has_tag(recipe_tags) is not False:
            return False
        tag = self._tag
        new_tags = [{"id": str(t["id"]), "name": str(t.get("name", "")), "slug": str(t.get("slug") or "")} for t in recipe_tags if t.get("id")]
        new_tags.append(tag)
        if self._dry_run:
            print(f"[dry-run] Would tag '{slug}' with '{self._tag_name}'", flush=True)
            return True
        try:
            kept_recipes.patch_recipe(self._client, slug, {"tags": new_tags})
            return True
        except requests.RequestException as exc:
            print(f"[warn] Failed to tag '{slug}': {_short_text(str(exc))}", flush=True)
            return False

    def ensure_untagged(self, slug: str, recipe_tags: list[dict[str, Any]]) -> bool:
        """Remove the review tag from the recipe if present. Returns True if tag was removed."""
        if not self.has_tag(recipe_tags):
            return False
        tag_id = self._tag["id"]
        new_tags = [{"id": str(t["id"]), "name": str(t.get("name", "")), "slug": str(t.get("slug") or "")} for t in recipe_tags if str(t.get("id", "")) != tag_id]
        if self._dry_run:
            print(f"[dry-run] Would untag '{slug}' from '{self._tag_name}'", flush=True)
            return True
        try:
            kept_recipes.patch_recipe(self._client, slug, {"tags": new_tags})
            return True
        except requests.RequestException as exc:
            print(f"[warn] Failed to untag '{slug}': {_short_text(str(exc))}", flush=True)
            return False


@dataclass(frozen=True)
class ParserRunConfig:
    confidence_threshold: float
    parser_strategies: tuple[str, ...]
    force_parser: str | None
    page_size: int
    delay_seconds: float
    timeout_seconds: int
    request_retries: int
    request_backoff_seconds: float
    max_recipes: int | None
    after_slug: str | None
    dry_run: bool
    output_dir: Path
    low_confidence_filename: str
    success_log_filename: str
    scan_cache_filename: str
    recheck_review: bool
    no_cache: bool
    review_tag_name: str
    # When the local parser isn't sure, ask Mealie's own parsers. Off, unsure
    # recipes go straight to review and Mealie gets no parse requests.
    mealie_fallback: bool = True
    # Unit given to parsed lines that have a quantity and a food but no unit,
    # e.g. "whole" for "1 onion". Blank leaves those lines without a unit.
    default_unit: str = ""


@dataclass
class ParserRunSummary:
    total_candidates: int = 0
    parsed_successfully: int = 0
    requires_review: int = 0
    skipped_empty: int = 0
    skipped_already_parsed: int = 0
    skipped_cached: int = 0
    dropped_blank_ingredients: int = 0
    tagged_for_review: int = 0
    untagged_on_success: int = 0
    foods_created: int = 0
    foods_planned: int = 0
    default_units_added: int = 0  # unitless lines given the default unit
    ai_no_answer: int = 0  # needed the AI, which didn't answer; retried next run
    planned_earlier: int = 0  # found parseable by an earlier preview, not re-parsed
    changed_during_run: int = 0  # edited in Mealie while the run worked; left alone
    failed: int = 0  # recipes whose fetch, food creation or PATCH errored


# Review reasons that mean something went wrong, as opposed to a recipe that
# simply needs a person to look at it.
FAILURE_REVIEW_REASONS = frozenset(
    {"recipe_fetch_failed", "food_create_failed", "patch_failed", "unexpected_error", "mealie_unreachable"}
)
# After this many recipes in a row where Mealie's parser didn't answer, the run
# stops: retrying every recipe only adds load to a Mealie that is struggling.
UNREACHABLE_STOP_AFTER = 5
# After this many AI requests in a row get no answer, the rest of the run stops
# asking: a rate limit only gets worse with more requests. Recipes that needed
# the AI are left for the next run.
AI_PAUSE_AFTER = 5
AI_STRATEGY = "openai"


def _str_or_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_parser_strategies(raw: str, force_parser: str | None) -> tuple[str, ...]:
    if force_parser:
        return (force_parser,)
    parts = tuple(item.strip() for item in raw.split(",") if item.strip())
    ordered: list[str] = []
    for item in (*parts, *DEFAULT_PARSER_STRATEGIES):
        if item not in ordered:
            ordered.append(item)
    return tuple(ordered)


def parser_run_config() -> ParserRunConfig:
    force_parser = _str_or_none(env_or_config("FORCE_PARSER", None))
    raw_strategies = env_or_config("PARSER_STRATEGIES", ",".join(DEFAULT_PARSER_STRATEGIES))
    if isinstance(raw_strategies, list):
        raw_strategies = ",".join(str(item).strip() for item in raw_strategies if str(item).strip())
    parser_strategies = _parse_parser_strategies(
        str(raw_strategies),
        force_parser,
    )

    return ParserRunConfig(
        confidence_threshold=require_float(
            env_or_config("CONFIDENCE_THRESHOLD", 0.70, float),
            "parser.confidence_threshold",
        ),
        parser_strategies=parser_strategies,
        force_parser=force_parser,
        page_size=require_int(env_or_config("PAGE_SIZE", 200, int), "parser.page_size"),
        delay_seconds=require_float(
            env_or_config("DELAY_SECONDS", 0.10, float),
            "parser.delay_seconds",
        ),
        timeout_seconds=require_int(
            env_or_config("REQUEST_TIMEOUT_SECONDS", 30, int),
            "parser.request_timeout_seconds",
        ),
        request_retries=require_int(
            env_or_config("REQUEST_RETRIES", 3, int),
            "parser.request_retries",
        ),
        request_backoff_seconds=require_float(
            env_or_config("REQUEST_BACKOFF_SECONDS", 0.4, float),
            "parser.request_backoff_seconds",
        ),
        max_recipes=None,  # only set via CLI --max or UI; no config fallback
        after_slug=_str_or_none(env_or_config("AFTER_SLUG", None)),
        dry_run=bool(env_or_config("DRY_RUN", False, to_bool)),
        output_dir=Path(str(env_or_config("OUTPUT_DIR", "reports"))),
        low_confidence_filename=str(
            env_or_config("LOW_CONFIDENCE_FILE", "review_low_confidence.json")
        ),
        success_log_filename=str(env_or_config("SUCCESS_FILE", "parsed_success.log")),
        scan_cache_filename=str(env_or_config("SCAN_CACHE_FILE", "parse_scan_cache.json")),
        recheck_review=bool(env_or_config("PARSER_RECHECK_REVIEW", False, to_bool)),
        no_cache=False,
        review_tag_name=str(env_or_config("PARSER_REVIEW_TAG", "Parser: Needs Review")),
        mealie_fallback=bool(env_or_config("PARSER_MEALIE_FALLBACK", True, to_bool)),
        default_unit=str(env_or_config("PARSER_DEFAULT_UNIT", "") or "").strip(),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Bulk parse unparsed Mealie recipe ingredients with parser fallback."
    )
    parser.add_argument("--conf", type=float, help="confidence threshold 0-1")
    parser.add_argument("--max", dest="max_recipes", type=int, help="parse at most N recipes")
    parser.add_argument("--after-slug", help="skip recipes through this slug and resume after")
    parser.add_argument("--parsers", help="comma-separated parser order, e.g. nlp,openai")
    parser.add_argument("--force-parser", help="force a single parser strategy")
    parser.add_argument("--page-size", type=int, help="recipes per page when listing candidates")
    parser.add_argument("--delay", type=float, help="delay between successful recipe patches")
    parser.add_argument("--timeout", type=int, help="HTTP timeout seconds")
    parser.add_argument("--retries", type=int, help="HTTP retry count")
    parser.add_argument("--backoff", type=float, help="HTTP retry backoff factor")
    parser.add_argument("--apply", action="store_true", help="write changes to Mealie (the default is a preview)")
    parser.add_argument("--dry-run", action="store_true", help="preview only, even with --apply or DRY_RUN=false")
    parser.add_argument("--output-dir", help="directory for output artifacts")
    parser.add_argument(
        "--recheck-review",
        action="store_true",
        help="Reprocess recipes cached as needs_review even when unchanged.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Ignore the scan cache and reprocess all unparsed recipes.",
    )
    parser.add_argument(
        "--no-mealie-fallback",
        action="store_true",
        help="When the local parser isn't sure, send the recipe to review instead of asking Mealie's parsers.",
    )
    parser.add_argument(
        "--default-unit",
        help='unit for parsed lines with a quantity and food but no unit, e.g. "whole"',
    )
    return parser


def apply_cli_overrides(config: ParserRunConfig, args: argparse.Namespace) -> ParserRunConfig:
    force_parser = config.force_parser
    parser_strategies = config.parser_strategies
    if args.parsers:
        parser_strategies = _parse_parser_strategies(args.parsers, force_parser=None)
    if args.force_parser:
        force_parser = args.force_parser
        parser_strategies = (args.force_parser,)

    return ParserRunConfig(
        confidence_threshold=args.conf if args.conf is not None else config.confidence_threshold,
        parser_strategies=parser_strategies,
        force_parser=force_parser,
        page_size=args.page_size if args.page_size is not None else config.page_size,
        delay_seconds=args.delay if args.delay is not None else config.delay_seconds,
        timeout_seconds=args.timeout if args.timeout is not None else config.timeout_seconds,
        request_retries=args.retries if args.retries is not None else config.request_retries,
        request_backoff_seconds=args.backoff if args.backoff is not None else config.request_backoff_seconds,
        max_recipes=args.max_recipes if args.max_recipes is not None else config.max_recipes,
        after_slug=args.after_slug if args.after_slug is not None else config.after_slug,
        dry_run=preview_only(args.apply, forced=args.dry_run or config.dry_run),
        output_dir=Path(args.output_dir) if args.output_dir else config.output_dir,
        low_confidence_filename=config.low_confidence_filename,
        success_log_filename=config.success_log_filename,
        scan_cache_filename=config.scan_cache_filename,
        recheck_review=True if args.recheck_review else config.recheck_review,
        no_cache=True if args.no_cache else config.no_cache,
        review_tag_name=config.review_tag_name,
        mealie_fallback=False if args.no_mealie_fallback else config.mealie_fallback,
        default_unit=(args.default_unit or "").strip() if args.default_unit is not None else config.default_unit,
    )


def slim_entity(entity: dict[str, Any] | None) -> dict[str, str] | None:
    if not isinstance(entity, dict):
        return None
    entity_id = str(entity.get("id") or "").strip()
    if not entity_id:
        return None
    return {"id": entity_id, "name": str(entity.get("name") or "").strip()}


def _quantity_value(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _has_entity(entity: Any) -> bool:
    if entity is None:
        return False
    if isinstance(entity, dict):
        return bool(str(entity.get("id") or "").strip() or str(entity.get("name") or "").strip())
    return True


def _entity_name(entity: Any) -> str:
    if not isinstance(entity, dict):
        return ""
    return str(entity.get("name") or "").strip().lower()


def _is_blank_ingredient(ingredient: dict[str, Any]) -> bool:
    note = str(ingredient.get("note", "")).strip()
    quantity = _quantity_value(ingredient.get("quantity"))
    has_food = _has_entity(ingredient.get("food"))
    has_unit = _has_entity(ingredient.get("unit"))
    return not note and quantity == 0 and not has_food and not has_unit


def _suspicion_reason(ingredient: dict[str, Any]) -> str | None:
    if _is_blank_ingredient(ingredient):
        return None

    note = str(ingredient.get("note", "")).strip().lower()
    if any(phrase in note for phrase in SERVING_PHRASES):
        return None

    quantity = _quantity_value(ingredient.get("quantity"))
    unit = ingredient.get("unit")
    unit_name = _entity_name(unit)
    if quantity == 0 and unit is not None:
        if unit_name in ZERO_QTY_ALLOWED_UNITS or "to taste" in note:
            return None
        return "zero_qty_with_unit"

    if ingredient.get("food") is None and not note:
        return "missing_food_no_note"
    return None


def _confidence(parsed_line: dict[str, Any]) -> float:
    confidence = parsed_line.get("confidence") or {}
    value = confidence.get("average", 0)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def extract_raw_entries(recipe_json: dict[str, Any]) -> list[tuple[str, dict[str, Any] | None]]:
    """Return ``(text, source_ingredient)`` for each original ingredient line.

    ``source_ingredient`` is the original ``recipeIngredient`` dict (so per-line
    metadata can be carried onto the parsed replacement), or None for sources
    that have no per-line metadata.  Dict entries with no text are kept (with an
    empty string) so their metadata can still be accounted for.
    """
    if "recipeIngredient" in recipe_json:
        items = recipe_json.get("recipeIngredient") or []
        if not items:
            return []
        first = items[0]
        if isinstance(first, str):
            return [(line.strip(), None) for line in items if isinstance(line, str) and line.strip()]
        if isinstance(first, dict):
            all_food_null = all(item.get("food") is None for item in items if isinstance(item, dict))
            if not all_food_null:
                raise AlreadyParsed
            entries: list[tuple[str, dict[str, Any] | None]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                line = item.get("originalText") or item.get("rawText")
                if not line and (_quantity_value(item.get("quantity")) > 0 or _has_entity(item.get("unit"))):
                    # Entered by hand with the food in the note: only the
                    # display text still has the quantity and unit.
                    line = item.get("display")
                line = line or item.get("note") or str(item.get("display") or "")
                entries.append((str(line).strip(), item))
            return entries

    if "ingredients" in recipe_json:
        return [
            (str(item.get("rawText", "")).strip(), None)
            for item in recipe_json["ingredients"]
            if isinstance(item, dict) and str(item.get("rawText", "")).strip()
        ]
    return []


def _normalize_line_text(line: str) -> str:
    normalized = str(line).strip()
    for old, new in FRACTION_TEXT_REPLACEMENTS.items():
        normalized = normalized.replace(old, f" {new}")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


def _is_non_ingredient_header(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.endswith(":") and len(stripped.split()) <= 8 and not re.search(r"\d", stripped):
        return True
    if NON_INGREDIENT_PREFIX_RE.match(stripped) and len(stripped.split()) <= 8 and not re.search(r"\d", stripped):
        return True
    return False


# "For the sauce:" alone on a line names the section below it.
SECTION_HEADER_RE = re.compile(r"^for\s+[^:\d]+:$", re.IGNORECASE)


def _section_title(line: str) -> str | None:
    """The section name a header line gives the next ingredient, or None."""
    stripped = line.strip()
    if SECTION_HEADER_RE.match(stripped) and len(stripped.split()) <= 8:
        return stripped[:-1].strip()
    return None


def _sanitize_line(raw: str) -> str | None:
    line = _normalize_line_text(raw)
    if not line or _is_non_ingredient_header(line):
        return None
    return line


_INCH_NUMBER_END = re.compile(r"[\d½¼¾⅓⅔⅛⅜⅝⅞]$")


def normalize_inch_marks(line: str) -> str:
    """Write a ``"`` used as an inch mark (``1" piece``, ``2x1" strips``) as
    "inch". Mealie 3.28's parser fails the whole request on a line with one.

    A quote counts as an inch mark only when it touches the number before it
    and doesn't close a quoted phrase, so ``"00" flour`` and ``2 "large" eggs``
    are left alone.
    """
    if '"' not in line and "″" not in line:
        return line
    out: list[str] = []
    open_quote = False
    for pos, char in enumerate(line):
        if char not in '"″':
            out.append(char)
            continue
        before = "".join(out)
        if char == "″" or (not open_quote and _INCH_NUMBER_END.search(before)):
            out[:] = [before.rstrip(), " inch"]
            following = line[pos + 1 : pos + 2]
            if following.isalnum():
                out.append(" ")
            continue
        open_quote = not open_quote
        out.append(char)
    return "".join(out)


def sanitize_raw_entries(entries: list[tuple[str, dict[str, Any] | None]]) -> tuple[list[str], list[int], int]:
    """Sanitize extracted entries, remembering which entry each kept line came from.

    Returns ``(lines, entry_indices, held_back)`` where ``entry_indices[i]`` is the
    position in ``entries`` of ``lines[i]``.  ``held_back`` counts the non-empty
    lines kept away from the parser (headers and lines like "to taste salt");
    :func:`carry_ingredient_metadata` puts them back as written.
    """
    cleaned: list[str] = []
    indices: list[int] = []
    held_back = 0
    for idx, (raw, _) in enumerate(entries):
        if not raw:
            continue
        line = _sanitize_line(raw)
        if line is None:
            held_back += 1
            continue
        cleaned.append(line)
        indices.append(idx)
    return cleaned, indices, held_back


def _is_duplicate_food_error(message: str) -> bool:
    lowered = message.lower()
    return "duplicate key value violates unique constraint" in lowered and "ingredient_foods_name_group_id_key" in lowered


# Marks a parsed food Mealie doesn't have yet.  It is only created (see
# resolve_pending_foods) right before a real patch, so dry runs and recipes sent
# to review never add foods to Mealie.
_PENDING_FOOD = "_pendingFood"


def ensure_food_object(client: MealieApiClient, food: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(food, dict):
        return None
    if food.get("id"):
        return slim_entity(food)
    name = str(food.get("name") or "").strip()
    if not name:
        return None
    return {"name": name, "groupId": _str_or_none(food.get("groupId")), _PENDING_FOOD: True}


def pending_food_names(ingredients: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for ingredient in ingredients:
        food = ingredient.get("food")
        if isinstance(food, dict) and food.get(_PENDING_FOOD) and food["name"] not in names:
            names.append(food["name"])
    return names


def resolve_pending_foods(
    client: MealieApiClient,
    ingredients: list[dict[str, Any]],
    created_foods: dict[str, dict[str, str]],
) -> tuple[list[dict[str, Any]], list[str], int]:
    """Create the foods ``ingredients`` still need and point them at the new ids.

    ``created_foods`` caches foods created earlier in the run by lower-cased
    name, so a food several recipes share is created once.  Returns the resolved
    ingredients, the names that could not be created, and how many were created.
    """
    resolved: list[dict[str, Any]] = []
    failed: list[str] = []
    created = 0
    for ingredient in ingredients:
        food = ingredient.get("food")
        if not (isinstance(food, dict) and food.get(_PENDING_FOOD)):
            resolved.append(ingredient)
            continue
        name = food["name"]
        key = name.lower()
        if key not in created_foods:
            try:
                entity = slim_entity(client.create_food(name, group_id=food.get("groupId")))
            except requests.RequestException as exc:
                if _is_duplicate_food_error(str(exc)):
                    print(f"[warn] food create duplicate for '{name}', keeping for review", flush=True)
                else:
                    print(f"[warn] food create failed '{name}': {_short_text(str(exc))}", flush=True)
                entity = None
            if entity is None:
                if name not in failed:
                    failed.append(name)
                resolved.append(ingredient)
                continue
            created_foods[key] = entity
            created += 1
        resolved.append({**ingredient, "food": created_foods[key]})
    return resolved, failed, created


class DefaultUnit:
    """The unit given to counted lines ("1 onion") that parse without one.

    Uses the Mealie unit whose name, plural or abbreviation matches; when there
    is none, creates it the first time a live run needs it. A preview never
    creates it.
    """

    def __init__(self, client: MealieApiClient, name: str, dry_run: bool) -> None:
        self.client = client
        self.name = name
        self.dry_run = dry_run
        self.entity: dict[str, str] | None = None
        self.missing = False
        self.failed = False
        wanted = name.lower()
        try:
            units = client.list_units()
        except requests.RequestException as exc:
            print(f"[warn] couldn't load units for '{name}': {_short_text(str(exc))}", flush=True)
            units = []
        for unit in units:
            if not isinstance(unit, dict):
                continue
            names = {str(unit.get(key) or "").strip().lower() for key in ("name", "pluralName", "abbreviation", "pluralAbbreviation")}
            if wanted in names:
                self.entity = slim_entity(unit)
                break
        if self.entity is None:
            self.missing = True
            verb = "would create" if dry_run else "will create"
            print(f"[info] No unit named '{name}' in Mealie; CookDex {verb} it when a recipe needs it.", flush=True)
        else:
            print(f"[info] Counted items without a unit get '{self.entity['name']}'.", flush=True)

    def resolve(self) -> dict[str, str] | None:
        """The unit to use, creating it in Mealie if needed. None if creating failed."""
        if self.entity is not None:
            return self.entity
        if self.dry_run or self.failed:
            return None
        try:
            self.entity = slim_entity(self.client.create_unit(self.name))
        except requests.RequestException as exc:
            print(f"[warn] couldn't create unit '{self.name}': {_short_text(str(exc))}", flush=True)
        if self.entity is None:
            self.failed = True
        else:
            print(f"[info] Created unit '{self.name}'.", flush=True)
        return self.entity


def needs_default_unit(ingredient: dict[str, Any]) -> bool:
    return (
        _quantity_value(ingredient.get("quantity")) > 0
        and _has_entity(ingredient.get("food"))
        and not _has_entity(ingredient.get("unit"))
    )


def apply_default_unit(ingredients: list[dict[str, Any]], unit: dict[str, str]) -> tuple[list[dict[str, Any]], int]:
    """Give ``unit`` to each ingredient that has a quantity and a food but no unit."""
    updated: list[dict[str, Any]] = []
    added = 0
    for ingredient in ingredients:
        if needs_default_unit(ingredient):
            ingredient = {**ingredient, "unit": unit}
            added += 1
        updated.append(ingredient)
    return updated, added


_mealie_unreachable = mealie_unreachable


def _mealie_ai_ready(client: MealieApiClient) -> bool | None:
    """Whether Mealie has an AI provider set up. None when it won't say.

    Mealie answers a bare 500 both when no AI is set up and when the provider
    fails (a rate limit, say), so the answer can't tell those apart. This can.
    """
    try:
        settings = client.request_json("GET", "/groups/ai-providers/settings", timeout=10)
        if isinstance(settings, dict) and "defaultProviderId" in settings:
            return bool(settings["defaultProviderId"])
    except requests.RequestException:
        pass  # Needs a manager's token, and Mealie before in-app providers lacks it.
    try:
        about = client.request_json("GET", "/app/about", timeout=10)
        if isinstance(about, dict) and isinstance(about.get("enableOpenai"), bool):
            return about["enableOpenai"]
    except requests.RequestException:
        pass
    return None


@dataclass
class _AiStep:
    """What one run knows about Mealie's AI parser."""

    ready: bool | None = None
    failures_in_a_row: int = 0

    @property
    def paused(self) -> bool:
        return self.failures_in_a_row >= AI_PAUSE_AFTER

    def got_no_answer(self, exc: requests.RequestException) -> bool:
        """True when this error means the AI didn't answer, rather than the AI being off."""
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if _mealie_unreachable(exc) or status == 429:
            return True
        # A bare 500 is also what Mealie says with no AI set up, so it only
        # means "no answer" when the AI is known to be on.
        return self.ready is True and isinstance(status, int) and status >= 500


def parse_with_fallback(
    client: MealieApiClient,
    lines: list[str],
    parser_strategies: tuple[str, ...],
    confidence_threshold: float,
    local_parser: LocalIngredientParser | None = None,
    mealie_fallback: bool = True,
    ai: _AiStep | None = None,
) -> tuple[list[dict[str, Any]], str | None, list[dict[str, str]]]:
    attempts: list[dict[str, str]] = []
    local_ran = False
    for strategy in parser_strategies:
        if strategy == AI_STRATEGY and ai is not None and ai.paused:
            attempts.append({"strategy": strategy, "error": "skipped: the AI stopped answering this run", "ai_no_answer": "yes"})
            continue
        if local_ran and not mealie_fallback:
            # Only after the local parser actually ran: if it couldn't load,
            # Mealie's parsers are the only way to parse at all.
            attempts.append({"strategy": "mealie", "error": "skipped: asking Mealie when unsure is off", "local": "yes"})
            break
        if strategy == "nlp" and local_ran:
            # Mealie's nlp parser runs the same library the same way (3.28 an older
            # release of it), so it would only repeat the local answer, at seconds
            # per recipe on a large library.
            attempts.append({"strategy": strategy, "error": "skipped: same result as local", "local": "yes"})
            continue
        if strategy == LOCAL_STRATEGY:
            # Marked local so a low-confidence local result still lets the run
            # tell "Mealie didn't answer" apart from "Mealie judged the lines".
            if local_parser is None:
                attempts.append({"strategy": strategy, "error": "local parser unavailable", "local": "yes"})
                continue
            local_ran = True
            try:
                parsed = local_parser.parse(lines)
            except Exception as exc:
                attempts.append({"strategy": strategy, "error": _short_text(f"{type(exc).__name__}: {exc}"), "local": "yes"})
                continue
            if not all(_confidence(item) >= confidence_threshold for item in parsed):
                attempts.append({"strategy": strategy, "error": "below confidence threshold", "local": "yes"})
                continue
            return parsed, strategy, attempts
        try:
            parsed = client.parse_ingredients(lines, strategy=strategy)
        except requests.RequestException as exc:
            attempt = {"strategy": strategy, "error": _short_text(str(exc))}
            if _mealie_unreachable(exc):
                attempt["unreachable"] = "yes"
            if strategy == AI_STRATEGY and ai is not None and ai.got_no_answer(exc):
                attempt["ai_no_answer"] = "yes"
                ai.failures_in_a_row += 1
                if ai.paused:
                    print(
                        f"[warn] The AI didn't answer {ai.failures_in_a_row} times in a row, so this run stops asking it. "
                        "Recipes that needed it are tried again next run.",
                        flush=True,
                    )
            attempts.append(attempt)
            continue
        if strategy == AI_STRATEGY and ai is not None:
            ai.failures_in_a_row = 0
        if not parsed:
            attempts.append({"strategy": strategy, "error": "empty parser response"})
            continue
        if not all(_confidence(item) >= confidence_threshold for item in parsed):
            attempts.append({"strategy": strategy, "error": "below confidence threshold"})
            continue
        return parsed, strategy, attempts
    return [], None, attempts


def normalize_parsed_block_indexed(
    client: MealieApiClient,
    parsed_block: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int], int, list[int]]:
    """Normalize parsed ingredients. Also returns, for each normalized
    ingredient, its position in ``parsed_block``."""
    normalized: list[dict[str, Any]] = []
    positions: list[int] = []
    suspicious_reasons: dict[str, int] = {}
    dropped_blank = 0

    for position, item in enumerate(parsed_block):
        ingredient = dict(item.get("ingredient") or {})
        ingredient["food"] = ensure_food_object(client, ingredient.get("food"))
        ingredient["unit"] = slim_entity(ingredient.get("unit"))
        ingredient.pop("confidence", None)
        ingredient.pop("display", None)

        if _is_blank_ingredient(ingredient):
            dropped_blank += 1
            continue

        reason = _suspicion_reason(ingredient)
        if reason:
            suspicious_reasons[reason] = suspicious_reasons.get(reason, 0) + 1
        normalized.append(ingredient)
        positions.append(position)

    return normalized, suspicious_reasons, dropped_blank, positions


def _step_reference_ids(recipe: dict[str, Any]) -> set[str]:
    referenced: set[str] = set()
    for step in recipe.get("recipeInstructions") or []:
        if not isinstance(step, dict):
            continue
        for ref in step.get("ingredientReferences") or []:
            if isinstance(ref, dict):
                ref_id = _str_or_none(ref.get("referenceId"))
                if ref_id:
                    referenced.add(ref_id)
    return referenced


def _substitutions_payload(source: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert a source ingredient's substitutions to the shape Mealie accepts on write."""
    payload: list[dict[str, Any]] = []
    for sub in source.get("substitutions") or []:
        if not isinstance(sub, dict):
            continue
        food_id = _str_or_none(sub.get("substituteFoodId"))
        if food_id is None and isinstance(sub.get("substituteFood"), dict):
            food_id = _str_or_none(sub["substituteFood"].get("id"))
        note = sub.get("note")
        if food_id is None and _str_or_none(note) is None:
            continue
        payload.append({"substituteFoodId": food_id, "note": note})
    return payload


def _note_only_ingredient(text: str, source: dict[str, Any] | None) -> dict[str, Any]:
    """A line the parser never saw, kept exactly as the recipe had it."""
    if source is not None:
        return dict(source)
    return {"quantity": 0, "unit": None, "food": None, "note": text, "originalText": text}


def carry_ingredient_metadata(
    entries: list[tuple[str, dict[str, Any] | None]],
    line_entry_indices: list[int],
    parsed_count: int,
    parsed_positions: list[int],
    normalized: list[dict[str, Any]],
    recipe: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build the ingredient list to save: each parsed line with the
    ``referenceId``, ``title`` and ``substitutions`` of the line it replaces,
    in the recipe's order.

    ``line_entry_indices[i]`` is the entry that parser input line ``i`` came from;
    ``parsed_positions[j]`` is the parser result that ``normalized[j]`` came from.
    A line held back from the parser is never dropped: a section header ("For the
    sauce:") becomes the next line's title, and any other line is kept as it was.
    A title on a blank entry moves to the next line. Returns the merged
    ingredients and a list of problems (metadata that would be lost); a non-empty
    problem list means the recipe must not be patched.
    """
    # Without one result per line, ingredients can't be matched to lines and
    # some would be silently deleted, with or without metadata.
    mismatch = (
        f"parser returned {parsed_count} results for {len(line_entry_indices)} lines; cannot align metadata"
    )
    referenced = _step_reference_ids(recipe)

    def _label(idx: int) -> str:
        return f"line {idx + 1} ({_short_text(entries[idx][0], 60)!r})"

    if parsed_count != len(line_entry_indices):
        unaligned = [mismatch]
        for idx, (_, source) in enumerate(entries):
            if source is None:
                continue
            kinds = []
            if _str_or_none(source.get("referenceId")) in referenced:
                kinds.append("step reference")
            if _str_or_none(source.get("title")):
                kinds.append("section title")
            if _substitutions_payload(source):
                kinds.append("substitutions")
            if kinds:
                unaligned.append(f"{_label(idx)} has {', '.join(kinds)}")
        return normalized, unaligned

    survivor_by_entry = {line_entry_indices[pos]: j for j, pos in enumerate(parsed_positions)}
    sent_to_parser = set(line_entry_indices)
    merged: list[dict[str, Any]] = []
    problems: list[str] = []
    pending_title: str | None = None
    pending_header: dict[str, Any] | None = None

    for idx, (text, source) in enumerate(entries):
        fields = source or {}
        source_title = _str_or_none(fields.get("title"))
        substitutions = _substitutions_payload(fields)
        reference_id = _str_or_none(fields.get("referenceId"))
        linked = bool(reference_id and reference_id in referenced)
        target = survivor_by_entry.get(idx)

        if pending_header is not None and source_title:
            # This line names its own section, so the header above can't; keep it as written.
            merged.append(pending_header)
            pending_title = pending_header = None

        if target is None and text and idx not in sent_to_parser:
            header_title = _section_title(text)
            if header_title and not linked and not substitutions and pending_header is None and not source_title:
                pending_title = header_title
                pending_header = _note_only_ingredient(text, source)
                continue
            ingredient = _note_only_ingredient(text, source)
            if pending_title and not source_title:
                ingredient["title"] = pending_title
            pending_title = pending_header = None
            merged.append(ingredient)
            continue

        if target is None:
            # A blank entry, or a line the parser returned blank (which sends
            # the recipe to review elsewhere).
            if linked:
                problems.append(f"{_label(idx)} is linked from a step but was dropped")
            if substitutions:
                problems.append(f"{_label(idx)} has substitutions but was dropped")
            if source_title:
                pending_title = source_title
            continue

        ingredient = dict(normalized[target])
        if reference_id:
            ingredient["referenceId"] = reference_id
        title = source_title or pending_title
        pending_title = pending_header = None
        if title:
            ingredient["title"] = title
        if substitutions:
            ingredient["substitutions"] = substitutions
        merged.append(ingredient)

    if pending_header is not None:
        # A header with nothing after it names no section; keep it as written.
        merged.append(pending_header)
    return merged, problems


def _bool_or_none(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in {0, 1}:
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
    return None


def _recipe_updated_at(recipe: dict[str, Any]) -> str:
    for key in ("updatedAt", "dateUpdated", "createdAt"):
        value = _str_or_none(recipe.get(key))
        if value:
            return value
    return ""


def _load_scan_cache(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    cache: dict[str, dict[str, str]] = {}
    for slug, payload in raw.items():
        if not isinstance(slug, str) or not isinstance(payload, dict):
            continue
        updated_at = _str_or_none(payload.get("updated_at")) or ""
        status = _str_or_none(payload.get("status")) or ""
        checked_at = _str_or_none(payload.get("checked_at")) or ""
        if not updated_at or not status:
            continue
        cache[slug] = {"updated_at": updated_at, "status": status, "checked_at": checked_at}
    return cache


def _save_scan_cache(path: Path, cache: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(cache, indent=2, sort_keys=True))


def _set_scan_cache(
    cache: dict[str, dict[str, str]],
    *,
    slug: str,
    updated_at: str,
    status: str,
) -> None:
    if not slug or not updated_at or not status:
        return
    cache[slug] = {
        "updated_at": updated_at,
        "status": status,
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _build_candidate_slugs(
    recipes: list[dict[str, Any]],
    *,
    cache: dict[str, dict[str, str]],
    recheck_review: bool,
    no_cache: bool = False,
    skip_planned: bool = True,
) -> tuple[list[str], int, int, dict[str, str]]:
    slugs: list[str] = []
    skipped_cached = 0
    missing_parse_flag = 0
    updated_at_map: dict[str, str] = {}
    for recipe in recipes:
        if not isinstance(recipe, dict):
            continue
        slug = _str_or_none(recipe.get("slug"))
        if not slug:
            continue
        updated_at = _recipe_updated_at(recipe)
        updated_at_map[slug] = updated_at
        parsed_flag = _bool_or_none(recipe.get("hasParsedIngredients"))
        if parsed_flag is True:
            continue
        if parsed_flag is False:
            slugs.append(slug)
            continue

        missing_parse_flag += 1
        if no_cache:
            slugs.append(slug)
            continue
        entry = cache.get(slug) or {}
        cache_updated_at = _str_or_none(entry.get("updated_at"))
        status = _str_or_none(entry.get("status")) or ""
        if cache_updated_at and cache_updated_at == updated_at:
            if status in {"already_parsed", "empty", "parsed"}:
                skipped_cached += 1
                continue
            # "planned_parse" and "planned_review" are what a preview found.
            # Another preview can skip them, but nothing happened yet, so a
            # real run must parse (or tag) them.
            if status in {"planned_parse", "planned_review"} and skip_planned:
                skipped_cached += 1
                continue
            if status == "needs_review" and not recheck_review:
                skipped_cached += 1
                continue
        slugs.append(slug)
    return slugs, skipped_cached, missing_parse_flag, updated_at_map


def _load_local_parser(client: MealieApiClient) -> LocalIngredientParser | None:
    """Load Mealie's foods and units once for the local strategy. On failure the
    run carries on with the strategies that ask Mealie."""
    started = time.monotonic()
    try:
        local_parser = LocalIngredientParser.from_client(client)
    except LocalParserUnavailable as exc:
        print(f"[warn] Parsing in CookDex is off for this run: {exc}.", flush=True)
        return None
    except requests.RequestException as exc:
        print(
            f"[warn] Parsing in CookDex is off for this run: couldn't load foods and units from Mealie "
            f"({_short_text(str(exc))}).",
            flush=True,
        )
        return None
    print(
        f"[info] Parsing in CookDex, matching against {len(local_parser.matcher.foods_by_alias)} food names and "
        f"{len(local_parser.matcher.units_by_alias)} unit names ({time.monotonic() - started:.1f}s to load).",
        flush=True,
    )
    return local_parser


def run_parser(client: MealieApiClient, config: ParserRunConfig) -> ParserRunSummary:
    if not 0 < config.confidence_threshold <= 1:
        raise ValueError("confidence threshold must be between 0 and 1")

    print(
        f"[start] Ingredient Parser -- "
        f"strategies={','.join(config.parser_strategies)} "
        f"confidence={config.confidence_threshold:.0%} "
        f"dry_run={config.dry_run}"
        + (f" max_recipes={config.max_recipes}" if config.max_recipes else "")
        + (f" force_parser={config.force_parser}" if config.force_parser else "")
        + (" no_cache=True" if config.no_cache else ""),
        flush=True,
    )

    config.output_dir.mkdir(parents=True, exist_ok=True)

    all_recipes = client.get_recipes(per_page=config.page_size)
    # Build a slug→recipe lookup so we can skip per-recipe API re-fetches.
    recipe_by_slug: dict[str, dict[str, Any]] = {}
    for _r in all_recipes:
        _slug = _str_or_none(_r.get("slug"))
        if _slug:
            recipe_by_slug[_slug] = _r
    cache_path = config.output_dir / config.scan_cache_filename
    scan_cache = _load_scan_cache(cache_path)
    slugs, skipped_cached, missing_parse_flag, updated_at_map = _build_candidate_slugs(
        all_recipes,
        cache=scan_cache,
        recheck_review=config.recheck_review,
        no_cache=config.no_cache,
        skip_planned=config.dry_run,
    )
    # Recipes an earlier preview already found parseable still count in this
    # preview's result, so previewing twice doesn't report zero.
    # Only count the ones the cache skipped; a candidate gets parsed again and
    # counted then. A preview capped to a few recipes reports only those.
    planned_earlier = 0
    if config.dry_run and not config.no_cache and config.max_recipes is None:
        candidates = set(slugs)
        planned_earlier = sum(
            1
            for slug, entry in scan_cache.items()
            if entry.get("status") == "planned_parse"
            and updated_at_map.get(slug) == entry.get("updated_at")
            and slug not in candidates
        )
    if missing_parse_flag:
        print(
            f"[info] /recipes payload missing hasParsedIngredients for {missing_parse_flag} recipes; "
            "using local parse-scan cache to avoid full rescans.",
            flush=True,
        )
    if skipped_cached:
        print(f"[info] Candidate cache skipped {skipped_cached} unchanged recipe(s).", flush=True)

    if config.after_slug:
        if config.after_slug in slugs:
            slugs = slugs[slugs.index(config.after_slug) + 1 :]
            print(f"[info] Resuming after '{config.after_slug}'", flush=True)
        else:
            print(f"[warn] AFTER_SLUG '{config.after_slug}' not found; starting from beginning.", flush=True)

    if config.max_recipes is not None:
        slugs = slugs[: config.max_recipes]

    summary = ParserRunSummary(total_candidates=len(slugs), skipped_cached=skipped_cached, planned_earlier=planned_earlier)
    if not slugs:
        print("[done] No unparsed recipes found.", flush=True)
        _save_scan_cache(cache_path, scan_cache)
        return summary

    tag_mgr = ReviewTagManager(client, config.review_tag_name, config.dry_run)
    reviews: list[dict[str, Any]] = []
    successes: list[str] = []
    planned_foods: set[str] = set()
    created_foods: dict[str, dict[str, str]] = {}
    default_unit = DefaultUnit(client, config.default_unit, config.dry_run) if config.default_unit else None

    # Prefetch full recipes concurrently — list endpoint omits ingredients.
    needs_fetch = [
        s for s in slugs
        if "recipeIngredient" not in recipe_by_slug.get(s, {})
        and "ingredients" not in recipe_by_slug.get(s, {})
    ]
    if needs_fetch:
        PREFETCH_WORKERS = 8
        print(f"[info] Prefetching {len(needs_fetch)} full recipes ({PREFETCH_WORKERS} workers)...", flush=True)
        prefetch_errors: dict[str, str] = {}

        def _fetch_one(s: str) -> tuple[str, dict[str, Any] | None, str | None]:
            # Each thread gets its own client to avoid sharing requests.Session.
            thread_client = MealieApiClient(
                base_url=client.base_url,
                api_key=client.api_key,
                timeout_seconds=client.timeout_seconds,
                retries=client.retries,
                backoff_seconds=client.backoff_seconds,
            )
            try:
                return s, thread_client.get_recipe(s), None
            except requests.RequestException as exc:
                return s, None, str(exc)

        fetching = Progress("Reading recipes", len(needs_fetch))
        with ThreadPoolExecutor(max_workers=PREFETCH_WORKERS) as pool:
            futures = {pool.submit(_fetch_one, s): s for s in needs_fetch}
            done = 0
            for future in as_completed(futures):
                s, data, err = future.result()
                done += 1
                fetching.advance()
                if data is not None:
                    recipe_by_slug[s] = data
                elif err:
                    prefetch_errors[s] = err
                if done % 500 == 0:
                    print(f"[info] Prefetched {done}/{len(needs_fetch)} recipes...", flush=True)

        print(
            f"[info] Prefetch complete: {len(needs_fetch) - len(prefetch_errors)} fetched"
            + (f", {len(prefetch_errors)} failed" if prefetch_errors else ""),
            flush=True,
        )

    local_parser = _load_local_parser(client) if LOCAL_STRATEGY in config.parser_strategies else None

    strategies = config.parser_strategies
    ai = _AiStep()
    if AI_STRATEGY in strategies and config.mealie_fallback and not config.force_parser:
        ai.ready = _mealie_ai_ready(client)
        if ai.ready is False:
            strategies = tuple(s for s in strategies if s != AI_STRATEGY)
            print("[info] Mealie has no AI set up, so its AI parser won't be asked.", flush=True)

    def latest_copy(slug: str, recipe: dict[str, Any], state: dict[str, Any]) -> dict[str, Any] | None:
        """The recipe as Mealie has it now, read once per recipe just before the
        first write. None when it changed since the run read it, or can't be read:
        the recipe is then left alone and tried again next run."""
        if "recipe" not in state:
            try:
                fresh = client.get_recipe(slug)
            except requests.RequestException as exc:
                reviews.append({"slug": slug, "name": recipe.get("name") or slug, "reason": "recipe_fetch_failed", "error": str(exc)})
                fresh = None
            else:
                if stamp(fresh) != stamp(recipe):
                    print(f"[skip] {slug}: changed in Mealie during the run; left as it is.", flush=True)
                    summary.changed_during_run += 1
                    fresh = None
            state["recipe"] = fresh
        return state["recipe"]

    def send_to_review(
        slug: str,
        recipe: dict[str, Any],
        state: dict[str, Any],
        review: dict[str, Any],
        status: str = "needs_review",
    ) -> None:
        """Record *review*, tag the recipe for review, and remember it in the cache.

        A preview caches it as "planned_review", which only other previews
        skip, so the next live run looks at the recipe again and tags it.
        """
        tags = recipe.get("tags") or []
        if not config.dry_run and tag_mgr.has_tag(tags) is False:
            fresh = latest_copy(slug, recipe, state)
            if fresh is None:
                return
            tags = fresh.get("tags") or []
        reviews.append(review)
        if tag_mgr.ensure_tagged(slug, tags):
            summary.tagged_for_review += 1
        _set_scan_cache(
            scan_cache,
            slug=slug,
            updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
            status="planned_review" if config.dry_run else status,
        )

    unreachable_in_a_row = 0
    # Shown on the run and on runs waiting for this one: "142 of 4,397".
    parsing = Progress("Parsing ingredients", len(slugs))
    for idx, slug in enumerate(slugs, start=1):
        if unreachable_in_a_row >= UNREACHABLE_STOP_AFTER:
            print(
                f"[error] Mealie's parser didn't answer for {unreachable_in_a_row} recipes in a row, so the run stopped "
                f"after {idx - 1} of {summary.total_candidates}. Recipes it didn't reach are tried again next run.",
                flush=True,
            )
            break
        parsing.advance()
        started = time.monotonic()
        latest: dict[str, Any] = {}  # this recipe as read again just before a write

        try:
            recipe = recipe_by_slug.get(slug)
            if recipe is None or ("recipeIngredient" not in recipe and "ingredients" not in recipe):
                if needs_fetch and slug in prefetch_errors:
                    reviews.append({"slug": slug, "name": "<unknown>", "reason": "recipe_fetch_failed", "error": prefetch_errors[slug]})
                    continue
                # Fallback: recipe appeared after initial fetch.
                try:
                    recipe = client.get_recipe(slug)
                except requests.RequestException as exc:
                    reviews.append({"slug": slug, "name": "<unknown>", "reason": "recipe_fetch_failed", "error": str(exc)})
                    continue

            recipe_name = str(recipe.get("name") or slug)
            try:
                raw_entries = extract_raw_entries(recipe)
            except AlreadyParsed:
                summary.skipped_already_parsed += 1
                _set_scan_cache(
                    scan_cache,
                    slug=slug,
                    updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
                    status="already_parsed",
                )
                continue

            if not any(text for text, _ in raw_entries):
                summary.skipped_empty += 1
                _set_scan_cache(
                    scan_cache,
                    slug=slug,
                    updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
                    status="empty",
                )
                continue

            raw_lines, line_entry_indices, held_back = sanitize_raw_entries(raw_entries)
            if held_back:
                print(f"[info] {slug}: kept {held_back} header or note line(s) as written.", flush=True)
            if not raw_lines:
                summary.skipped_empty += 1
                _set_scan_cache(
                    scan_cache,
                    slug=slug,
                    updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
                    status="empty",
                )
                continue

            parsed_block, parser_used, attempts = parse_with_fallback(
                client,
                [normalize_inch_marks(line) for line in raw_lines],
                strategies,
                config.confidence_threshold,
                local_parser,
                config.mealie_fallback,
                ai,
            )
            judged = any(not a.get("unreachable") and not a.get("local") and a.get("error") in ("empty parser response", "below confidence threshold") for a in attempts)
            if parser_used is None and not judged and any(a.get("unreachable") for a in attempts):
                # Mealie didn't answer, so nothing is known about these lines. Don't tag
                # the recipe for review or remember it as reviewed: the next run retries it.
                unreachable_in_a_row += 1
                reviews.append({"slug": slug, "name": recipe_name, "reason": "mealie_unreachable", "attempts": attempts})
                print(f"[warn] {idx}/{summary.total_candidates} {slug}: Mealie's parser didn't answer; trying it again next run.", flush=True)
                continue
            if parser_used is not None or judged:
                unreachable_in_a_row = 0
            if parser_used is None and any(a.get("ai_no_answer") for a in attempts):
                # The AI was the last parser that could have read these lines and it
                # never answered, so no one has judged them. The next run retries it.
                summary.ai_no_answer += 1
                reviews.append({"slug": slug, "name": recipe_name, "reason": "ai_no_answer", "attempts": attempts})
                print(f"[warn] {idx}/{summary.total_candidates} {slug}: the AI didn't answer; trying it again next run.", flush=True)
                continue
            if parser_used is None:
                send_to_review(
                    slug,
                    recipe,
                    latest,
                    {
                        "slug": slug,
                        "name": recipe_name,
                        "reason": "parser_failed_threshold",
                        "raw_lines": raw_lines,
                        "attempts": attempts,
                    },
                )
                continue

            # The PATCH replaces the whole ingredient list, so a result per line is
            # the only way to be sure no line is silently deleted.
            if len(parsed_block) != len(raw_lines):
                send_to_review(
                    slug,
                    recipe,
                    latest,
                    {
                        "slug": slug,
                        "name": recipe_name,
                        "reason": "parser_count_mismatch",
                        "parser": parser_used,
                        "raw_lines": raw_lines,
                        "details": [f"parser returned {len(parsed_block)} results for {len(raw_lines)} lines"],
                    },
                )
                continue

            # The parser saw the line tidied (fractions and inch marks written
            # out); the recipe keeps the line as written.
            for item, entry_index in zip(parsed_block, line_entry_indices):
                if isinstance(item.get("ingredient"), dict) and item["ingredient"].get("originalText"):
                    item["ingredient"]["originalText"] = raw_entries[entry_index][0]
            normalized, suspicious_reasons, dropped_blank, parsed_positions = normalize_parsed_block_indexed(
                client, parsed_block
            )
            if dropped_blank:
                summary.dropped_blank_ingredients += dropped_blank
                # A blank result for a line that had text would delete that line.
                kept = set(parsed_positions)
                lost = sum(1 for pos, line in enumerate(raw_lines) if pos not in kept and line.strip())
                if lost:
                    suspicious_reasons["blank_parse_result"] = lost
            if not normalized:
                send_to_review(
                    slug,
                    recipe,
                    latest,
                    {
                        "slug": slug,
                        "name": recipe_name,
                        "reason": "no_usable_ingredients_after_cleanup",
                        "parser": parser_used,
                        "raw_lines": raw_lines,
                    },
                )
                continue
            normalized, metadata_problems = carry_ingredient_metadata(
                raw_entries,
                line_entry_indices,
                len(parsed_block),
                parsed_positions,
                normalized,
                recipe,
            )
            if metadata_problems:
                print(
                    f"[warn] {slug}: parsing would lose ingredient metadata; sending to review.",
                    flush=True,
                )
                send_to_review(
                    slug,
                    recipe,
                    latest,
                    {
                        "slug": slug,
                        "name": recipe_name,
                        "reason": "ingredient_metadata_would_be_lost",
                        "parser": parser_used,
                        "raw_lines": raw_lines,
                        "details": metadata_problems,
                    },
                )
                continue
            if suspicious_reasons:
                send_to_review(
                    slug,
                    recipe,
                    latest,
                    {
                        "slug": slug,
                        "name": recipe_name,
                        "reason": "suspicious_result",
                        "parser": parser_used,
                        "raw_lines": raw_lines,
                        "parsed": normalized,
                        "suspicious_reasons": suspicious_reasons,
                    },
                )
                continue

            units_added = 0
            if default_unit is not None and any(needs_default_unit(i) for i in normalized):
                unit = default_unit.resolve()
                if unit is not None:
                    normalized, units_added = apply_default_unit(normalized, unit)
                elif config.dry_run:
                    units_added = sum(1 for i in normalized if needs_default_unit(i))
                # A unit that couldn't be created leaves the lines without one,
                # as they would be with the option off.

            new_foods = pending_food_names(normalized)
            if config.dry_run:
                for name in new_foods:
                    if name.lower() not in planned_foods:
                        planned_foods.add(name.lower())
                        print(f"[plan] would create food '{name}'", flush=True)
                _set_scan_cache(
                    scan_cache,
                    slug=slug,
                    updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
                    status="planned_parse",
                )
            else:
                # Read the recipe again just before writing; one edited in Mealie
                # since the run read it is left alone.
                if latest_copy(slug, recipe, latest) is None:
                    continue
                normalized, failed_foods, created = resolve_pending_foods(client, normalized, created_foods)
                summary.foods_created += created
                if created and local_parser is not None:
                    # Later recipes match the new foods, as Mealie's parser would.
                    for food in created_foods.values():
                        local_parser.matcher.add_food(food)
                if failed_foods:
                    send_to_review(
                        slug,
                        recipe,
                        latest,
                        {
                            "slug": slug,
                            "name": recipe_name,
                            "reason": "food_create_failed",
                            "parser": parser_used,
                            "raw_lines": raw_lines,
                            "foods": failed_foods,
                        },
                    )
                    continue
                try:
                    kept_recipes.own_edit(client, slug, lambda: client.patch_recipe_ingredients(slug, normalized))
                except requests.RequestException as exc:
                    send_to_review(
                        slug,
                        recipe,
                        latest,
                        {
                            "slug": slug,
                            "name": recipe_name,
                            "reason": "patch_failed",
                            "parser": parser_used,
                            "error": str(exc),
                            "parsed": normalized,
                        },
                        status="patch_failed",
                    )
                    continue
                _set_scan_cache(
                    scan_cache,
                    slug=slug,
                    updated_at=updated_at_map.get(slug, _recipe_updated_at(recipe)),
                    status="parsed",
                )

            if tag_mgr.ensure_untagged(slug, (latest.get("recipe") or recipe).get("tags") or []):
                summary.untagged_on_success += 1
            successes.append(recipe_name)
            summary.parsed_successfully += 1
            summary.default_units_added += units_added
            print(
                f"[ok] {idx}/{summary.total_candidates} {slug} parser={parser_used} ingredients={len(normalized)} duration={time.monotonic() - started:.2f}s",
                flush=True,
            )
            if config.delay_seconds > 0:
                time.sleep(config.delay_seconds)
        except Exception as exc:
            # One odd recipe or parser reply must not abort the run and lose the
            # review file and cache progress.
            print(f"[warn] {slug}: unexpected error: {_short_text(str(exc))}", flush=True)
            reviews.append({"slug": slug, "name": slug, "reason": "unexpected_error", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            # Save cache every 100 recipes so progress survives crashes
            if idx % 100 == 0:
                _save_scan_cache(cache_path, scan_cache)
            # Progress every 200 recipes or at the end
            should_emit = (
                idx == summary.total_candidates
                or idx % 200 == 0
            )
            if should_emit:
                pct = round(100 * idx / summary.total_candidates)
                print(
                    f"[info] {idx}/{summary.total_candidates} scanned ({pct}%) "
                    f"-- {summary.parsed_successfully} parsed, "
                    f"{len(reviews)} review, "
                    f"{summary.skipped_already_parsed} skipped",
                    flush=True,
                )

    if successes:
        success_path = config.output_dir / config.success_log_filename
        atomic_write_text(success_path, "\n".join(successes))
        print(f"[done] Parsed {len(successes)} recipes. Wrote {success_path}", flush=True)
    if reviews:
        review_path = config.output_dir / config.low_confidence_filename
        atomic_write_text(review_path, json.dumps(reviews, indent=2))
        # Recipes waiting on the AI are retried next run; no one needs to look at them.
        summary.requires_review = sum(1 for review in reviews if review.get("reason") != "ai_no_answer")
        summary.failed = sum(1 for review in reviews if review.get("reason") in FAILURE_REVIEW_REASONS)
        if summary.requires_review:
            print(f"[warn] {summary.requires_review} recipes need review. Wrote {review_path}", flush=True)
        if summary.ai_no_answer:
            print(f"[warn] The AI didn't answer for {summary.ai_no_answer} recipes; they're tried again next run.", flush=True)
    summary.foods_planned = len(planned_foods)
    if summary.default_units_added and default_unit is not None:
        verb = "would get" if config.dry_run else "got"
        print(f"[info] {summary.default_units_added} counted ingredient(s) {verb} the unit '{default_unit.name}'.", flush=True)
    if planned_foods:
        print(f"[plan] {len(planned_foods)} new food(s) would be created on a live run.", flush=True)
    _save_scan_cache(cache_path, scan_cache)
    return summary


def main() -> int:
    args = build_parser().parse_args()
    config = apply_cli_overrides(parser_run_config(), args)
    mealie_url = resolve_mealie_url()
    mealie_api_key = resolve_mealie_api_key(required=True)

    client = MealieApiClient(
        base_url=mealie_url,
        api_key=mealie_api_key,
        timeout_seconds=config.timeout_seconds,
        retries=config.request_retries,
        backoff_seconds=config.request_backoff_seconds,
    )
    summary = run_parser(client, config)
    print(
        f"[done] {summary.parsed_successfully}/{summary.total_candidates} ingredients parsed"
        + (f", {summary.requires_review} need review" if summary.requires_review else ""),
        flush=True,
    )
    emit_summary({
        "__title__": "Ingredient Parser",
        "Candidates": summary.total_candidates,
        "Parsed": summary.parsed_successfully + summary.planned_earlier,
        "Needs Review": summary.requires_review,
        "Skipped (empty)": summary.skipped_empty,
        "Skipped (parsed)": summary.skipped_already_parsed,
        "Skipped (cache)": summary.skipped_cached,
        "Dropped (blank)": summary.dropped_blank_ingredients,
        "Tagged for Review": summary.tagged_for_review,
        "Untagged on Success": summary.untagged_on_success,
        ("Foods to Create" if config.dry_run else "Foods Created"): (
            summary.foods_planned if config.dry_run else summary.foods_created
        ),
        **(
            {"Changed During Run": summary.changed_during_run}
            if summary.changed_during_run
            else {}
        ),
        **(
            {"AI Didn't Answer": summary.ai_no_answer}
            if summary.ai_no_answer
            else {}
        ),
        **(
            {f"Unit '{config.default_unit}' Added": summary.default_units_added}
            if config.default_unit
            else {}
        ),
    })
    return 1 if summary.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
