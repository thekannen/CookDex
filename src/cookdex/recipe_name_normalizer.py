"""Recipe Name Normalizer.

Cleans up recipe names that were auto-generated from URL slugs during import,
turning strings like "how-to-make-chicken-pasta-recipe" into "Chicken Pasta".

Transformations applied (in order):
  1. Replace hyphens and underscores with spaces.
  2. Collapse repeated whitespace.
  3. Strip common URL-artifact prefixes: "how to make", "how to cook",
     "how to", and "recipe for" on slug-style names. A bare leading "make" or
     "cook" stays ("Make-Ahead Mashed Potatoes", "Cook Out Burgers").
  4. Strip trailing word "recipe".
  5. Smart title-case (preserves small words, apostrophes, and acronyms).

A recipe is a candidate for renaming when its name is entirely lowercase
(i.e. it was never given proper casing by a human).  You can also force all
recipes through the normalizer with --all.

Writes PATCH calls to Mealie via the HTTP API.  Use DRY_RUN=true (the default)
to preview changes without writing anything.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection

from titlecase import titlecase

from . import kept_recipes
from .api_client import MealieApiClient
from .config import env_or_config, resolve_mealie_api_key, resolve_mealie_url, resolve_repo_path, to_bool
from .reporting import emit_items, emit_summary, load_apply_plan
from .slug_repair import mealie_slug

DEFAULT_REPORT = "reports/recipe_name_normalize_report.json"
DEFAULT_WORKERS = 8


# Ordered from most-specific to least-specific.
_PREFIX_PATTERNS: list[re.Pattern] = [
    re.compile(r"^how\s+to\s+(?:make|cook)\s+", re.IGNORECASE),
    re.compile(r"^how\s+to\s+", re.IGNORECASE),
]
# Only on a slug ("recipe-for-banana-bread"): a typed "Recipe for Disaster
# Cake" is a title someone chose.
_SLUG_PREFIX_RE = re.compile(r"^recipe\s+for\s+", re.IGNORECASE)
_SUFFIX_PATTERN = re.compile(r"\s+recipe$", re.IGNORECASE)

# SEO decoration scraped along with the title.
_SITE_TAIL_RE = re.compile(r"\s*[|•]\s*.*$")  # "Chicken Stir Fry | The Best Recipe!"
_EXCLAIM_PAREN_RE = re.compile(r"\s*\([^)]*!\s*\)\s*$")  # "Cookies (Seriously!)"
_RECIPE_TAIL_RE = re.compile(
    r"\s+recipe(?:\s+(?:video|easy|ideas?|with\s+video))*\s*$", re.IGNORECASE
)  # "tikka masala recipe video", "lentil soup recipe easy"
_VIDEO_TAIL_RE = re.compile(r"\s+(?:with\s+)?video\s*$", re.IGNORECASE)
_SHOUTED_HYPE_RE = re.compile(r"^(?:THE\s+BEST|BEST\s+EVER|THE\s+ULTIMATE|THE\s+EASIEST)\b\s*")
_SLUG_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)+$")
_SLUG_COPY_SUFFIX_RE = re.compile(r"-\d{1,2}$")  # "banana-bread-2" from a slug collision
_LETTERS_RE = re.compile(r"[^\W\d_]{2,}")

# Common food/cooking abbreviations that should stay uppercase.
_ACRONYMS: dict[str, str] = {
    "bbq": "BBQ", "blt": "BLT", "gf": "GF", "diy": "DIY",
    "pb": "PB", "pbj": "PBJ", "xo": "XO", "hk": "HK",
    "thc": "THC", "vgf": "VGF", "ac": "AC",
}
_ACRONYM_WORD_RE = re.compile(r"^([^A-Za-z0-9]*)([A-Za-z0-9]+)((?:'[A-Za-z]+)?[^A-Za-z0-9]*)$")


def _titlecase_acronym_callback(word: str, **_kwargs: Any) -> str | None:
    match = _ACRONYM_WORD_RE.match(word)
    if not match:
        return None
    leading, core, trailing = match.groups()
    replacement = _ACRONYMS.get(core.lower())
    if replacement is None:
        return None
    return f"{leading}{replacement}{trailing.lower()}"


def _smart_title_case(text: str) -> str:
    """Title-case *text* with project acronym preservation."""
    if not text.strip():
        return text
    return titlecase(text.lower(), callback=_titlecase_acronym_callback)


_COPY_MARKER_RE = re.compile(r"\s+\((\d+)\)\s*$")  # Mealie names duplicates "Name (1)"


# "Ã" or "Â" followed by what a UTF-8 continuation byte looks like in
# Windows-1252, or "â€" (the start of a curly quote or dash). A lone "Ã" or
# "Â" before a letter is real text: "PÃO", "MÂCHE".
_MOJIBAKE_RE = re.compile("[ÂÃ][\u00a0-\u00bf€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ]|â€")
# "”" is E2 80 9D in UTF-8; 9D has no Windows-1252 character, so scrapers keep
# only the "â€" and the byte has to be put back.
_LOST_RIGHT_QUOTE_RE = re.compile(rb"\xe2\x80(?![\x80-\xbf])")
# A run of characters that Windows-1252 maps from bytes 0x80-0xFF.
_HIGH_CP1252_RUN_RE = re.compile("[\u00a0-\u00ff€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ]+")


def _redecode_run(match: re.Match[str]) -> str:
    run = match.group()
    try:
        return _LOST_RIGHT_QUOTE_RE.sub(b"\xe2\x80\x9d", run.encode("cp1252")).decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return run


def repair_mojibake(text: str) -> str:
    """Undo UTF-8 text that was decoded as Windows-1252, once or twice over.

    Scrapers sometimes store "Café" as "CafÃ©" or a curly quote as
    "Ã¢â‚¬Å“". Text without those tell-tale sequences is returned unchanged.
    Each run of such characters is re-decoded on its own and kept as it is
    unless it decodes cleanly, so real accents next to it ("CafÃ© crème")
    survive and no character is ever dropped.
    """
    fixed = text
    for _ in range(3):
        if not _MOJIBAKE_RE.search(fixed):
            break
        candidate = _HIGH_CP1252_RUN_RE.sub(_redecode_run, fixed)
        if candidate == fixed:
            break
        fixed = candidate
    return fixed


def normalize_recipe_name(raw: str, *, taken_slugs: Collection[str] = ()) -> str:
    """Return a cleaned version of *raw*, or the original if no change needed.

    A slug-style name's trailing "-N" is a slug collision ("banana-bread-2")
    only when another recipe holds the base slug (in *taken_slugs*);
    otherwise it's part of the name ("french-75").
    """
    repaired = repair_mojibake(raw)
    if _MOJIBAKE_RE.search(repaired):
        # Couldn't be repaired; changing its case would only garble it further.
        return raw
    if repaired != raw:
        # Quotes around a whole title are scraper leftovers once repaired.
        cleaned = repaired.strip().strip("\u201c\u201d\"'").strip()
        return normalize_recipe_name(cleaned, taken_slugs=taken_slugs) if cleaned else raw
    marker = _COPY_MARKER_RE.search(raw)
    if marker:
        # Clean the name itself, then keep Mealie's copy marker so the result
        # doesn't collide with the original recipe's name.
        cleaned = normalize_recipe_name(raw[: marker.start()], taken_slugs=taken_slugs)
        return f"{cleaned} ({marker.group(1)})"
    stripped = raw.strip()
    from_slug = bool(_SLUG_NAME_RE.match(stripped))
    name = raw
    if from_slug:
        collision = _SLUG_COPY_SUFFIX_RE.search(stripped)
        if collision and stripped[: collision.start()] in taken_slugs:
            name = stripped[: collision.start()]
    name = _SITE_TAIL_RE.sub("", unicodedata.normalize("NFC", name))
    name = _EXCLAIM_PAREN_RE.sub("", name)
    name = _SHOUTED_HYPE_RE.sub("", name.strip())
    name = name.replace("-", " ").replace("_", " ")
    name = re.sub(r"\s+", " ", name).strip()
    for pat in _PREFIX_PATTERNS + ([_SLUG_PREFIX_RE] if from_slug else []):
        name = pat.sub("", name).strip()
    name = _RECIPE_TAIL_RE.sub("", name).strip()
    name = _VIDEO_TAIL_RE.sub("", name).strip()
    name = _SUFFIX_PATTERN.sub("", name).strip()
    # Recompose after the case change: "İ" lowercases to "i" plus a combining dot.
    return unicodedata.normalize("NFC", _smart_title_case(name)) if name else raw


def _looks_unformatted(name: str) -> bool:
    """True when the name has no uppercase letters, indicating it was
    auto-generated from a URL slug or import and never human-edited."""
    return not any(c.isupper() for c in name)


def _has_shouted_words(name: str) -> bool:
    """Two all-caps words in a row, in any script ("EASY SOUP", "ÄPFEL KUCHEN")."""
    # Edge punctuation and apostrophes don't break a word: "QUICK," and "L'OIGNON" count.
    words = [w.strip(".,!?:;\"'()").replace("'", "").replace("\u2019", "") for w in name.split()]
    return any(
        _LETTERS_RE.fullmatch(a) and _LETTERS_RE.fullmatch(b) and a.isupper() and b.isupper()
        for a, b in zip(words, words[1:])
    )


def _has_seo_noise(name: str) -> bool:
    """True when a human-cased title still carries scraped SEO decoration."""
    return bool(
        _SITE_TAIL_RE.search(name)
        or _EXCLAIM_PAREN_RE.search(name)
        or _has_shouted_words(name)
    )


def _should_normalize(recipe: dict[str, Any], *, force_all: bool, taken_slugs: Collection[str] = ()) -> bool:
    name = str(recipe.get("name") or "").strip()
    slug = str(recipe.get("slug") or "").strip()
    if not name or not slug:
        return False
    if force_all:
        return normalize_recipe_name(name, taken_slugs=taken_slugs) != name
    garbled = repair_mojibake(name) != name
    return (garbled or _looks_unformatted(name) or _has_seo_noise(name)) and normalize_recipe_name(name, taken_slugs=taken_slugs) != name


@dataclass
class NameAction:
    slug: str
    old_name: str
    new_name: str
    conflict: str = ""  # "existing" or "duplicate", when the new name isn't free
    conflict_with: str = ""
    updated_at: str = ""


def _name_key(name: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", unicodedata.normalize("NFC", name).casefold()).split())


def mark_conflicts(actions: list[NameAction], recipes: list[dict[str, Any]]) -> int:
    """Flag renames whose new name another recipe already has or will get.

    A recipe that is itself renamed in this batch no longer holds its old
    name, so it doesn't count. Returns how many actions were flagged.
    """
    renamed_away = {a.slug for a in actions if _name_key(a.new_name) != _name_key(a.old_name)}
    holders: dict[str, list[tuple[str, str]]] = {}
    for recipe in recipes:
        slug = str(recipe.get("slug") or "")
        if slug in renamed_away:
            continue
        holders.setdefault(_name_key(str(recipe.get("name") or "")), []).append((slug, str(recipe.get("name") or "")))
    new_keys: dict[str, int] = {}
    for action in actions:
        new_keys[_name_key(action.new_name)] = new_keys.get(_name_key(action.new_name), 0) + 1
    flagged = 0
    for action in actions:
        key = _name_key(action.new_name)
        others = [name for slug, name in holders.get(key, []) if slug != action.slug]
        if others:
            action.conflict, action.conflict_with = "existing", others[0]
        elif new_keys[key] > 1:
            action.conflict, action.conflict_with = "duplicate", action.new_name
        else:
            continue
        flagged += 1
    return flagged


def _free_slug(name: str, taken: set[str]) -> str:
    """Mealie's slug for *name*, with a -2, -3... suffix if another recipe has it."""
    base = mealie_slug(name)
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    taken.add(slug)
    return slug


def _analyze_recipe(
    recipe: dict[str, Any], *, force_all: bool, taken_slugs: Collection[str] = ()
) -> NameAction | None:
    if not _should_normalize(recipe, force_all=force_all, taken_slugs=taken_slugs):
        return None
    old_name = str(recipe.get("name") or "").strip()
    new_name = normalize_recipe_name(old_name, taken_slugs=taken_slugs)
    if new_name == old_name:
        return None
    return NameAction(slug=str(recipe.get("slug") or ""), old_name=old_name, new_name=new_name)


class RecipeNameNormalizer:
    def __init__(
        self,
        client: MealieApiClient,
        *,
        dry_run: bool = True,
        apply: bool = False,
        force_all: bool = False,
        report_file: Path | str = DEFAULT_REPORT,
        workers: int = DEFAULT_WORKERS,
    ) -> None:
        self.client = client
        self.dry_run = dry_run
        self.apply = apply
        self.force_all = force_all
        self.report_file = Path(report_file)
        self.workers = workers

    def _apply_concurrent(
        self, actions: list[NameAction], all_slugs: set[str] | None = None
    ) -> tuple[list[dict], int, int]:
        action_log: list[dict] = []
        applied = 0
        failed = 0
        # Pick every new slug up front, so two renames (or a rename and an
        # existing recipe) never ask for the same one. A recipe renamed in this
        # batch holds its old slug until its PATCH lands, and the PATCHes run
        # concurrently, so a rename that wants that slug waits until after them
        # (see _apply_waiting): chains go in order, swaps through a temporary name.
        renamed = {a.slug for a in actions}
        taken = set(all_slugs or ()) | renamed
        new_slugs: dict[str, str] = {}
        deferred: list[NameAction] = []
        for action in actions:
            taken.discard(action.slug)
            if mealie_slug(action.new_name) in renamed - {action.slug}:
                deferred.append(action)
            else:
                new_slugs[action.slug] = _free_slug(action.new_name, taken)
            taken.add(action.slug)
        waiting = deferred
        actions = [a for a in actions if a.slug in new_slugs]

        def _patch(action: NameAction) -> tuple[NameAction, bool, str]:
            try:
                self.client.patch_recipe(action.slug, {
                    "name": action.new_name,
                    "slug": new_slugs[action.slug],
                })
                return action, True, ""
            except Exception as exc:
                return action, False, str(exc)

        total = len(actions)
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(_patch, a): a for a in actions}
            for idx, fut in enumerate(concurrent.futures.as_completed(futures), 1):
                action, ok, err = fut.result()
                if ok:
                    applied += 1
                    action_log.append({"status": "ok", "slug": action.slug, "old_name": action.old_name, "new_name": action.new_name})
                    print(f"[ok] {idx}/{total} {action.slug}: '{action.old_name}' -> '{action.new_name}'", flush=True)
                else:
                    failed += 1
                    action_log.append({"status": "error", "slug": action.slug, "old_name": action.old_name, "new_name": action.new_name, "error": err})
                    print(f"[error] {action.slug}: {err}", flush=True)

        if waiting:
            done = {entry["slug"]: new_slugs[entry["slug"]] for entry in action_log if entry["status"] == "ok"}
            failed_slugs = {entry["slug"] for entry in action_log if entry["status"] == "error"}
            taken = (set(all_slugs or ()) | renamed) - set(done) | set(done.values())
            log, ok_count, fail_count = self._apply_waiting(waiting, renamed, taken, failed_slugs)
            action_log.extend(log)
            applied += ok_count
            failed += fail_count

        return action_log, applied, failed

    def _rename(self, address: str, name: str, slug: str) -> str:
        """PATCH one recipe's name and slug; returns "" or the error."""
        try:
            self.client.patch_recipe(address, {"name": name, "slug": slug})
            return ""
        except Exception as exc:
            return str(exc)

    def _apply_waiting(
        self, waiting: list[NameAction], renamed: set[str], taken: set[str], failed_slugs: set[str]
    ) -> tuple[list[dict], int, int]:
        """Renames whose new slug another rename in this run still held.

        Run one at a time after the others: a chain (A wants B's name, B moves
        on) goes in order. What's left waits on each other in a cycle, like two
        recipes swapping names; Mealie won't let two recipes share a name even
        for a moment, so the first moves to a temporary name, the others take
        their freed names, then it takes its own. If any step fails, the cycle
        is put back the way it was.
        """
        log: list[dict] = []
        applied = failed = 0
        holder = {a.slug: a for a in waiting}
        pending = {a.slug: a for a in waiting}

        def entry(action: NameAction, status: str, error: str = "") -> dict:
            row = {"status": status, "slug": action.slug, "old_name": action.old_name, "new_name": action.new_name}
            if error:
                row["error"] = error
            return row

        def blocker(action: NameAction) -> str:
            return mealie_slug(action.new_name)

        def finish(action: NameAction, address: str) -> bool:
            nonlocal applied, failed
            slug = _free_slug(action.new_name, taken)
            error = self._rename(address, action.new_name, slug)
            if error:
                taken.discard(slug)
                failed += 1
                log.append(entry(action, "error", error))
                print(f"[error] {action.slug}: {error}", flush=True)
                return False
            taken.discard(action.slug)
            applied += 1
            log.append(entry(action, "ok"))
            print(f"[ok] {action.slug}: '{action.old_name}' -> '{action.new_name}'", flush=True)
            return True

        def run_chains() -> None:
            # Whatever no longer waits on a pending rename can go now.
            progress = True
            while pending and progress:
                progress = False
                for slug, action in list(pending.items()):
                    held_by = blocker(action)
                    if held_by in pending and held_by != slug:
                        continue
                    del pending[slug]
                    progress = True
                    if held_by in failed_slugs:
                        failed_slugs.add(slug)
                        log.append(entry(action, "skipped", "The recipe that has this name now couldn't be renamed, so it still has it."))
                        print(f"[skip] {slug}: the recipe holding '{action.new_name}' couldn't be renamed.", flush=True)
                        continue
                    if not finish(action, slug):
                        failed_slugs.add(slug)

        run_chains()
        # What's left waits in cycles, perhaps with chains hanging off them:
        # resolve one cycle, then let the chains that waited on it go, and repeat.
        while pending:
            path, slug = [], next(iter(pending))
            while slug in pending and slug not in path:
                path.append(slug)
                slug = blocker(pending[slug])
            cycle = path[path.index(slug):] if slug in path else path[-1:]
            for slug in cycle:
                del pending[slug]
            actions = [holder[s] for s in cycle]
            first, rest = actions[0], actions[1:]
            names = " and ".join(f"'{a.old_name}'" for a in actions)
            print(f"[start] {names} take each other's names; renaming through a temporary name", flush=True)

            temp_name = f"{first.old_name} (renaming)"
            temp_slug = _free_slug(temp_name, taken)
            error = self._rename(first.slug, temp_name, temp_slug)
            if error:
                taken.discard(temp_slug)
                for action in actions:
                    failed += 1
                    failed_slugs.add(action.slug)
                    log.append(entry(action, "error", f"Couldn't start the swap: {error}"))
                print(f"[error] {first.slug}: couldn't move to a temporary name: {error}", flush=True)
                run_chains()
                continue
            taken.discard(first.slug)

            done: list[tuple[NameAction, str]] = []  # (action, slug it moved to)
            problem = ""
            for action in reversed(rest):  # each one's target was freed by the one after it
                slug = _free_slug(action.new_name, taken)
                problem = self._rename(action.slug, action.new_name, slug)
                if problem:
                    taken.discard(slug)
                    break
                taken.discard(action.slug)
                done.append((action, slug))
            if not problem:
                slug = _free_slug(first.new_name, taken)
                problem = self._rename(temp_slug, first.new_name, slug)
                if not problem:
                    taken.discard(temp_slug)
                    for action in actions:
                        applied += 1
                        log.append(entry(action, "ok"))
                        print(f"[ok] {action.slug}: '{action.old_name}' -> '{action.new_name}'", flush=True)
                    run_chains()
                    continue
                taken.discard(slug)

            # Put the cycle back: undo the moves in reverse, then the first one.
            stuck = []
            for action, slug in reversed(done):
                if self._rename(slug, action.old_name, action.slug):
                    stuck.append(f"'{action.new_name}'")
                else:
                    taken.discard(slug)
                    taken.add(action.slug)
            if self._rename(temp_slug, first.old_name, first.slug):
                stuck.append(f"'{temp_name}'")
            else:
                taken.discard(temp_slug)
                taken.add(first.slug)
            note = (f" Couldn't put back {', '.join(stuck)}; rename it in Mealie." if stuck
                    else " Every recipe was put back the way it was.")
            for action in actions:
                failed += 1
                failed_slugs.add(action.slug)
                log.append(entry(action, "error", f"The swap failed: {problem}.{note}"))
            print(f"[error] swap of {names} failed: {problem}.{note}", flush=True)
            run_chains()

        return log, applied, failed

    def run(self) -> dict[str, Any]:
        executable = self.apply and not self.dry_run

        print("[start] Fetching all recipes from API ...", flush=True)
        recipes = self.client.get_recipes()
        total = len(recipes)

        actions: list[NameAction] = []
        kept = kept_recipes.load()
        left_as_is = 0
        slugs = {str(r.get("slug") or "") for r in recipes}
        for r in recipes:
            if kept_recipes.is_kept(r, kept):
                left_as_is += 1
                continue
            action = _analyze_recipe(r, force_all=self.force_all, taken_slugs=slugs)
            if action:
                action.updated_at = kept_recipes.stamp(r)
                actions.append(action)
        if left_as_is:
            print(f"[info] {left_as_is} recipe(s) you chose to leave as they are weren't checked.", flush=True)

        # With a reviewed plan, apply exactly the approved renames, using the
        # name the user approved (which they may have edited). A rename is
        # skipped if the recipe's name changed since the preview.
        plan = load_apply_plan("names")
        skipped: list[dict[str, Any]] = []
        if plan is not None:
            approved = plan.get("rename") or {}
            current = {str(r.get("slug") or ""): str(r.get("name") or "").strip() for r in recipes}
            by_slug = {str(r.get("slug") or ""): r for r in recipes}
            planned: list[NameAction] = []
            for slug, change in approved.items():
                if not isinstance(change, dict):
                    continue
                # Left as is since the preview: someone chose to keep this name.
                if slug in by_slug and kept_recipes.is_kept(by_slug[slug], kept):
                    continue
                old_name = str(change.get("from") or "").strip()
                new_name = str(change.get("to") or "").strip()
                if not new_name or new_name == old_name:
                    continue
                if slug not in current:
                    skipped.append({"status": "skipped", "slug": slug, "old_name": old_name,
                                    "new_name": new_name, "error": "Recipe was removed earlier in this run."})
                    continue
                if current[slug] != old_name:
                    skipped.append({"status": "skipped", "slug": slug, "old_name": current[slug],
                                    "new_name": new_name, "error": "Name changed since the preview."})
                    continue
                planned.append(NameAction(slug=slug, old_name=old_name, new_name=new_name))
            planned_slugs = {a.slug for a in planned}
            skipped.extend(
                {"status": "skipped", "slug": a.slug, "old_name": a.old_name, "new_name": a.new_name}
                for a in actions
                if a.slug not in planned_slugs and a.slug not in approved
            )
            actions = planned

        mode_label = "all recipes" if self.force_all else "lowercase names only"
        print(
            f"[start] {total} recipes scanned ({mode_label}) -> {len(actions)} names to normalize",
            flush=True,
        )

        action_log: list[dict] = []
        applied = 0
        failed = 0

        name_taken = 0
        if executable:
            # Mealie refuses a name another recipe already has ("Recipe already
            # exists"), whatever slug is sent, so those renames are skipped rather
            # than failing the run. Of renames in this batch that want the same
            # name, the first goes ahead.
            mark_conflicts(actions, recipes)
            claimed: set[str] = set()
            runnable: list[NameAction] = []
            for action in actions:
                key = _name_key(action.new_name)
                if action.conflict == "existing" or (action.conflict == "duplicate" and key in claimed):
                    reason = (
                        f"Another recipe is already called \"{action.conflict_with}\", and Mealie won't give "
                        "two recipes the same name. Rename or merge one of them first."
                    )
                    skipped.append({"status": "skipped", "slug": action.slug, "old_name": action.old_name,
                                    "new_name": action.new_name, "error": reason, "updated_at": action.updated_at})
                    print(f"[skip] {action.slug}: another recipe is already called '{action.conflict_with}'.", flush=True)
                    name_taken += 1
                    continue
                claimed.add(key)
                runnable.append(action)
            actions = runnable
            print(f"[start] Applying {len(actions)} name patches (workers={self.workers}) ...", flush=True)
            all_slugs = {str(r.get("slug") or "") for r in recipes}
            action_log, applied, failed = self._apply_concurrent(actions, all_slugs)
        else:
            flagged = mark_conflicts(actions, recipes)
            if flagged:
                print(
                    f"[warn] {flagged} new name(s) would repeat another recipe's name; the review leaves them unticked.",
                    flush=True,
                )
            for action in actions:
                entry = {
                    "status": "planned",
                    "slug": action.slug,
                    "old_name": action.old_name,
                    "new_name": action.new_name,
                    "updated_at": action.updated_at,
                }
                if action.conflict:
                    entry.update(conflict=action.conflict, conflict_with=action.conflict_with)
                action_log.append(entry)
                print(f"[plan] {action.slug}: '{action.old_name}' -> '{action.new_name}'", flush=True)

        action_log.extend(skipped)
        emit_items("recipe_rename", [
            {
                "slug": entry["slug"],
                "old_name": entry["old_name"],
                "new_name": entry["new_name"],
                "status": {"ok": "applied", "patched": "applied", "renamed": "applied"}.get(entry["status"], entry["status"]),
                **({"updated_at": entry["updated_at"]} if entry.get("updated_at") else {}),
                **({"error": entry["error"]} if entry.get("error") else {}),
                **({"conflict": entry["conflict"], "conflict_with": entry["conflict_with"]} if entry.get("conflict") else {}),
            }
            for entry in action_log
        ])

        report: dict[str, Any] = {
            "summary": {
                "total_recipes": total,
                "candidates": len(actions),
                "applied": applied,
                "failed": failed,
                "mode": "apply" if executable else "audit",
                "scope": "all" if self.force_all else "lowercase-only",
            },
            "actions": action_log,
        }

        self.report_file.parent.mkdir(parents=True, exist_ok=True)
        self.report_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        mode = "apply" if executable else "audit"
        scope = "all" if self.force_all else "lowercase-only"
        print(
            f"[done] {len(actions)} name(s) to normalize ({scope}) — "
            f"{applied} applied ({mode} mode)",
            flush=True,
        )
        emit_summary({
            "__title__": "Name Normalizer",
            "Total Recipes": total,
            "Candidates": len(actions),
            "Applied": applied,
            "Failed": failed,
            "Scope": scope,
            "Mode": mode,
            **({"Skipped (name taken)": name_taken} if name_taken else {}),
        })
        return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Normalize recipe names that appear unformatted (lowercase-only by default)."
    )
    parser.add_argument("--apply", action="store_true", help="Write name changes to Mealie.")
    parser.add_argument(
        "--all",
        dest="force_all",
        action="store_true",
        help="Normalize all recipes, not just lowercase/unformatted names.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help="Concurrent API workers when applying.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    dry_run = bool(env_or_config("DRY_RUN", "runtime.dry_run", False, to_bool))
    if dry_run:
        print("[start] runtime.dry_run=true (writes disabled; planning only).", flush=True)
    normalizer = RecipeNameNormalizer(
        MealieApiClient(
            base_url=resolve_mealie_url(),
            api_key=resolve_mealie_api_key(required=True),
            timeout_seconds=60,
            retries=3,
            backoff_seconds=0.4,
        ),
        dry_run=dry_run,
        apply=bool(args.apply),
        force_all=bool(args.force_all),
        report_file=resolve_repo_path(DEFAULT_REPORT),
        workers=args.workers,
    )
    report = normalizer.run()
    return 1 if report["summary"]["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
