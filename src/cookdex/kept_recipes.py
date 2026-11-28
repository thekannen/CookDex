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

ENV_KEY = "COOKDEX_KEPT_RECIPES"
PATH_ENV_KEY = "COOKDEX_KEPT_RECIPES_PATH"


def stamp(recipe: Mapping[str, Any]) -> str:
    """When Mealie last changed a recipe, as it reports it."""
    return str(recipe.get("updatedAt") or recipe.get("dateUpdated") or "")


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
    return {str(slug): str(value or "") for slug, value in data.items()} if isinstance(data, dict) else {}


def is_kept(recipe: Mapping[str, Any], kept: Mapping[str, str]) -> bool:
    """Whether a recipe was left as is and hasn't changed since."""
    slug = str(recipe.get("slug") or "")
    if slug not in kept:
        return False
    marked = kept[slug]
    return not marked or not stamp(recipe) or marked == stamp(recipe)
