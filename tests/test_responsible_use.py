"""Discover's terms acceptance is tied to the exact text and can't be edited by hand."""
from __future__ import annotations

import copy

import pytest

from cookdex.webui_server import responsible_use


class _State:
    def __init__(self):
        self.docs: dict = {}

    def get_document(self, key):
        return copy.deepcopy(self.docs.get(key))

    def set_document(self, key, value):
        self.docs[key] = copy.deepcopy(value)


@pytest.fixture
def state():
    responsible_use.configure("master-key-one")
    return _State()


def _record(state):
    return state.docs["discover_responsible_use"]


def test_an_acceptance_counts(state):
    assert not responsible_use.is_accepted(state)
    accepted = responsible_use.accept(state, "owner")
    assert accepted["accepted_by"] == "owner" and accepted["terms_sha256"] == responsible_use.terms_hash()
    assert responsible_use.is_accepted(state)
    assert "signature" not in responsible_use.acceptance(state)


@pytest.mark.parametrize("field, value", [("accepted_by", "someone-else"), ("accepted_at", "2000-01-01T00:00:00Z"),
                                          ("signature", "0" * 64), ("terms_sha256", "f" * 64)])
def test_an_edited_record_no_longer_counts(state, field, value):
    responsible_use.accept(state, "owner")
    _record(state)[field] = value
    assert not responsible_use.is_accepted(state)


def test_changed_wording_needs_a_new_acceptance(state, monkeypatch):
    responsible_use.accept(state, "owner")
    changed = copy.deepcopy(responsible_use.TERMS)
    changed["points"].append("A new rule.")
    monkeypatch.setattr(responsible_use, "TERMS", changed)
    assert not responsible_use.is_accepted(state)


def test_older_unsigned_acceptances_and_another_key_dont_count(state):
    state.docs["discover_responsible_use"] = {"version": 1, "accepted_by": "owner", "accepted_at": "2026-11-24T10:00:00Z"}
    assert not responsible_use.is_accepted(state)
    responsible_use.accept(state, "owner")
    responsible_use.configure("master-key-two")
    assert not responsible_use.is_accepted(state)
