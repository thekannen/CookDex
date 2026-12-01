"""What the foods and units cleanups share: name matching and the checkpoint
that remembers which items were already merged, so an interrupted apply
can pick up where it stopped."""
from __future__ import annotations

import json
import unicodedata
from pathlib import Path

from .atomic_write import atomic_write_text


class MergeCheckpointMixin:
    checkpoint_dir: Path
    checkpoint_path: Path

    @staticmethod
    def normalize_name(name: str) -> str:
        text = unicodedata.normalize("NFKC", str(name or ""))
        return " ".join(text.strip().casefold().split())

    def load_checkpoint(self) -> set[str]:
        if not self.checkpoint_path.exists():
            return set()
        try:
            payload = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        except Exception:
            return set()
        merged = payload.get("merged_source_ids", [])
        if not isinstance(merged, list):
            return set()
        return {str(item) for item in merged if str(item).strip()}

    def save_checkpoint(self, merged_source_ids: set[str]) -> None:
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        payload = {"merged_source_ids": sorted(merged_source_ids)}
        atomic_write_text(self.checkpoint_path, json.dumps(payload, indent=2))
