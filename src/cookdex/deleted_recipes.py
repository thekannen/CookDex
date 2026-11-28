"""Copies of recipes CookDex deleted, so each one can be put back.

Mealie has no trash, so before the junk filter or the duplicate finder
deletes a recipe it saves a copy in CookDex's data directory, next to state.db::

    deleted-recipes/<id>/meta.json     name, reason, when, which run
    deleted-recipes/<id>/recipe.json   the recipe as Mealie returned it
    deleted-recipes/<id>/export.zip    Mealie's own zip export, when it has one
    deleted-recipes/<id>/image.webp    the image, when there's no zip to hold it
    deleted-recipes/<id>/assets/       the recipe's attached files (step images among them)

The copy is written and read back before the delete is sent; if that fails,
the recipe stays in Mealie.

Restoring prefers Mealie's zip import (``POST /recipes/create/zip``), which
keeps the recipe whole. When there's no zip, or Mealie won't take it, the
recipe is created again from the saved JSON: the fields are copied over, tags,
categories, tools, foods and units are linked again by name (and made again if
they're gone), and the image is uploaded. Either way the attached files are
uploaded again, and the recipe's web address (slug) and id can change. What
can't come back (comments, ratings, meal-plan links...) is listed in the
copy's ``not_restored``.

A restore that fails after Mealie made the recipe removes it again, and one
is refused while a recipe of the same name or web source was added to Mealie
since the deletion (an earlier restore that went through after all, say).

Copies are kept for ``DELETED_RECIPES_KEEP_DAYS`` days (30 by default); the
web UI's housekeeping removes older ones.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import requests

from .api_client import MealieApiClient, mealie_unreachable
from .config import state_db_path
from .mealie_placeholders import is_placeholder_ingredients, is_placeholder_steps

DIR_NAME = "deleted-recipes"
KEEP_DAYS_ENV = "DELETED_RECIPES_KEEP_DAYS"
DEFAULT_KEEP_DAYS = 30
MAX_KEEP_DAYS = 3650
# Set by the web UI's runner, so a copy says which run deleted it.
RUN_ID_ENV = "COOKDEX_RUN_ID"
TRIGGERED_BY_ENV = "COOKDEX_TRIGGERED_BY"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,159}$")
_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,199}$")
ASSETS_DIR = "assets"
MAX_ASSET_BYTES = 50 * 1024 * 1024

# What a restore never brings back, whichever way it goes.
NOT_RESTORED = [
    "When it was added, last made and last changed",
    "Comments",
    "Ratings and favourites",
    "Meal-plan entries and shopping-list items that used it",
    "Other recipes' links to it as an ingredient",
    "Share links",
]

# Fields Mealie sets itself; a recipe made again from a copy gets new ones.
_SERVER_FIELDS = {
    "id", "slug", "userId", "groupId", "householdId", "image", "dateAdded", "dateUpdated",
    "createdAt", "updatedAt", "update_at", "lastMade", "comments", "assets",
}


class CopyError(RuntimeError):
    """A copy couldn't be saved (so the recipe isn't deleted) or read back."""


def store_dir() -> Path:
    return state_db_path().parent / DIR_NAME


def keep_days(env: Mapping[str, str] | None = None) -> int:
    raw = str((os.environ if env is None else env).get(KEEP_DAYS_ENV, "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_KEEP_DAYS
    return min(max(value, 1), MAX_KEEP_DAYS)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _entry_dir(root: Path, entry_id: str) -> Path:
    if not _ID_RE.match(str(entry_id or "")):
        raise CopyError("That isn't a saved recipe.")
    # The pattern already rules out separators and dots; also check the resolved
    # path stays inside the copies folder, so a copy's folder can never point
    # anywhere else (a symlink, say).
    base = os.path.realpath(root)
    folder = os.path.realpath(os.path.join(base, entry_id))
    if not folder.startswith(base + os.sep):
        raise CopyError("That isn't a saved recipe.")
    return Path(folder)


def _write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _write_json(path: Path, value: Any) -> None:
    _write_bytes(path, json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8"))


def _dir_size(path: Path) -> int:
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                total += child.stat().st_size
        except OSError:
            continue
    return total


def _counts(recipe: dict[str, Any]) -> dict[str, int]:
    return {
        "ingredients": len(recipe.get("recipeIngredient") or []),
        "steps": len(recipe.get("recipeInstructions") or []),
    }


def _zip_recipe(archive: bytes) -> dict[str, Any] | None:
    """The recipe JSON inside a Mealie zip export, or None if it isn't one."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            if zf.testzip() is not None:
                return None
            names = [n for n in zf.namelist() if n.endswith(".json")]
            if not names:
                return None
            data = json.loads(zf.read(names[0]).decode("utf-8"))
    except (zipfile.BadZipFile, ValueError, OSError, KeyError):
        return None
    return data if isinstance(data, dict) else None


def _not_restored(recipe: dict[str, Any], *, assets_saved: bool) -> list[str]:
    out = list(NOT_RESTORED)
    if recipe.get("assets") and not assets_saved:
        out.append("Attached files and step images")
    if any(isinstance(i, dict) and i.get("referencedRecipe") for i in recipe.get("recipeIngredient") or []):
        out.append("Its own links to other recipes (they come back as text)")
    return out


def _slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _zip_image(archive: bytes) -> bytes | None:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            names = [n for n in zf.namelist() if not n.endswith(".json")]
            return zf.read(names[0]) if names else None
    except (zipfile.BadZipFile, OSError, KeyError):
        return None


class RecipeArchive:
    """Saves, lists, restores and expires copies of deleted recipes."""

    def __init__(self, root: Path | str | None = None, client: MealieApiClient | None = None) -> None:
        self.root = Path(root) if root else store_dir()
        self.client = client
        self._zip_export: bool | None = None

    # ── Saving ────────────────────────────────────────────────────────

    def _can_export_zip(self) -> bool:
        if self._zip_export is None:
            try:
                self._zip_export = "zip" in self.client.recipe_export_formats()
            except requests.HTTPError:
                self._zip_export = False
        return self._zip_export

    def save(
        self,
        slug: str,
        *,
        reason: str,
        reason_code: str,
        run_id: str | None = None,
        triggered_by: str | None = None,
    ) -> dict[str, Any]:
        """Save a copy of the recipe at *slug* and read it back.

        Returns the copy's details. Raises CopyError when the copy can't be
        made, in which case nothing is left behind and the recipe must not be
        deleted.
        """
        if self.client is None:
            raise CopyError("No Mealie connection to read the recipe from.")
        try:
            recipe = self.client.get_recipe(slug)
        except Exception as exc:  # noqa: BLE001 - any failure to read means no copy, so no delete
            raise CopyError(f"Couldn't read the recipe to keep a copy: {exc}") from exc
        archive: bytes | None = None
        if self._can_export_zip():
            try:
                archive = self.client.export_recipe_zip(slug)
            except requests.HTTPError as exc:
                if mealie_unreachable(exc):
                    raise CopyError(f"Mealie didn't answer while saving a copy: {exc}") from exc
                archive = None
            if archive is not None and _zip_recipe(archive) is None:
                archive = None
        image: bytes | None = None
        if archive is None and recipe.get("image") and recipe.get("id"):
            try:
                image = self.client.get_recipe_image(str(recipe["id"]))
            except requests.HTTPError as exc:
                raise CopyError(f"Couldn't read the recipe's image to keep a copy: {exc}") from exc
        assets = self._download_assets(recipe)

        moment = _now()
        entry_id = f"{moment.strftime('%Y%m%dT%H%M%SZ')}-{re.sub(r'[^a-z0-9-]+', '-', slug.lower())[:60].strip('-') or 'recipe'}-{uuid.uuid4().hex[:8]}"
        folder = self.root / entry_id
        meta = {
            "id": entry_id,
            "slug": slug,
            "name": str(recipe.get("name") or slug),
            "recipe_id": str(recipe.get("id") or ""),
            "reason": reason,
            "reason_code": reason_code,
            "deleted_at": _iso(moment),
            "run_id": run_id if run_id is not None else os.environ.get(RUN_ID_ENV, ""),
            "triggered_by": triggered_by if triggered_by is not None else os.environ.get(TRIGGERED_BY_ENV, ""),
            "has_export": archive is not None,
            "has_image": archive is not None and _zip_image(archive) is not None or image is not None,
            "assets": len(assets),
            "not_restored": _not_restored(recipe, assets_saved=True),
            **_counts(recipe),
        }
        try:
            folder.mkdir(parents=True, exist_ok=False)
            _write_json(folder / "recipe.json", recipe)
            if archive is not None:
                _write_bytes(folder / "export.zip", archive)
            if image is not None:
                _write_bytes(folder / "image.webp", image)
            if assets:
                (folder / ASSETS_DIR).mkdir()
                for file_name, data in assets.items():
                    _write_bytes(folder / ASSETS_DIR / file_name, data)
            meta["size_bytes"] = _dir_size(folder)
            _write_json(folder / "meta.json", meta)
            self._verify(folder, recipe, archive, image, assets)
        except (OSError, CopyError, ValueError) as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise CopyError(f"Couldn't save a copy in {self.root}: {exc}") from exc
        return meta

    def _download_assets(self, recipe: dict[str, Any]) -> dict[str, bytes]:
        """The recipe's attached files by file name. Any one that can't be read fails the copy."""
        out: dict[str, bytes] = {}
        for asset in recipe.get("assets") or []:
            file_name = str((asset or {}).get("fileName") or "") if isinstance(asset, dict) else ""
            if not _ASSET_NAME_RE.match(file_name) or ".." in file_name:
                raise CopyError(f"The recipe has an attached file CookDex can't save safely: {file_name!r}")
            try:
                response = self.client.request(
                    "GET", f"/media/recipes/{recipe.get('id')}/assets/{file_name}", timeout=120
                )
            except requests.HTTPError as exc:
                raise CopyError(f"Couldn't read the attached file {file_name} to keep a copy: {exc}") from exc
            if response.status_code != 200:
                raise CopyError(f"Couldn't read the attached file {file_name} to keep a copy ({response.status_code}).")
            if len(response.content) > MAX_ASSET_BYTES:
                raise CopyError(f"The attached file {file_name} is over {MAX_ASSET_BYTES // (1024 * 1024)} MB, too big to keep a copy of.")
            out[file_name] = response.content
        return out

    @staticmethod
    def _verify(
        folder: Path, recipe: dict[str, Any], archive: bytes | None, image: bytes | None, assets: dict[str, bytes]
    ) -> None:
        saved = json.loads((folder / "recipe.json").read_text(encoding="utf-8"))
        if saved.get("slug") != recipe.get("slug") or saved.get("id") != recipe.get("id"):
            raise CopyError("the saved recipe doesn't match what Mealie sent")
        if archive is not None and (folder / "export.zip").read_bytes() != archive:
            raise CopyError("the saved zip doesn't match what Mealie sent")
        if image is not None and (folder / "image.webp").read_bytes() != image:
            raise CopyError("the saved image doesn't match what Mealie sent")
        for file_name, data in assets.items():
            if (folder / ASSETS_DIR / file_name).read_bytes() != data:
                raise CopyError(f"the saved file {file_name} doesn't match what Mealie sent")
        json.loads((folder / "meta.json").read_text(encoding="utf-8"))

    def forget(self, entry_id: str) -> bool:
        """Remove a copy. Returns False when there was none."""
        folder = _entry_dir(self.root, entry_id)
        if not folder.is_dir():
            return False
        shutil.rmtree(folder)
        return True

    # ── Listing and expiry ───────────────────────────────────────────

    def get(self, entry_id: str) -> dict[str, Any] | None:
        folder = _entry_dir(self.root, entry_id)
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("id") != entry_id:
            return None
        if "not_restored" not in meta:  # saved before CookDex kept attached files
            try:
                recipe = json.loads((folder / "recipe.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                recipe = {}
            meta["not_restored"] = _not_restored(recipe if isinstance(recipe, dict) else {}, assets_saved=False)
        return meta

    def list(self) -> list[dict[str, Any]]:
        """Saved copies, newest first."""
        items: list[dict[str, Any]] = []
        if not self.root.is_dir():
            return items
        for folder in self.root.iterdir():
            if not folder.is_dir() or not _ID_RE.match(folder.name):
                continue
            meta = self.get(folder.name)
            if meta is not None:
                items.append(meta)
        items.sort(key=lambda m: str(m.get("deleted_at") or ""), reverse=True)
        return items

    def total_size(self) -> int:
        return _dir_size(self.root) if self.root.is_dir() else 0

    def prune(self, days: int, *, now: datetime | None = None) -> int:
        """Remove copies older than *days*, and leftovers of copies that never finished.

        Returns how many were removed.
        """
        now = now or _now()
        cutoff = now - timedelta(days=days)
        removed = 0
        if not self.root.is_dir():
            return removed
        for folder in self.root.iterdir():
            if not folder.is_dir() or not _ID_RE.match(folder.name):
                continue
            meta = self.get(folder.name)
            moment = _parse_iso(str((meta or {}).get("deleted_at") or ""))
            expired = moment is not None and moment < cutoff
            if meta is None:
                # No readable details: a save that stopped halfway. Leave it a
                # day in case one is being written right now.
                try:
                    expired = datetime.fromtimestamp(folder.stat().st_mtime, timezone.utc) < now - timedelta(days=1)
                except OSError:
                    continue
            if expired:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        return removed

    # ── Restoring ────────────────────────────────────────────────────

    def restore(self, entry_id: str) -> dict[str, Any]:
        """Put a saved recipe back in Mealie and remove the copy.

        Returns {"slug", "name", "method", "not_restored"} where method is
        "zip" or "rebuild". Raises CopyError with a plain reason when it
        can't; a recipe this restore made in Mealie is then removed again.
        """
        if self.client is None:
            raise CopyError("No Mealie connection to restore to.")
        meta = self.get(entry_id)
        if meta is None:
            raise CopyError("This copy is gone. It may have been restored or cleared already.")
        folder = _entry_dir(self.root, entry_id)
        try:
            recipe = json.loads((folder / "recipe.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CopyError(f"The saved copy can't be read: {exc}") from exc
        archive_path = folder / "export.zip"
        archive = archive_path.read_bytes() if archive_path.is_file() else None

        self._check_not_in_mealie(recipe, str(meta.get("deleted_at") or ""))

        slug = ""
        method = ""
        if archive is not None:
            try:
                slug = self.client.import_recipe_zip(archive)
                method = "zip"
            except requests.HTTPError as exc:
                if mealie_unreachable(exc):
                    raise CopyError(
                        f"Mealie didn't answer: {exc}. It may have taken the recipe anyway; "
                        "trying again checks for that first."
                    ) from exc
                print(f"[info] Mealie didn't take the zip ({exc}); making the recipe again from the saved copy.", flush=True)
        try:
            if not slug:
                image_path = folder / "image.webp"
                image = image_path.read_bytes() if image_path.is_file() else (_zip_image(archive) if archive else None)
                # Everything the recipe links to is found or made first, so a
                # failure there leaves no half-made recipe behind.
                payload = self._rebuild_payload(recipe)
                name = str(recipe.get("name") or recipe.get("slug") or "Restored recipe")
                slug = self.client.create_recipe(name)
                method = "rebuild"
                slug = self._fill(slug, payload, image)
            self._restore_assets(slug, recipe, folder / ASSETS_DIR)
            restored = self._clear_placeholders(slug, recipe)
            missing = [
                what for what, key in (("ingredients", "recipeIngredient"), ("steps", "recipeInstructions"))
                if len(recipe.get(key) or []) and not len(restored.get(key) or [])
            ]
            if missing:
                raise CopyError(f"Mealie took the recipe back without its {' and '.join(missing)}.")
        except (requests.HTTPError, CopyError) as exc:
            reason = str(exc) if isinstance(exc, CopyError) else f"Mealie didn't accept the recipe: {exc}"
            raise CopyError(f"{reason} {self._take_back(slug)}The copy was kept so you can try again.") from exc
        self.forget(entry_id)
        return {
            "slug": slug,
            "name": str(restored.get("name") or meta.get("name") or slug),
            "method": method,
            "not_restored": list(meta.get("not_restored") or []),
        }

    def _take_back(self, slug: str) -> str:
        """Remove a recipe a failed restore made; say what happened."""
        if not slug:
            return ""
        try:
            self.client.delete_recipe(slug)
        except Exception as exc:  # noqa: BLE001 - reported to the user, the restore has already failed
            return f"CookDex couldn't remove what it made at {slug} ({exc}); delete it in Mealie before trying again. "
        return "What Mealie had made was removed again. "

    def _clear_placeholders(self, slug: str, recipe: dict[str, Any]) -> dict[str, Any]:
        """Mealie gives a new recipe a "1 Cup Flour" ingredient and a first step
        when it has none; take those off again when the saved recipe had none."""
        restored = self.client.get_recipe(slug)
        extra = {
            key: [] for key, placeholder in (("recipeIngredient", is_placeholder_ingredients),
                                             ("recipeInstructions", is_placeholder_steps))
            if not (recipe.get(key) or []) and placeholder(restored.get(key))
        }
        if not extra:
            return restored
        try:
            self.client.patch_recipe(slug, extra)
        except requests.HTTPError as exc:
            print(f"[warn] {slug} came back with Mealie's placeholder {', '.join(extra)}: {exc}", flush=True)
            return restored
        return self.client.get_recipe(slug)

    def _check_not_in_mealie(self, recipe: dict[str, Any], deleted_at: str) -> None:
        slug = str(recipe.get("slug") or "")
        if slug:
            try:
                current = self.client.get_recipe(slug)
            except requests.HTTPError as exc:
                if mealie_unreachable(exc):
                    raise CopyError(f"Mealie didn't answer: {exc}") from exc
                current = {}  # not there: good
            if recipe.get("id") and current.get("id") == recipe.get("id"):
                raise CopyError(f"This recipe is still in Mealie at {slug}, so there's nothing to restore.")
        since = _parse_iso(deleted_at)
        if since is None:
            return
        name = str(recipe.get("name") or "").strip()
        source = str(recipe.get("orgURL") or "").strip()
        for found in self._recipes_like(name, source):
            added = _parse_iso(str(found.get("createdAt") or found.get("dateAdded") or ""))
            same = (name and str(found.get("name") or "").strip().lower() == name.lower()) or (
                source and str(found.get("orgURL") or "").strip() == source
            )
            if same and added is not None and added >= since:
                raise CopyError(
                    f"A recipe like this one was added to Mealie at {found.get('slug')} after it was deleted, "
                    "perhaps by an earlier restore. Check it, and delete it in Mealie if it's a leftover, "
                    "before restoring this copy."
                )

    def _recipes_like(self, name: str, source: str) -> list[dict[str, Any]]:
        """Recipes Mealie finds by this name or web source (a search, not the whole list)."""
        searches = []
        if name:
            searches.append({"search": name})
        if source:
            searches.append({"queryFilter": f'orgURL = "{source}"'})
        out: list[dict[str, Any]] = []
        for params in searches:
            try:
                data = self.client.request_json("GET", "/recipes", params={**params, "perPage": 100}, timeout=60)
            except requests.HTTPError as exc:
                if mealie_unreachable(exc):
                    raise CopyError(f"Mealie didn't answer: {exc}") from exc
                continue  # an older Mealie without that filter
            items = data.get("items") if isinstance(data, dict) else None
            out.extend(i for i in items or [] if isinstance(i, dict))
        return out

    def _rebuild_payload(self, recipe: dict[str, Any]) -> dict[str, Any]:
        """The saved recipe as a PATCH, linked to tags, foods and units in Mealie now."""
        payload = {key: value for key, value in recipe.items() if key not in _SERVER_FIELDS}
        payload["tags"] = self._relink("tags", recipe.get("tags"))
        payload["recipeCategory"] = self._relink("categories", recipe.get("recipeCategory"))
        payload["tools"] = self._relink("tools", recipe.get("tools"))
        payload["recipeIngredient"] = self._relink_ingredients(recipe.get("recipeIngredient") or [])
        return payload

    def _fill(self, slug: str, payload: dict[str, Any], image: bytes | None) -> str:
        """Fill a just-made recipe from the saved copy; returns where it ended up."""
        # A PATCH that renames can move the slug; read where it ended up.
        slug = str(self.client.patch_recipe(slug, payload).get("slug") or slug)
        slug = str(self.client.get_recipe(slug).get("slug") or slug)
        if image:
            self.client.upload_recipe_image(slug, image, "webp")
        return slug

    def _restore_assets(self, slug: str, recipe: dict[str, Any], folder: Path) -> None:
        """Upload the saved attached files and point step images at the new recipe."""
        saved = [a for a in recipe.get("assets") or [] if isinstance(a, dict) and (folder / str(a.get("fileName") or "")).is_file()]
        if not saved:
            return
        current = self.client.get_recipe(slug)
        if current.get("assets"):
            # A zip import can bring back the list without the files; start clean.
            self.client.patch_recipe(slug, {"assets": []})
        renames = {}
        old_id, new_id = str(recipe.get("id") or ""), str(current.get("id") or "")
        if old_id and new_id and old_id != new_id:
            renames[old_id] = new_id
        for asset in saved:
            file_name = str(asset["fileName"])
            stem, _, extension = file_name.rpartition(".")
            response = self.client._request_raw(
                "POST", f"/recipes/{slug}/assets",
                files={"file": (file_name, (folder / file_name).read_bytes())},
                data={"name": str(asset.get("name") or stem or file_name), "icon": str(asset.get("icon") or ""),
                      "extension": extension},
                timeout=120,
            )
            try:
                new_name = str((response.json() or {}).get("fileName") or file_name)
            except ValueError:
                new_name = file_name
            if new_name != file_name:
                renames[file_name] = new_name
        steps = current.get("recipeInstructions") or []
        changed = []
        for step in steps:
            if isinstance(step, dict) and isinstance(step.get("text"), str):
                text = step["text"]
                for old, new in renames.items():
                    text = text.replace(old, new)
                step = {**step, "text": text}
            changed.append(step)
        if changed != steps:
            self.client.patch_recipe(slug, {"recipeInstructions": changed})

    def _existing(self, kind: str) -> dict[str, dict[str, Any]]:
        cache = getattr(self, "_names", None)
        if cache is None:
            cache = self._names = {}
        if kind not in cache:
            if kind == "foods":
                items = self.client.list_foods()
            elif kind == "units":
                items = self.client.list_units()
            elif kind == "tools":
                items = self.client.list_tools()
            else:
                items = self.client.get_organizer_items(kind)
            known: dict[str, dict[str, Any]] = {}
            for item in items:
                self._remember(known, item)
            cache[kind] = known
        return cache[kind]

    @staticmethod
    def _remember(known: dict[str, dict[str, Any]], item: dict[str, Any]) -> None:
        if item.get("name"):
            known.setdefault(str(item["name"]).strip().lower(), item)
        if item.get("slug"):
            known.setdefault(f"slug:{item['slug']}", item)

    def _by_name(self, kind: str, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            return None
        name = str(item["name"]).strip()
        known = self._existing(kind)
        # Mealie won't make a second tag with the same slug, so one spelled
        # differently ("Week-night" for "Weeknight") is the same tag.
        found = known.get(name.lower()) or known.get(f"slug:{item.get('slug')}") or known.get(f"slug:{_slugify(name)}")
        if found is None:
            if kind == "foods":
                found = self.client.create_food(name)
            elif kind == "units":
                found = self.client.create_unit(name, str(item.get("abbreviation") or ""))
            elif kind == "tools":
                found = self.client.create_tool(name)
            else:
                found = self.client.create_organizer_item(kind, {"name": name})
            if found:
                self._remember(known, {"name": name, **found})
        return found or None

    def _relink(self, kind: str, items: Any) -> list[dict[str, Any]]:
        out = []
        for item in items or []:
            found = self._by_name(kind, item)
            if found:
                out.append({k: found.get(k) for k in ("id", "name", "slug") if found.get(k) is not None})
        return out

    def _relink_ingredients(self, ingredients: list[Any]) -> list[Any]:
        out = []
        for ingredient in ingredients:
            if not isinstance(ingredient, dict):
                out.append(ingredient)
                continue
            line = dict(ingredient)
            for key, kind in (("food", "foods"), ("unit", "units")):
                if line.get(key):
                    line[key] = self._by_name(kind, line[key])
            # A recipe linked as an ingredient may be gone; keep its name as text.
            linked = line.pop("referencedRecipe", None)
            if isinstance(linked, dict) and linked.get("name") and not line.get("note"):
                line["note"] = str(linked["name"])
            out.append(line)
        return out

