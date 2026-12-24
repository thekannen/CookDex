"""Recipes someone chose to leave as they are.

The Library's "Leave as is" remembers a recipe that a cleanup flagged but that
should stay: a page Mealie won't delete, or a name that can't be cleaned up
without clashing with another recipe. The web UI writes the list to a file,
``{slug: updatedAt}`` as JSON, and passes its path in
``COOKDEX_KEPT_RECIPES_PATH`` (an environment variable would overflow on a
long list). ``COOKDEX_KEPT_RECIPES`` holding the JSON itself also works, for
running a job by hand. A job leaves those recipes
alone until they change in Mealie: an edit may have fixed the problem, or made
a new one, so a changed recipe is checked again.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from .recipe_text_cache import normalize_stamp, stamp
from .reporting import emit_items

ENV_KEY = "COOKDEX_KEPT_RECIPES"
PATH_ENV_KEY = "COOKDEX_KEPT_RECIPES_PATH"
# The result entry that tells the web UI how to tidy its list (webui_server.kept.tidy).
TIDY_KIND = "kept_tidy"


def load(env: Mapping[str, str] | None = None) -> dict[str, str]:
    env = env if env is not None else os.environ
    raw = env.get(ENV_KEY, "")
    path = env.get(PATH_ENV_KEY, "").strip()
    if path:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except OSError:
            return {}
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return {str(slug): normalize_stamp(value) for slug, value in data.items()} if isinstance(data, dict) else {}


def load_and_tidy(recipes: list[dict[str, Any]]) -> dict[str, str]:
    """The kept list, after comparing it with *recipes*, everything Mealie has.

    Reports kept recipes that are gone, and when a recipe kept without a stamp
    last changed; without one it would stay kept through every later edit.
    When none of the kept recipes are there, nothing is reported as gone: that
    looks like another Mealie, and the choices would be lost.
    """
    kept = load()
    found = {slug: recipe for recipe in recipes if (slug := str(recipe.get("slug") or "")) in kept}
    items: list[dict[str, Any]] = [
        {"slug": slug, "updated_at": stamp(recipe)} for slug, recipe in found.items() if not kept[slug] and stamp(recipe)
    ]
    if found:
        items += [{"slug": slug, "gone": True} for slug in kept if slug not in found]
    if items:
        emit_items(TIDY_KIND, items)
    return kept


def is_kept(recipe: Mapping[str, Any], kept: Mapping[str, str]) -> bool:
    """Whether a recipe was left as is and hasn't changed since."""
    slug = str(recipe.get("slug") or "")
    if slug not in kept:
        return False
    marked = kept[slug]
    updated = stamp(recipe)
    return not marked or not updated or marked == updated
