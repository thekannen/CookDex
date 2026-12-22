"""The taxonomy audit's list of tags that look like the same tag."""
from __future__ import annotations

from cookdex.audit_taxonomy import find_similar_tags


def test_similar_tags_fold_accents_and_keep_other_alphabets_apart() -> None:
    names = ["Crème", "Creme", "Gluten-Free", "Gluten Free", "Суп", "Салат", "★", "♥"]
    assert find_similar_tags([{"name": name} for name in names]) == [["Creme", "Crème"], ["Gluten Free", "Gluten-Free"]]
