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
from contextlib import suppress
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
# Kept recipes whose save got no answer and hadn't reached Mealie yet (see own_edit_applied).
_unconfirmed: set[str] = set()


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


def load_and_tidy(client: Any, recipes: list[dict[str, Any]]) -> dict[str, str]:
    """The kept list, after comparing it with *recipes*, everything *client*'s Mealie lists.

    Reports kept recipes that are gone, and when a recipe kept without a stamp
    last changed; without one it would stay kept through every later edit.
    A list can come back short, so Mealie is asked about each missing recipe,
    and the report names that Mealie: the web UI only drops choices made on it.
    """
    global _live
    kept = load()
    found = {slug: recipe for recipe in recipes if (slug := str(recipe.get("slug") or "")) in kept}
    filled = {slug: stamp(recipe) for slug, recipe in found.items() if not kept[slug] and stamp(recipe)}
    items: list[dict[str, Any]] = [{"slug": slug, "updated_at": at} for slug, at in filled.items()]
    if found:  # none of them there looks like another Mealie, so it isn't asked about each
        for slug in sorted(kept.keys() - found.keys()):
            exists = client.recipe_exists(slug)
            if exists is None:  # Mealie isn't answering; the next run asks again
                break
            if not exists:
                items.append({"slug": slug, "gone": True, "mealie": client.base_url})
                del kept[slug]  # so the run's later stages don't ask again
    if items:
        emit_items(TIDY_KIND, items)
        kept.update(filled)
        with _LIVE_LOCK:
            _write(kept)
            _live = None
    return kept


def unchanged_since(marked: str, seen: str) -> bool:
    """Whether a recipe stamped *seen* is as it was when it was kept (*marked*).

    An older stamp isn't an edit: it's from a scan made before CookDex's own
    save, or from a Mealie backup restored since. An unknown one doesn't tell.
    """
    return not marked or not seen or seen <= marked


def is_kept(recipe: Mapping[str, Any], kept: Mapping[str, str]) -> bool:
    """Whether a recipe was left as is and hasn't changed since."""
    slug = str(recipe.get("slug") or "")
    if slug not in kept:
        return False
    return unchanged_since(kept[slug], stamp(recipe))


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
    *reply* gets Mealie's recipe out of the result; without one, the recipe is
    read again. Recipes that aren't kept cost nothing extra.
    """
    kept = _live_list()
    if slug not in kept:
        return save()
    try:
        before = client.get_recipe(slug) if read is None else read
    except requests.RequestException:
        return save()
    if not is_kept(before, kept):
        return save()
    moved_to = ""
    with _LIVE_LOCK:  # said first: if the run is stopped during the save, Mealie may still have it
        emit_items(TIDY_KIND, [{"slug": slug, "was": kept[slug], "saving": True}])
    try:
        result = save()
        with suppress(ValueError):  # saved, but the answer wasn't JSON
            updated = reply(result)
            moved_to = stamp(updated) if isinstance(updated, dict) else ""
        return result
    finally:
        # Without a usable answer (a timeout, say), Mealie may have saved it all the same.
        if not moved_to:
            with suppress(requests.RequestException):
                moved_to = stamp(client.get_recipe(slug))
        if moved_to and moved_to != stamp(before):
            _follow(kept, slug, moved_to)
        else:
            _unconfirmed.add(slug)
            _follow(kept, slug, kept[slug])  # not moved


def own_edit_applied(recipe: Mapping[str, Any]) -> None:
    """*recipe*, just read, shows that an :func:`own_edit` that got no answer did reach Mealie, later on."""
    slug = str(recipe.get("slug") or "")
    if slug in _unconfirmed and stamp(recipe):
        _unconfirmed.discard(slug)
        _follow(_live_list(), slug, stamp(recipe))


def _follow(kept: dict[str, str], slug: str, moved_to: str) -> None:
    """Record a kept recipe's new stamp for the web UI, and for this run's later stages."""
    with _LIVE_LOCK:
        emit_items(TIDY_KIND, [{"slug": slug, "was": kept[slug], "updated_at": moved_to}])
        kept[slug] = moved_to
        _write(kept)


def _write(kept: dict[str, str]) -> None:
    """Save the run's list, for its later stages."""
    path = os.environ.get(PATH_ENV_KEY, "").strip()
    if path:
        try:
            atomic_write_text(Path(path), json.dumps(kept), durable=False)
        except OSError as exc:
            print(f"[warn] Couldn't update this run's \"Leave as is\" list: {exc}", flush=True)


def patch_recipe(client: Any, slug: str, payload: dict[str, Any], *, read: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``client.patch_recipe`` for a job's own additions (see :func:`own_edit`)."""
    return own_edit(client, slug, lambda: client.patch_recipe(slug, payload), read=read)
