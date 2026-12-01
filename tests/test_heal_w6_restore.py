"""Restore leaves no half-made recipe and can't duplicate; copies keep attached files."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from cookdex import deleted_recipes
from cookdex.deleted_recipes import CopyError, RecipeArchive
from cookdex.recipe_junk_filter import RecipeJunkFilter
from tests.test_deleted_recipes import FakeMealie, _chili, _http_error, _junk_mealie

PHOTO = b"\x89PNG step photo"
MANUAL = b"%PDF-1.4 manual"


def _timeout() -> requests.HTTPError:
    error = requests.HTTPError("POST failed: read timed out")
    error.__cause__ = requests.exceptions.ReadTimeout("read timed out")
    return error


def _saved(mealie: FakeMealie, tmp_path, slug: str = "chili") -> tuple[RecipeArchive, dict]:
    archive = RecipeArchive(tmp_path / "copies", mealie)
    meta = archive.save(slug, reason="r", reason_code="c")
    mealie.delete_recipe(slug)
    return archive, meta


# ── D8: a failed restore leaves no stub, a retried one can't duplicate ──


def test_a_rebuild_that_fails_after_create_removes_the_stub(tmp_path):
    mealie = FakeMealie(zip_import=False)
    _chili(mealie)
    archive, meta = _saved(mealie, tmp_path)
    mealie.patch_recipe = lambda slug, payload: (_ for _ in ()).throw(_http_error(422))
    with pytest.raises(CopyError, match="removed again.*copy was kept"):
        archive.restore(meta["id"])
    assert mealie.recipes == {}
    assert archive.get(meta["id"]) is not None
    # And again: still nothing left behind.
    with pytest.raises(CopyError):
        archive.restore(meta["id"])
    assert mealie.recipes == {}


def test_links_are_made_before_the_recipe(tmp_path):
    mealie = FakeMealie(zip_export=False)
    _chili(mealie)
    archive, meta = _saved(mealie, tmp_path)
    mealie.organizers["tags"] = []
    mealie.create_organizer_item = lambda endpoint, payload: (_ for _ in ()).throw(_http_error(400))
    with pytest.raises(CopyError):
        archive.restore(meta["id"])
    assert "create" not in mealie.calls and mealie.recipes == {}


def test_a_tag_spelled_differently_is_linked_by_slug(tmp_path):
    mealie = FakeMealie(zip_export=False)
    _chili(mealie)
    archive, meta = _saved(mealie, tmp_path)
    # Renamed in Mealie meanwhile; Mealie refuses a second tag with the same slug.
    mealie.organizers["tags"] = [{"id": "t-1", "name": "Week-night", "slug": "weeknight"}]
    mealie.create_organizer_item = lambda endpoint, payload: (_ for _ in ()).throw(_http_error(400))
    result = archive.restore(meta["id"])
    assert mealie.recipes[result["slug"]]["tags"] == [{"id": "t-1", "name": "Week-night", "slug": "weeknight"}]


def test_a_zip_import_that_timed_out_is_not_restored_twice(tmp_path):
    mealie = FakeMealie()
    _chili(mealie)
    archive, meta = _saved(mealie, tmp_path)
    real_import = mealie.import_recipe_zip

    def slow(archive_bytes):
        slug = real_import(archive_bytes)  # Mealie made it (with a new id), but answered too late
        mealie.recipes[slug]["id"] = mealie._id()
        raise _timeout()

    mealie.import_recipe_zip = slow
    with pytest.raises(CopyError, match="didn't answer"):
        archive.restore(meta["id"])
    mealie.import_recipe_zip = real_import
    with pytest.raises(CopyError, match="added to Mealie at chili after it was deleted"):
        archive.restore(meta["id"])
    assert list(mealie.recipes) == ["chili"]
    assert archive.get(meta["id"]) is not None


def test_a_recipe_from_the_same_source_added_since_blocks_the_restore(tmp_path):
    mealie = FakeMealie()
    mealie.add({"slug": "chili", "name": "Chili", "orgURL": "https://example.com/chili",
                "recipeIngredient": [{"note": "beans"}], "recipeInstructions": [{"text": "Simmer."}]})
    archive, meta = _saved(mealie, tmp_path)
    mealie.add({"slug": "best-chili", "name": "Best Chili Ever", "orgURL": "https://example.com/chili",
                "createdAt": datetime.now(timezone.utc).isoformat()})
    with pytest.raises(CopyError, match="best-chili"):
        archive.restore(meta["id"])


def test_a_same_named_recipe_older_than_the_deletion_does_not_block(tmp_path):
    mealie = FakeMealie()
    keeper_added = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    mealie.add({"slug": "chili", "name": "Chili", "createdAt": keeper_added,
                "recipeIngredient": [{"note": "beans"}], "recipeInstructions": [{"text": "Simmer."}]})
    mealie.add({"slug": "chili-1", "name": "Chili", "createdAt": keeper_added,
                "recipeIngredient": [{"note": "beans"}], "recipeInstructions": [{"text": "Simmer."}]})
    archive, meta = _saved(mealie, tmp_path, "chili-1")  # the duplicate finder kept "chili"
    assert archive.restore(meta["id"])["slug"] == "chili-1"


# ── D9: attached files and step images ──


def _with_assets(mealie: FakeMealie, **kwargs) -> dict:
    recipe = _chili(mealie, **kwargs)
    step = f"Simmer. ![photo](/api/media/recipes/{recipe['id']}/assets/step-photo.png)"
    recipe["recipeInstructions"] = [{"text": step}, {"text": "Serve."}]
    recipe["assets"] = [{"name": "step photo", "icon": "mdi-file-image", "fileName": "step-photo.png"},
                        {"name": "manual", "icon": "mdi-file", "fileName": "manual.pdf"}]
    mealie.assets[(recipe["id"], "step-photo.png")] = PHOTO
    mealie.assets[(recipe["id"], "manual.pdf")] = MANUAL
    return recipe


def test_save_keeps_attached_files(tmp_path):
    mealie = FakeMealie()
    _with_assets(mealie)
    meta = RecipeArchive(tmp_path, mealie).save("chili", reason="r", reason_code="c")
    folder = tmp_path / meta["id"]
    assert (folder / "assets" / "step-photo.png").read_bytes() == PHOTO
    assert (folder / "assets" / "manual.pdf").read_bytes() == MANUAL
    assert meta["assets"] == 2
    assert "Attached files and step images" not in meta["not_restored"]
    assert "Comments" in meta["not_restored"]


@pytest.mark.parametrize("zip_import", [True, False])
def test_restore_puts_attached_files_back(tmp_path, zip_import):
    mealie = FakeMealie(zip_import=zip_import)
    old = _with_assets(mealie)
    archive, meta = _saved(mealie, tmp_path)
    result = archive.restore(meta["id"])
    restored = mealie.recipes[result["slug"]]
    assert mealie.assets[(restored["id"], "step-photo.png")] == PHOTO
    assert mealie.assets[(restored["id"], "manual.pdf")] == MANUAL
    assert [a["fileName"] for a in restored["assets"]] == ["step-photo.png", "manual.pdf"]
    assert f"/api/media/recipes/{restored['id']}/assets/step-photo.png" in restored["recipeInstructions"][0]["text"]
    if not zip_import:
        assert restored["id"] != old["id"]
    assert result["not_restored"] == meta["not_restored"]


def test_an_attached_file_that_cant_be_read_means_no_delete(tmp_path):
    mealie = _junk_mealie()
    junk = mealie.recipes["about-us"]
    junk["assets"] = [{"name": "x", "icon": "", "fileName": "gone.pdf"}]  # Mealie answers 404
    archive = RecipeArchive(tmp_path / "copies", mealie)
    report = RecipeJunkFilter(mealie, apply=True, dry_run=False, report_file=tmp_path / "r.json", archive=archive).run()
    assert "about-us" in mealie.recipes
    assert report["summary"]["deleted"] == 0
    assert not (tmp_path / "copies").exists() or not any((tmp_path / "copies").iterdir())


def test_an_attached_file_too_big_fails_the_copy(tmp_path, monkeypatch):
    mealie = FakeMealie()
    _with_assets(mealie)
    monkeypatch.setattr(deleted_recipes, "MAX_ASSET_BYTES", 4)
    with pytest.raises(CopyError, match="too big"):
        RecipeArchive(tmp_path, mealie).save("chili", reason="r", reason_code="c")


def test_an_unsafe_attached_file_name_fails_the_copy(tmp_path):
    mealie = FakeMealie()
    recipe = _chili(mealie)
    recipe["assets"] = [{"name": "x", "icon": "", "fileName": "../../state.db"}]
    with pytest.raises(CopyError, match="can't save safely"):
        RecipeArchive(tmp_path, mealie).save("chili", reason="r", reason_code="c")
    assert not any(tmp_path.iterdir())


def test_an_older_copy_lists_attached_files_as_not_restored(tmp_path):
    mealie = FakeMealie()
    _with_assets(mealie)
    archive = RecipeArchive(tmp_path, mealie)
    meta = archive.save("chili", reason="r", reason_code="c")
    folder = tmp_path / meta["id"]
    old_meta = {k: v for k, v in meta.items() if k not in ("not_restored", "assets")}
    (folder / "meta.json").write_text(json.dumps(old_meta))
    for child in (folder / "assets").iterdir():
        child.unlink()
    (folder / "assets").rmdir()
    [listed] = archive.list()
    assert "Attached files and step images" in listed["not_restored"]


# ── T15: no copy means no delete; an unreachable Mealie keeps the copy ──


def test_a_truncated_write_means_no_copy_and_no_delete(tmp_path, monkeypatch):
    mealie = _junk_mealie()
    mealie.recipes["about-us"]["image"] = None
    real_write = deleted_recipes.atomic_write_bytes

    def truncated(path, data):
        real_write(path, data[: len(data) // 2] if path.name == "export.zip" else data)

    monkeypatch.setattr(deleted_recipes, "atomic_write_bytes", truncated)
    archive = RecipeArchive(tmp_path / "copies", mealie)
    with pytest.raises(CopyError, match="zip doesn't match"):
        archive.save("about-us", reason="r", reason_code="c")
    assert not any((tmp_path / "copies").iterdir())
    report = RecipeJunkFilter(mealie, apply=True, dry_run=False, report_file=tmp_path / "r.json", archive=archive).run()
    assert "about-us" in mealie.recipes and report["summary"]["deleted"] == 0


@pytest.mark.parametrize("broken", ["export", "image"])
def test_export_or_image_errors_mean_no_delete(tmp_path, broken):
    mealie = _junk_mealie()
    if broken == "export":
        mealie.export_recipe_zip = lambda slug: (_ for _ in ()).throw(_timeout())
    else:
        mealie.zip_export = False
        mealie.recipes["about-us"]["image"] = "x"
        mealie.get_recipe_image = lambda recipe_id: (_ for _ in ()).throw(_http_error(500))
    archive = RecipeArchive(tmp_path / "copies", mealie)
    report = RecipeJunkFilter(mealie, apply=True, dry_run=False, report_file=tmp_path / "r.json", archive=archive).run()
    assert "about-us" in mealie.recipes
    assert report["summary"]["deleted"] == 0 and archive.list() == []


def test_restore_while_mealie_is_unreachable_keeps_the_copy(tmp_path):
    mealie = FakeMealie()
    _chili(mealie)
    archive, meta = _saved(mealie, tmp_path)
    mealie.get_recipe = lambda slug: (_ for _ in ()).throw(_timeout())
    with pytest.raises(CopyError, match="didn't answer"):
        archive.restore(meta["id"])
    assert archive.get(meta["id"]) is not None
    assert "import zip" not in mealie.calls


def test_a_renamed_upload_is_repointed_in_the_steps(tmp_path):
    """Mealie may store an upload under a new name; the step image must follow it."""
    mealie = FakeMealie(zip_import=False)
    _with_assets(mealie)
    archive, meta = _saved(mealie, tmp_path)
    mealie.rename_assets = {"step-photo.png": "step-photo-1.png"}
    restored = mealie.recipes[archive.restore(meta["id"])["slug"]]
    assert mealie.assets[(restored["id"], "step-photo-1.png")] == PHOTO
    text = restored["recipeInstructions"][0]["text"]
    assert f"/api/media/recipes/{restored['id']}/assets/step-photo-1.png" in text
    assert "step-photo.png" not in text


def test_a_failed_upload_takes_the_recipe_back_and_keeps_the_copy(tmp_path):
    mealie = FakeMealie(zip_import=False)
    _with_assets(mealie)
    archive, meta = _saved(mealie, tmp_path)
    mealie.asset_upload_fails = True
    with pytest.raises(CopyError, match="copy was kept"):
        archive.restore(meta["id"])
    assert "chili" not in mealie.recipes  # no half-made recipe left
    assert (archive.root / meta["id"]).is_dir()  # the copy is kept for another try
