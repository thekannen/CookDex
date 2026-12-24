"""Recipes the Library was told to leave as they are.

Stored in state.db as one document, ``{slug: {...}}``. Each run gets the list
as a file named in ``COOKDEX_KEPT_RECIPES_PATH`` (see cookdex.kept_recipes),
and leaves those recipes alone until they change in Mealie.
"""
from __future__ import annotations

from threading import Lock
from typing import Any, Iterable

from ..config import normalize_mealie_url
from ..kept_recipes import unchanged_since
from ..recipe_text_cache import normalize_stamp
from .state import StateStore, utc_now_iso

_DOC_KEY = "library_kept"
KINDS = {"junk", "review", "rename", "name_clash"}
# Held while the list is read, changed and written, so two clicks at once both count.
_LOCK = Lock()


def all_kept(state: StateStore) -> dict[str, dict[str, Any]]:
    data = state.get_document(_DOC_KEY)
    if not isinstance(data, dict):
        return {}
    # Older versions stored updated_at as Mealie wrote it.
    return {str(k): {**v, "updated_at": normalize_stamp(v.get("updated_at"))} for k, v in data.items() if isinstance(v, dict)}


def keep(state: StateStore, items: Iterable[dict[str, Any]], username: str, mealie_url: str = "") -> int:
    entries: dict[str, dict[str, Any]] = {}
    added = 0
    for item in items:
        slug = str(item.get("slug") or "").strip()
        if not slug:
            continue
        entries[slug] = {
            "name": str(item.get("name") or slug),
            "kind": str(item.get("kind") or "") if item.get("kind") in KINDS else "",
            "updated_at": normalize_stamp(item.get("updated_at")),
            "at": utc_now_iso(),
            "by": username,
            "mealie": normalize_mealie_url(mealie_url),
        }
        added += 1
    with _LOCK:
        state.set_document(_DOC_KEY, {**all_kept(state), **entries})
    return added


def forget(state: StateStore, slugs: Iterable[str]) -> int:
    with _LOCK:
        kept = all_kept(state)
        removed = sum(1 for slug in set(slugs) if kept.pop(str(slug), None) is not None)
        state.set_document(_DOC_KEY, kept)
    return removed


def tidy(state: StateStore, items: Iterable[dict[str, Any]]) -> None:
    """Apply what a job found (see cookdex.kept_recipes): drop recipes that are
    gone, fill in missing stamps, and follow the job's own edits. A stamp
    changed since the run started (``was`` differs) is left alone, and so is a
    choice made on another Mealie than the one the recipe is gone from.

    A save the run was stopped in the middle of may have moved the recipe's
    time or not, so its stamp is cleared: it stays kept, and the next cleanup
    fills in the time it finds."""
    saving: dict[str, str] = {}
    with _LOCK:
        kept = all_kept(state)
        for item in items:
            slug = str(item.get("slug") or "")
            if item.get("gone"):
                # Choices saved by 2026.12.5 and earlier don't say which Mealie; they stay.
                mealie = normalize_mealie_url(item.get("mealie"))
                if mealie and slug in kept and kept[slug].get("mealie") == mealie:
                    del kept[slug]
            elif item.get("saving"):
                saving[slug] = str(item.get("was") or "")
                continue
            elif slug in kept and kept[slug]["updated_at"] == str(item.get("was") or ""):
                kept[slug]["updated_at"] = normalize_stamp(item.get("updated_at"))
            saving.pop(slug, None)
        for slug, was in saving.items():
            if slug in kept and kept[slug]["updated_at"] == was:
                kept[slug]["updated_at"] = ""
        state.set_document(_DOC_KEY, kept)


def job_env(state: StateStore) -> dict[str, str]:
    """What a job needs: each kept slug and when the recipe last changed."""
    return {slug: str(entry.get("updated_at") or "") for slug, entry in all_kept(state).items()}


def covers(item: dict[str, Any], kept: dict[str, dict[str, Any]]) -> bool:
    """Whether a flagged item is one that was left as is and hasn't changed since."""
    entry = kept.get(str(item.get("slug") or ""))
    if entry is None:
        return False
    return unchanged_since(str(entry.get("updated_at") or ""), str(item.get("updated_at") or ""))
