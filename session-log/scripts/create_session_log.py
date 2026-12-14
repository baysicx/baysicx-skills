#!/usr/bin/env python3
"""Inspect and publish monthly, versioned Codex checkpoints."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from archive_transaction import publish_changes, recover, stamp
from session_archive import (
    DETAILS,
    IDENT,
    LEGACY,
    MAX_DELTAS,
    Archive,
    Entry,
    Row,
    checkpoint,
    encode,
    locked,
    month_of,
    parse_month,
    render_month,
    render_root,
    safe,
)


def inspect(archive: Archive, thread: str, mode: str) -> dict:
    """Bind the decision to the latest state and all of its dependencies."""
    if archive.errors:
        raise ValueError(f"inconsistent session index: {archive.errors}")
    latest = archive.latest.get(thread)
    chain = []
    reason = "no previous checkpoint"
    if latest:
        try:
            chain = archive.chain(latest)
            reason = "continuing a valid checkpoint chain"
        except (OSError, ValueError) as exc:
            reason = str(exc)
    deltas = max(0, len(chain) - 1)
    recommended = "incremental" if chain else "full"
    if mode == "full":
        recommended, reason = "full", "full mode was requested"
    elif deltas >= MAX_DELTAS:
        recommended, reason = "full", "two incrementals require a new full anchor"
    identity = [
        thread,
        asdict(latest) if latest else None,
        [item["sha256"] for item in chain],
    ]
    return dict(
        thread_id=thread,
        next_save_seq=latest.seq + 1 if latest else 1,
        previous=latest.path if latest else "none",
        consecutive_incrementals=deltas,
        chain_valid=bool(chain),
        requested_mode=mode,
        recommended_mode=recommended,
        reason=reason,
        anchor=chain[0]["path"] if chain else None,
        chain_paths=[item["path"] for item in chain],
        fingerprint=hashlib.sha256(encode({"chain": identity}).encode()).hexdigest(),
    )


def validate_body(body: str) -> tuple[str, str]:
    """Extract the title and result from a nonempty, bounded handoff section."""
    if body.count(DETAILS) > 1 or "<!-- checkpoint:" in body:
        raise ValueError("ambiguous checkpoint metadata or details boundary")
    handoff, separator, details = body.partition(DETAILS)
    if separator and (
        not handoff.endswith("\n")
        or not details.startswith("\n")
        or not details.strip()
    ):
        raise ValueError("details marker must occupy its own line before evidence")
    lines = [s.strip() for s in handoff.splitlines() if s.strip()]
    if (
        len(lines) < 4
        or not lines[0].startswith("# ")
        or lines[1].startswith("#")
        or not any(s.startswith("## ") for s in lines[2:])
        or lines[-1].startswith("#")
        or any(s.startswith("# ") for s in lines[1:])
    ):
        raise ValueError(
            "expected one title, one result and a nonempty handoff with headings"
        )
    return lines[0][2:].strip(), lines[1]


def publish(
    *,
    workspace: Path,
    thread_id: str,
    slug: str,
    timestamp: str,
    requested_mode: str,
    expected_previous: str | None,
    body: str,
    expected_fingerprint: str | None = None,
    status: str = "valid",
) -> dict:
    """Commit the supplied body only under the mode for which it was authored."""
    body = body.strip() + "\n"
    title, summary = validate_body(body)
    month = month_of(timestamp)
    if not IDENT.fullmatch(thread_id) or not re.fullmatch(
        r"[a-z0-9]+(?:-[a-z0-9]+)*", slug
    ):
        raise ValueError("invalid thread or slug")
    with locked(workspace, write=True) as root:
        recover(root)
        month_index = month + "/index.md"
        expected = {
            name: stamp(safe(root, name)) for name in ("index.md", month_index, LEGACY)
        }
        archive = Archive(root)
        state = inspect(archive, thread_id, requested_mode)
        previous = state["previous"]
        mode = state["recommended_mode"]
        if (
            (expected_previous is not None and expected_previous != previous)
            or (
                expected_fingerprint is not None
                and expected_fingerprint != state["fingerprint"]
            )
            or (requested_mode == "incremental" and mode != "incremental")
        ):
            raise RuntimeError(
                "session state changed after inspection, inspect and regenerate the body"
            )
        if requested_mode in ("auto", "incremental") and (
            not expected_fingerprint or not expected_previous
        ):
            raise ValueError(
                "automatic or incremental publication requires the inspected fingerprint and predecessor"
            )
        base = f"{month}/{timestamp}-{slug}"
        name = base + ".md"
        number = 1
        while safe(root, name).exists() or name in archive.by_path:
            number += 1
            name = f"{base}-{number}.md"
        expected[name] = None
        row = Row(
            thread_id,
            state["next_save_seq"],
            mode,
            timestamp,
            name,
            len(archive.entries) + 1,
            status,
        )
        if mode == "incremental":
            first, rest = body.split("\n", 1)
            result, tail = rest.lstrip().split("\n", 1)
            anchor = os.path.relpath(state["anchor"], root / month)
            prior = os.path.relpath(root / previous, root / month)
            labels = (
                ("全量记录", "上一记录")
                if re.search(r"[\u3400-\u9fff]", body)
                else ("Full anchor", "Previous")
            )
            body = f"{first}\n\n{result}\n\n[{labels[0]}]({anchor}) · [{labels[1]}]({prior})\n\n{tail.lstrip()}"
        meta = dict(
            asdict(row),
            previous=previous,
            sha256=hashlib.sha256(body.encode()).hexdigest(),
        )
        content = f"<!-- checkpoint:{encode(meta)} -->\n{body}"
        checkpoint(row, content)
        changes = {name: content}
        if archive.flat:
            changes[LEGACY] = archive.flat
            archive.legacy = True
        entries = archive.months.setdefault(month, [])
        entries.append(Entry(row, title, summary))
        changes[month_index] = render_month(month, entries)
        parse_month(month, changes[month_index])
        changes["index.md"] = render_root(archive.months, archive.legacy, archive.intro)
        publish_changes(root, changes, expected)
        return dict(
            path=str(root / name),
            relative_path=name,
            index_path=str(root / "index.md"),
            month_index_path=str(root / month_index),
            thread_id=thread_id,
            save_seq=row.seq,
            mode=mode,
            previous=previous,
            reason=state["reason"],
        )


def main() -> int:
    """Run a read-only inspection, explicit transaction recovery or a write."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--inspect", action="store_true")
    action.add_argument(
        "--recover", action="store_true", help="Roll back an interrupted publication"
    )
    parser.add_argument("--mode", choices=["auto", "full", "incremental"])
    parser.add_argument("--thread-id", default=os.environ.get("CODEX_THREAD_ID", ""))
    parser.add_argument(
        "--status", choices=["valid", "invalid", "superseded"], default="valid"
    )
    parser.add_argument("--slug")
    parser.add_argument("--timestamp")
    parser.add_argument("--expected-previous")
    parser.add_argument("--expected-fingerprint")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    workspace = args.workspace.expanduser().resolve()
    try:
        if args.recover:
            with locked(workspace, write=True) as root:
                recover(root)
            return 0
        if not IDENT.fullmatch(args.thread_id):
            raise ValueError(
                "thread ID is required and must contain supported characters"
            )
        if args.inspect:
            with locked(workspace) as root:
                result = inspect(Archive(root), args.thread_id, args.mode or "auto")
        else:
            if not args.slug:
                raise ValueError("--slug is required when writing")
            result = publish(
                workspace=workspace,
                thread_id=args.thread_id,
                slug=re.sub("[^a-z0-9]+", "-", args.slug.lower()).strip("-"),
                timestamp=args.timestamp or datetime.now().strftime("%y%m%d-%H%M%S"),
                requested_mode=args.mode or "full",
                body=sys.stdin.read(),
                expected_previous=args.expected_previous,
                expected_fingerprint=args.expected_fingerprint,
                status=args.status,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(result, ensure_ascii=False)
        if args.inspect or args.json
        else result["path"]
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
