"""Crash recovery for multi-file archive changes under the session directory lock."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

from session_archive import JOURNAL, read, safe


def sync_dir(path: Path) -> None:
    """Persist directory entry changes."""
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stamp(path: Path):
    """Compare file identity and modification state without re-reading bodies."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def store(path: Path, text: str):
    """Persist a complete candidate before exposing it."""
    with path.open("x", encoding="utf-8", newline="") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def retire(root: Path, journal: Path) -> None:
    """Rename the journal before cleanup so interrupted cleanup cannot roll back a commit."""
    garbage = Path(tempfile.mkdtemp(dir=root, prefix=".session-done-"))
    os.replace(journal, garbage)
    sync_dir(root)
    shutil.rmtree(garbage)


def recover(root: Path) -> None:
    """Undo an interrupted publication. Refuse to overwrite independent edits."""
    journal = safe(root, JOURNAL)
    if not journal.exists():
        return
    plan = json.loads(read(safe(journal, "plan.json")))
    if not isinstance(plan, list):
        raise ValueError("unknown session journal")
    for i in reversed(range(len(plan))):
        name, old, new = plan[i]
        target = safe(root, name)
        backup = safe(journal, f"{i}.old")
        if stamp(target) == old:
            continue
        if stamp(target) != new:
            raise RuntimeError(f"concurrent edit during session recovery: {name}")
        if old is None:
            target.unlink()
        elif stamp(backup) == old:
            os.replace(backup, target)
        else:
            raise RuntimeError(f"missing backup during session recovery: {name}")
        sync_dir(target.parent)
    for directory in {safe(root, item[0]).parent for item in plan} - {root}:
        if directory.exists() and not any(directory.iterdir()):
            directory.rmdir()
    retire(root, journal)


def publish_changes(
    root: Path,
    changes: dict[str, str | None],
    expected: dict,
    *,
    modes: dict[str, int] | None = None,
) -> None:
    """Publish new files and removals together, with old inodes retained until commit."""
    journal = safe(root, JOURNAL)
    stage = Path(tempfile.mkdtemp(dir=root, prefix=".session-stage-"))
    plan = []
    try:
        for i, (name, content) in enumerate(changes.items()):
            target = safe(root, name)
            old = expected[name]
            if stamp(target) != old:
                raise RuntimeError(f"archive changed: {name}")
            if old is not None:
                if not target.is_file():
                    raise ValueError(f"invalid target: {target}")
                os.link(target, stage / f"{i}.old", follow_symlinks=False)
            candidate = stage / f"{i}.new"
            if content is not None:
                store(candidate, content)
                if modes and name in modes:
                    candidate.chmod(modes[name] & 0o777)
                elif old is not None:
                    candidate.chmod(target.stat().st_mode & 0o777)
            plan.append((name, old, stamp(candidate)))
        store(stage / "plan.json", json.dumps(plan))
        sync_dir(stage)
        for name, identity in expected.items():
            if stamp(safe(root, name)) != identity:
                raise RuntimeError(f"archive changed: {name}")
        os.rename(stage, journal)
        sync_dir(root)
        try:
            for i, (name, old, new) in enumerate(plan):
                target = safe(root, name)
                target.parent.mkdir(exist_ok=True)
                if stamp(target) != old:
                    raise RuntimeError(f"archive changed: {name}")
                if new is None:
                    target.unlink()
                elif old is None:
                    os.link(journal / f"{i}.new", target)
                else:
                    os.replace(journal / f"{i}.new", target)
            for directory in {safe(root, n).parent for n in changes} | {root}:
                sync_dir(directory)
        except BaseException:
            recover(root)
            raise
        retire(root, journal)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
