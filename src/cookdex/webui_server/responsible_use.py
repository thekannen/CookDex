"""Discover's responsible-use terms, which an owner accepts once.

Discover crawls sites the people running CookDex choose, so they are the ones
responsible for following those sites' terms. Until an owner accepts this,
nothing runs the recipe dredger: not a preview, an import, a schedule or an
automation step.

The terms text lives here, and the web UI shows exactly this text. An
acceptance records the SHA-256 of the text and is signed with a key derived
from CookDex's master key, so it no longer counts if the wording changes or if
anyone edits the stored record: an owner has to accept again.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from .state import StateStore, utc_now_iso

DREDGER_TASK = "recipe-dredger"
_DOC_KEY = "discover_responsible_use"

NOT_ACCEPTED = "An owner has to accept Discover's responsible-use terms on the Discover page first."

TERMS: dict[str, Any] = {
    "title": "Before you use Discover",
    "intro": (
        "Discover visits the recipe sites you switch on or add, and copies their recipes into your Mealie. "
        "Some sites' terms of use don't allow automated visits like this."
    ),
    "points": [
        "You choose which sites Discover visits, so checking and following each site's terms is up to you.",
        "The suggested sources didn't ban this when we last read their terms, but terms change. "
        "Sites you add yourself haven't been checked by anyone.",
        "Discover is for your own recipe collection. Don't use it to republish other people's recipes.",
        "CookDex is provided as-is, without any warranty, and its authors aren't responsible for how it's used.",
    ],
    "note": "CookDex always says who it is, follows each site's robots.txt and waits between requests.",
}

_signing_key: bytes | None = None


def configure(master_key: str) -> None:
    """Set the signing key, derived from CookDex's master key. Called at startup."""
    global _signing_key
    _signing_key = hashlib.sha256(b"cookdex:discover-terms:" + master_key.encode("utf-8")).digest()


def terms_hash() -> str:
    """The SHA-256 of the terms as shown; any change to the wording changes it."""
    return hashlib.sha256(json.dumps(TERMS, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _signature(record: dict[str, Any]) -> str:
    if _signing_key is None:
        raise RuntimeError("responsible_use.configure() wasn't called")
    signed = {key: record.get(key) for key in ("terms_sha256", "accepted_by", "accepted_at")}
    payload = json.dumps(signed, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hmac.new(_signing_key, payload, hashlib.sha256).hexdigest()


def acceptance(state: StateStore) -> dict[str, Any] | None:
    """Who accepted the current terms and when, or None if no valid acceptance exists.

    A record for other wording, an unsigned one from an earlier version, or one
    whose signature doesn't match (edited by hand, or a new master key) doesn't count.
    """
    record = state.get_document(_DOC_KEY)
    if not isinstance(record, dict) or record.get("terms_sha256") != terms_hash() or _signing_key is None:
        return None
    if not hmac.compare_digest(str(record.get("signature") or ""), _signature(record)):
        return None
    return {key: record[key] for key in ("accepted_by", "accepted_at", "terms_sha256") if key in record}


def is_accepted(state: StateStore) -> bool:
    return acceptance(state) is not None


def accept(state: StateStore, username: str) -> dict[str, Any]:
    record: dict[str, Any] = {"terms_sha256": terms_hash(), "accepted_by": username, "accepted_at": utc_now_iso()}
    record["signature"] = _signature(record)
    state.set_document(_DOC_KEY, record)
    return {key: record[key] for key in ("accepted_by", "accepted_at", "terms_sha256")}


def uses_dredger(task_id: str, options: dict[str, Any] | None) -> bool:
    """Whether a run, or any step of an automation, is the recipe dredger."""
    if task_id == DREDGER_TASK:
        return True
    spec = (options or {}).get("workflow")
    if not isinstance(spec, dict):
        return False
    return any(isinstance(step, dict) and step.get("task_id") == DREDGER_TASK for step in spec.get("steps") or [])


def blocked_reason(state: StateStore, task_id: str, options: dict[str, Any] | None = None) -> str:
    """Why this run can't start yet, or '' if it can."""
    if uses_dredger(task_id, options) and not is_accepted(state):
        return NOT_ACCEPTED
    return ""
