#!/usr/bin/env python3
"""Select the newest valid checkpoint chain for distinct Codex threads."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from session_archive import JOURNAL, Archive, locked, safe


def positive_integer(value: str) -> int:
    """Parse a strictly positive integer."""
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("count must be a positive integer")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Select recent valid session state for distinct threads."
    )
    parser.add_argument(
        "--count",
        type=positive_integer,
        default=3,
        help="Number of distinct thread states to select. Defaults to 3.",
    )
    parser.add_argument(
        "--start",
        default=".",
        help="Start directory for upward index discovery. Defaults to cwd.",
    )
    parser.add_argument(
        "--workspace",
        help="Optional active-workspace fallback when upward discovery finds no index.",
    )
    return parser


def discover_index(start: Path, workspace: Path | None) -> Path | None:
    """Stay within ancestors and the explicit fallback workspace."""
    start = start.expanduser().resolve()
    if start.is_file():
        start = start.parent
    candidates = [start, *start.parents]
    if workspace:
        candidates.append(workspace.expanduser().resolve())
    for directory in candidates:
        root = directory / "docs" / "sessions"
        if root.exists() or root.is_symlink():
            index = safe(directory, "docs/sessions/index.md")
            if index.exists() or safe(root, JOURNAL).exists():
                return index
    return None


def select_threads(index_path: Path, count: int) -> dict[str, object]:
    """Skip broken threads without silently resuming their older state."""
    threads = []
    skipped = []
    with locked(index_path.parents[2]) as root:
        archive = Archive(root, selecting=True)
        for thread, reason in archive.bad_legacy.items():
            skipped.append(dict(thread_id=thread, path=None, reason=reason))
        for latest in sorted(
            archive.latest.values(), key=lambda row: row.order, reverse=True
        ):
            try:
                chain = archive.chain(latest)
            except (ValueError, OSError) as exc:
                skipped.append(
                    dict(thread_id=latest.thread, path=latest.path, reason=str(exc))
                )
                continue
            threads.append(
                dict(
                    thread_id=latest.thread,
                    latest_save_seq=latest.seq,
                    latest_timestamp=latest.stamp,
                    latest_path=chain[-1]["path"],
                    chain_paths=[item["path"] for item in chain],
                    handoffs=[item["handoff"] for item in chain],
                )
            )
            if len(threads) == count:
                break
    return dict(
        index_path=str(index_path),
        requested_count=count,
        selected_count=len(threads),
        threads=threads,
        skipped=skipped,
    )


def print_json(value: object) -> None:
    """Print stable JSON for the calling Skill."""
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


def main() -> int:
    """Discover the index and print selected checkpoint chains."""
    args = build_parser().parse_args()
    try:
        workspace = Path(args.workspace) if args.workspace else None
        index_path = discover_index(Path(args.start), workspace)
        if index_path is None:
            print_json(
                {
                    "index_path": None,
                    "requested_count": args.count,
                    "selected_count": 0,
                    "threads": [],
                    "skipped": [],
                }
            )
            return 0
        print_json(select_threads(index_path, args.count))
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
