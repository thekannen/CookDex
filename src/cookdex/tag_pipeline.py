"""Two-layer recipe tagging pipeline.

Layer 1 — Rule-based (deterministic, free, always available)
    Derives regex patterns from taxonomy item names and matches against
    recipe title/description.  Works without any AI provider.

Layer 2 — LLM-based (semantic, optional)
    Sends batches of recipes to an AI provider for richer classification.
    Only runs when an AI provider is configured (or forced via --provider).

Both layers assign Categories, Tags, and Tools.  Layer 2 fills gaps that
simple name-matching cannot reach.

Usage
-----
    # Preview both layers (rules + AI if configured)
    python -m cookdex.tag_pipeline

    # Write the changes (DRY_RUN=true still keeps it a preview)
    python -m cookdex.tag_pipeline --apply

    # Rules only (no AI)
    python -m cookdex.tag_pipeline --skip-ai

    # AI only (skip rules)
    python -m cookdex.tag_pipeline --skip-rules

    # Override AI provider
    python -m cookdex.tag_pipeline --provider anthropic
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time

from .config import ai_provider_ready, env_or_config, to_bool
from .reporting import fmt_elapsed


def _resolve_ai_provider(explicit: str = "") -> tuple[str, str]:
    """Return (provider, reason_if_unusable) for the AI layer."""
    provider = str(
        explicit or env_or_config("CATEGORIZER_PROVIDER", "chatgpt")
    ).strip().lower()
    if not provider or provider in {"none", "off", "false", "0", "disabled"}:
        return "", "AI is turned off in Settings → AI"
    if not ai_provider_ready(provider):
        return "", f"the {provider} provider isn't set up yet in Settings → AI"
    return provider, ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Two-layer recipe tagging: rules first, then optional AI.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--provider",
        choices=["chatgpt", "ollama", "anthropic"],
        default=None,
        help="Override AI provider for Layer 2.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes (the default is a preview). DRY_RUN=true keeps it a preview.",
    )
    parser.add_argument(
        "--skip-ai",
        action="store_true",
        help="Skip the AI layer entirely (rules only).",
    )
    parser.add_argument(
        "--skip-rules",
        action="store_true",
        help="Skip the rules layer entirely (AI only).",
    )
    parser.add_argument(
        "--use-db",
        action="store_true",
        help="Use direct DB queries for the rules layer.",
    )
    parser.add_argument(
        "--missing-targets",
        choices=["skip", "create"],
        default="skip",
        help="How to handle missing rule targets: 'skip' (default) or 'create'.",
    )
    parser.add_argument(
        "--config",
        default="",
        metavar="FILE",
        help="Custom rules file for Layer 1 (overrides taxonomy derivation).",
    )
    parser.add_argument(
        "--recat",
        action="store_true",
        help="Re-categorize all recipes (passed to AI layer).",
    )
    parser.add_argument(
        "--max-recipes",
        type=int,
        default=None,
        metavar="N",
        help="Only send the first N qualifying recipes to the AI layer.",
    )
    for kind in ("categories", "tags", "tools"):
        parser.add_argument(f"--missing-{kind}", action="store_true", help=f"AI layer: only recipes missing {kind}.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    dry_run = bool(env_or_config("DRY_RUN", False, to_bool)) or not args.apply
    results: list[tuple[str, int]] = []

    # Layer 1: Rule-based tagging
    if not args.skip_rules:
        cmd = [sys.executable, "-m", "cookdex.rule_tagger"]
        if not dry_run:
            cmd.append("--apply")
        if args.use_db:
            cmd.append("--use-db")
        cmd.extend(["--missing-targets", args.missing_targets])
        if args.config:
            cmd.extend(["--config", args.config])
        else:
            cmd.append("--from-taxonomy")

        print("[info] -------- Layer 1: Rule-based tagging --------", flush=True)
        t0 = time.monotonic()
        completed = subprocess.run(cmd, check=False)
        elapsed = time.monotonic() - t0
        status = "done" if completed.returncode == 0 else "error"
        print(f"[{status}] Layer 1 ({fmt_elapsed(elapsed)})", flush=True)
        results.append(("rules", completed.returncode))

    # Layer 2: AI categorization
    if not args.skip_ai:
        provider, reason = _resolve_ai_provider(args.provider or "")
        if provider:
            cmd = [sys.executable, "-m", "cookdex.recipe_categorizer", "--provider", provider]
            if not dry_run:
                cmd.append("--apply")
            if args.recat:
                cmd.append("--recat")
            if args.max_recipes:
                cmd.extend(["--max-recipes", str(args.max_recipes)])
            for kind in ("categories", "tags", "tools"):
                if getattr(args, f"missing_{kind}"):
                    cmd.append(f"--missing-{kind}")

            print("[info] -------- Layer 2: AI categorization --------", flush=True)
            t0 = time.monotonic()
            completed = subprocess.run(cmd, check=False)
            elapsed = time.monotonic() - t0
            status = "done" if completed.returncode == 0 else "error"
            print(f"[{status}] Layer 2 ({fmt_elapsed(elapsed)})", flush=True)
            results.append(("ai", completed.returncode))
        else:
            print(
                f"[skip] Layer 2: AI step skipped because {reason}. Rules still ran.",
                flush=True,
            )

    if not results:
        print("[warn] Both layers skipped — nothing to do.", flush=True)
        return 0

    failed = [name for name, code in results if code != 0]
    if failed:
        print(f"[done] {len(results)} layer(s) run — failed: {', '.join(failed)}", flush=True)
        return 1

    print(f"[done] {len(results)} layer(s) run — all passed", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
