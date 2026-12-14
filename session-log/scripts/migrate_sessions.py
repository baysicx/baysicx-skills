#!/usr/bin/env python3
"""Preview or migrate flat session history with reviewed title/result pairs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from archive_transaction import publish_changes, recover, stamp, store, sync_dir
from session_archive import (
    LEGACY,
    Archive,
    Entry,
    checkpoint,
    encode,
    legacy_status,
    locked,
    month_of,
    parse_month,
    read,
    render_month,
    render_root,
    safe,
)

LINK = re.compile(r"(?P<prefix>\]\(|^\s*\[[^]]+\]:\s+)(?P<url>[^\s)]+)", re.M)


def digest(text: str) -> str:
    """Bind reviewed labels and rollback to exact source or destination bytes."""
    return hashlib.sha256(text.encode()).hexdigest()


def relocate(text: str, old: Path, new: Path, moves: dict[Path, Path]) -> str:
    """Keep Markdown link destinations stable, excluding code and URI schemes."""

    def link(match):
        url = match["url"]
        if re.match(r"(?:[a-zA-Z][a-zA-Z0-9+.-]*:|#|//)", url):
            return match[0]
        path = re.split(r"[#?]", url, maxsplit=1)[0]
        target = Path(os.path.normpath(old.parent / path))
        if path.startswith("/") and target not in moves:
            return match[0]
        result = os.path.relpath(moves.get(target, target), new.parent)
        return match["prefix"] + result + url[len(path) :]

    output = []
    fence = None
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if fence:
            if stripped.startswith(fence):
                fence = None
        elif stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
        else:
            pieces = line.split("`")
            for i in range(0, len(pieces), 2):
                pieces[i] = LINK.sub(link, pieces[i])
            line = "`".join(pieces)
        output.append(line)
    return "".join(output)


def snapshot(root: Path) -> dict:
    """Include untracked history and detect additions before publication."""
    files = list(root.glob("*.md"))
    for month in root.glob("????-??"):
        files.extend(safe(root, month.name).glob("*.md"))
    return {
        str(p.relative_to(root)): stamp(safe(root, str(p.relative_to(root))))
        for p in files
    }


def plan_migration(root: Path, labels: dict, intro: str):
    """Build a candidate in memory. Preserve unreviewed history and reject orphans."""
    if not isinstance(labels, dict) or not all(
        isinstance(v, dict) for v in labels.values()
    ):
        raise ValueError("labels must map original filenames to reviewed results")
    if "| 月份 |" in intro or "session-archive:v2" in intro:
        raise ValueError("reserved index delimiters in intro")
    archive = Archive(root)
    if archive.errors:
        raise ValueError(str(archive.errors))
    if not (archive.flat or archive.legacy):
        return {}, dict(already_monthly=True)
    moves = {}
    for e in archive.entries:
        row = e.row
        if row.status != "summary-only" and "/" not in row.path:
            source = safe(root, row.path)
            dest = safe(root, month_of(row.stamp) + "/" + row.path)
            if dest.exists():
                raise ValueError(f"destination exists: {dest}")
            moves[source] = dest
    found = set(root.glob("[0-9]*.md"))
    if found != set(moves):
        raise ValueError(
            f"unmatched session records: {found.symmetric_difference(moves)}"
        )
    changes = {}
    months = {}
    needed = {}
    summaries = []
    for entry in archive.entries:
        row = entry.row
        month = month_of(row.stamp)
        if row.status == "summary-only":
            summaries.append(entry)
        else:
            old = safe(root, row.path)
            new = moves.get(old, old)
            source = read(old)
            if row.version == 1:
                status = legacy_status("\n".join(source.splitlines()[:20]))
                if status != "valid":
                    row = replace(row, status=status)
                if row.status == "valid":
                    checkpoint(row, source)
                elif len(source.splitlines()) < 12:
                    raise ValueError(f"missing marker: {old}")
                marker = source.splitlines()[11]
                prev = marker.partition(" previous=")[2]
            else:
                prev, _ = checkpoint(row, source)
            prior = (
                moves.get(root / prev, root / prev).relative_to(root).as_posix()
                if prev != "none"
                else prev
            )
            if row.mode == "incremental" and row.status == "valid":
                archive.chain(row)
            body = relocate(source, old, new, moves)
            if row.version == 1:
                body = body.replace(
                    marker, marker.partition(" previous=")[0] + " previous=" + prior, 1
                )
            elif prev != prior or source != body:
                first, _, tail = body.partition("\n")
                data = json.loads(
                    first.removeprefix("<!-- checkpoint:").removesuffix(" -->")
                )
                data.update(previous=prior, sha256=digest(tail))
                body = f"<!-- checkpoint:{encode(data)} -->\n{tail}"
            if new != old:
                label = labels.get(row.path, {})
                if label.get("sha256") != digest(source) or not all(
                    isinstance(label.get(k), str)
                    and len(label[k].splitlines()) == 1
                    and label[k].strip()
                    for k in ("title", "summary")
                ):
                    needed[row.path] = {
                        "title": "",
                        "summary": "",
                        "sha256": digest(source),
                    }
                row = replace(row, path=str(new.relative_to(root)))
                entry = Entry(
                    row,
                    label.get("title") or entry.title,
                    label.get("summary") or entry.summary,
                )
            if new != old or body != source:
                if row.status == "valid":
                    checkpoint(row, body)
                changes[row.path] = body
        months.setdefault(month, []).append(entry)
    if summaries:
        page = safe(root, "summary-only.md")
        original = read(page) if page.exists() else None
        text = original or "# 仅存摘要的会话\n"
        for entry in summaries:
            heading = "## " + entry.row.stamp
            if heading not in text.splitlines():
                text += f"\n{heading}\n\n{entry.summary}\n"
        if text != original:
            changes["summary-only.md"] = text
    for month, items in months.items():
        text = render_month(month, items)
        parse_month(month, text)
        changes[month + "/index.md"] = text
    changes["index.md"] = render_root(months, False, intro or archive.intro)
    if archive.legacy:
        changes[LEGACY] = None
    for old in moves:
        changes[old.name] = None
    return changes, dict(
        documents=len(moves),
        summary_only=len(summaries),
        months=sorted(months),
        needs_review=needed,
    )


def apply(root: Path, changes: dict, before: dict, backup: Path):
    """Keep a private rollback file outside the archive until explicitly removed."""
    if root in backup.resolve().parents:
        raise ValueError("keep the backup outside docs/sessions")
    after = {n: digest(v) if v is not None else None for n, v in changes.items()}
    originals = {
        name: read(safe(root, name)) if name in before else None for name in changes
    }
    modes = {
        name: safe(root, name).stat().st_mode & 0o777
        for name in changes
        if name in before
    }
    moved_modes = {
        name: modes[Path(name).name]
        for name in changes
        if "/" in name and Path(name).name != "index.md" and Path(name).name in modes
    }
    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    mask = os.umask(0o077)
    try:
        store(
            backup,
            json.dumps(
                dict(root=str(root), after=after, originals=originals, modes=modes),
                ensure_ascii=False,
            ),
        )
        sync_dir(backup.parent)
    finally:
        os.umask(mask)
    if snapshot(root) != before:
        raise RuntimeError("archive changed during migration, preview again")
    publish_changes(
        root, changes, {**dict.fromkeys(changes), **before}, modes=moved_modes
    )


def rollback(root: Path, backup: Path):
    """Restore only when the migrated files have not since changed."""
    before = snapshot(root)
    plan = json.loads(read(backup))
    if plan["root"] != str(root) or plan["after"].keys() != plan["originals"].keys():
        raise ValueError("backup belongs to a different archive or is incomplete")
    for name, expected in plan["after"].items():
        path = safe(root, name)
        if (digest(read(path)) if path.exists() else None) != expected:
            raise ValueError(f"cannot roll back modified path: {name}")
    publish_changes(
        root,
        plan["originals"],
        {**dict.fromkeys(plan["originals"]), **before},
        modes=plan.get("modes"),
    )
    for folder in root.iterdir():
        if (
            re.fullmatch(r"20\d\d-\d\d", folder.name)
            and not folder.is_symlink()
            and folder.is_dir()
            and not any(folder.iterdir())
        ):
            folder.rmdir()


def main() -> int:
    """Run the default preview, an explicit migration or a guarded rollback."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument(
        "--labels",
        type=Path,
        help="Reviewed needs_review mapping keyed by original filename",
    )
    parser.add_argument(
        "--intro", default="", help="Optional archive navigation introduction"
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--apply", type=Path, metavar="BACKUP")
    action.add_argument("--rollback", type=Path, metavar="BACKUP")
    args = parser.parse_args()
    try:
        with locked(args.workspace, write=bool(args.apply or args.rollback)) as root:
            if args.apply or args.rollback:
                recover(root)
            if args.rollback:
                rollback(root, args.rollback)
                print("Rollback complete")
                return 0
            before = snapshot(root)
            changes, report = plan_migration(
                root, json.loads(read(args.labels)) if args.labels else {}, args.intro
            )
            if args.apply and changes:
                if report["needs_review"]:
                    raise ValueError(
                        "missing or stale labels, run preview before applying"
                    )
                apply(root, changes, before, args.apply)
                report["backup"] = str(args.apply)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
