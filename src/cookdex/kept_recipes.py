"""Recipes someone chose to leave as they are.

The Library's "Leave as is" remembers a recipe that a cleanup flagged but that
should stay: a page Mealie won't delete, or a name that can't be cleaned up
without clashing with another recipe. The web UI writes the list to a file,
``{slug: updatedAt}`` as JSON, and passes its path in
``COOKDEX_KEPT_RECIPES_PATH`` (an environment variable would overflow on a
long list). ``COOKDEX_KEPT_RECIPES`` holding the JSON itself also works, for
running a job by hand. A job leaves those recipes
alone until they change in Mealie: an edit may have fixed the problem, or made
a new one, so a changed recipe is checked again. Tags, yields and the like that
CookDex saves itself don't count as a change (see :func:`patch_recipe`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Mapping

import requests

from .atomic_write import atomic_write_text
from .recipe_text_cache import normalize_stamp, stamp
from .reporting import emit_items

ENV_KEY = "COOKDEX_KEPT_RECIPES"
PATH_ENV_KEY = "COOKDEX_KEPT_RECIPES_PATH"
# The result entry that tells the web UI how to tidy its list (webui_server.kept.tidy).
TIDY_KIND = "kept_tidy"
# This run's view of the list, moved along by its own saves: (what it was read from, the list).
_live: tuple[tuple[str, str], dict[str, str]] | None = None
_LIVE_LOCK = Lock()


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


def _live_list() -> dict[str, str]:
    global _live
    source = (os.environ.get(ENV_KEY, ""), os.environ.get(PATH_ENV_KEY, ""))
    with _LIVE_LOCK:
        if _live is None or _live[0] != source:
            _live = (source, load())
        return _live[1]


def own_edit(
    client: Any,
    slug: str,
    save: Callable[[], Any],
    reply: Callable[[Any], Any] = lambda result: result,
    *,
    read: Mapping[str, Any] | None = None,
) -> Any:
    """Run *save*, which changes *slug* without touching what it was kept for, and return its result.

    Saving moves the recipe's updatedAt, which would put a kept recipe back up
    for review. When it hadn't changed since it was kept, the list is told its
    new stamp. The stamp is read just before the save, so someone else's edit
    still counts; pass *read* when the caller has only just read the recipe.
    *reply* gets Mealie's recipe out of the result. Recipes that aren't kept
    cost nothing extra.
    """
    kept = _live_list()
    if slug not in kept:
        return save()
    try:
        still_kept = is_kept(client.get_recipe(slug) if read is None else read, kept)
    except requests.RequestException:
        still_kept = False
    result = save()
    if still_kept:
        try:
            updated = reply(result)
        except ValueError:  # saved, but the answer wasn't JSON
            updated = None
        if isinstance(updated, dict) and stamp(updated):
            _follow(kept, slug, stamp(updated))
    return result


def _follow(kept: dict[str, str], slug: str, moved_to: str) -> None:
    """Record a kept recipe's new stamp for the web UI, and for this run's later stages."""
    with _LIVE_LOCK:
        emit_items(TIDY_KIND, [{"slug": slug, "was": kept[slug], "updated_at": moved_to}])
        kept[slug] = moved_to
        path = os.environ.get(PATH_ENV_KEY, "").strip()
        if path:
            try:
                atomic_write_text(Path(path), json.dumps(kept), durable=False)
            except OSError as exc:
                print(f"[warn] Couldn't update this run's \"Leave as is\" list: {exc}", flush=True)


def patch_recipe(client: Any, slug: str, payload: dict[str, Any], *, read: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``client.patch_recipe`` for a job's own additions (see :func:`own_edit`)."""
    return own_edit(client, slug, lambda: client.patch_recipe(slug, payload), read=read)
