"""Session archive protocol. Keep both independently installable Skill copies identical."""

from __future__ import annotations

import fcntl
import hashlib
import html
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

ROOT = "<!-- session-archive:v2 -->"
LEGACY = "legacy-index.md"
OLD_HEADER = "| Thread ID | Save Seq | Mode | Timestamp | Slug | Path | Summary |"
OLD_RULE = "| --- | ---: | --- | --- | --- | --- | --- |"
MONTH = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")
IDENT = re.compile(r"[A-Za-z0-9._:-]+")
OLD_ROW = re.compile(
    r"\| `([^`]+)` \| (\d+) \| (full|incremental) \| `(\d{6}-\d{6})` \| "
    r"`([^`]+)` \| (?:\[[^]]+\]\(([^)]+)\)|`([^`]+)`（仅存摘要）) \| (.*) \|"
)
OLD_HEADINGS = (
    "# Summary",
    "## Goal",
    "## Context",
    "## Key Decisions",
    "## Work Performed",
    "## Files Changed",
    "## Validation",
    "## Open Questions / Next Steps",
)
OLD_MARKER = re.compile(
    r"session: thread_id=(\S+) save_seq=(\d+) mode=(full|incremental) previous=(\S+)"
)
STATUS = {"valid", "invalid", "superseded", "summary-only"}
DETAILS = "<!-- session:details -->"
JOURNAL = ".session-transaction"
MAX_DELTAS = 2


def month_of(stamp: str) -> str:
    """Validate both the date and the output directory."""
    if not re.fullmatch(r"[0-9]{6}-[0-9]{6}", stamp):
        raise ValueError("timestamp must match YYMMDD-HHMMSS")
    return datetime.strptime("20" + stamp, "%Y%m%d-%H%M%S").strftime("%Y-%m")


def safe(root: Path, name: str) -> Path:
    """Reject aliases, parent traversal and symlinks, including dangling ones."""
    rel = Path(name)
    if (
        not rel.parts
        or rel.is_absolute()
        or ".." in rel.parts
        or str(rel) != name
        or "\\" in name
    ):
        raise ValueError(f"unsafe session path: {name}")
    path = root
    for part in rel.parts:
        path /= part
        if path.is_symlink():
            raise ValueError(f"unsafe session path (symlink): {path}")
    return path


def read(path: Path) -> str:
    """Read a regular file without following the final component."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r", encoding="utf-8", newline="") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"not a regular file: {path}")
        return stream.read()


@contextmanager
def locked(workspace: Path, *, write: bool = False):
    """Lock the stable directory inode across index replacements."""
    root = safe(workspace.resolve(), "docs/sessions")
    if write:
        root.mkdir(parents=True, exist_ok=True)
    elif not root.exists():
        yield root
        return
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        if not write and safe(root, JOURNAL).exists():
            raise ValueError(
                "interrupted session update, run the writer with --recover"
            )
        yield root
    finally:
        os.close(fd)


def legacy_status(text: str) -> str:
    """Honor explicit old declarations, never incidental restrictions in prose."""
    for line in text.splitlines():
        value = line.strip().lower()
        match = re.match(
            r"(?:checkpoint )?status\s*[:=]\s*(invalid|superseded)\b", value
        )
        if match:
            return match[1]
        if value.startswith("superseded by "):
            return "superseded"
        if value.startswith(
            ("本对话已由用户明确判定为失效", "本会话已由用户明确判定为失效")
        ):
            return "invalid"
    return "valid"


def encode(data: dict) -> str:
    """Serialize a single-line HTML comment payload."""
    return json.dumps(
        data, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).replace("--", r"\u002d\u002d")


def cell(value: str) -> str:
    """Keep plain text in a Markdown table cell."""
    return (
        html.escape(value, quote=False)
        .replace("\\", "&#92;")
        .replace("|", "&#124;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
        .replace("`", "&#96;")
    )


@dataclass(frozen=True)
class Row:
    """Metadata for one saved state, including its global publication order."""

    thread: str
    seq: int
    mode: str
    stamp: str
    path: str
    order: int
    status: str = "valid"
    version: int = 2

    def __post_init__(self):
        if (
            not isinstance(self.thread, str)
            or not IDENT.fullmatch(self.thread)
            or type(self.seq) is not int
            or self.seq < 1
            or type(self.order) is not int
            or self.order < 1
            or self.mode not in ("full", "incremental")
            or type(self.version) is not int
            or self.version not in (1, 2)
            or self.status not in STATUS
            or not isinstance(self.path, str)
            or not self.path
            or not isinstance(self.stamp, str)
        ):
            raise ValueError("invalid session row metadata")
        month_of(self.stamp)


@dataclass(frozen=True)
class Entry:
    """The two visible labels are kept separate from checkpoint identity."""

    row: Row
    title: str
    summary: str


def parse_old(text: str, *, errors: dict | None = None) -> list[Entry]:
    """Read both historical preambles and both historical summary-only forms."""
    lines = text.splitlines()
    if OLD_HEADER not in lines or not text.endswith("\n"):
        raise ValueError("incomplete or incompatible session index")
    start = lines.index(OLD_HEADER)
    if lines[start + 1 : start + 2] != [OLD_RULE] or any(
        line.lstrip().startswith("|") for line in lines[:start]
    ):
        raise ValueError("invalid session index header")
    entries = []
    order = 0
    for number, line in enumerate(lines[start + 2 :], start + 3):
        if not line.strip():
            continue
        order += 1
        match = OLD_ROW.fullmatch(line)
        if not match:
            reason = f"invalid session index row at line {number}"
            identity = re.match(r"^\| `([A-Za-z0-9._:-]+)` \|", line)
            if errors is None or not identity:
                raise ValueError(reason)
            errors[order] = (identity[1], reason)
            continue
        thread, seq, mode, stamp, slug, path, missing, summary = match.groups()
        summary = summary.replace("\\|", "|")
        status = legacy_status(summary)
        if missing or path == "summary-only.md#" + stamp:
            path, status = "summary-only.md#" + stamp, "summary-only"
        entries.append(
            Entry(
                Row(thread, int(seq), mode, stamp, path, order, status, 1),
                slug,
                summary,
            )
        )
    return entries


def month_header(month: str) -> str:
    """Return the visible table header."""
    return (
        f"# {month} 会话记录\n\n[全部月份](../index.md)\n\n"
        "| 时间 | 会话主题 | 结论 | 类型 |\n| --- | --- | --- | --- |\n"
    )


def format_entry(entry: Entry) -> str:
    """Render a linked title and an outcome, keeping identity out of view."""
    row = entry.row
    month = month_of(row.stamp)
    if row.status == "summary-only":
        if row.path != f"summary-only.md#{row.stamp}":
            raise ValueError("invalid summary reference")
        link = "../" + row.path
    else:
        link = Path(row.path).name
        if row.path != f"{month}/{link}" or not re.fullmatch(
            r"[A-Za-z0-9._-]+\.md", link
        ):
            raise ValueError(f"unsafe session path: {row.path}")
    kind = {"invalid": "失效", "superseded": "已替代", "summary-only": "仅存摘要"}.get(
        row.status, "全量" if row.mode == "full" else "增量"
    )
    date = datetime.strptime("20" + row.stamp, "%Y%m%d-%H%M%S")
    return (
        f"| {date:%m-%d %H:%M:%S} | [{cell(entry.title)}]({link}) | {cell(entry.summary)} | "
        f"{kind} <!-- session:{encode(asdict(row))} --> |\n"
    )


def render_month(month: str, entries: list[Entry]) -> str:
    """Render most recently published first, even for backdated imports."""
    return month_header(month) + "".join(
        format_entry(e)
        for e in sorted(entries, key=lambda e: e.row.order, reverse=True)
    )


def parse_month(month: str, text: str, *, errors: dict | None = None) -> list[Entry]:
    """Check every data line, including lines with a damaged prefix."""
    header = month_header(month)
    if not text.startswith(header) or not text.endswith("\n"):
        raise ValueError(f"invalid month index: {month}")
    entries = []
    for number, line in enumerate(text[len(header) :].splitlines(), 7):
        marker = re.search(r"<!-- session:(\{.*\}) -->", line)
        try:
            if not marker:
                raise ValueError("missing metadata")
            row = Row(**json.loads(marker[1]))
            if month_of(row.stamp) != month:
                raise ValueError("incorrect month")
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{month} index line {number}: {exc}") from exc
        visible = re.fullmatch(
            r"\| [^|]+ \| \[([^]]+)\]\([^)]+\) \| ([^|]+) \| [^|]+ ",
            line[: marker.start()],
        )
        title, summary = visible.groups() if visible else ("", "")
        entry = Entry(row, html.unescape(title), html.unescape(summary))
        if not visible or format_entry(entry) != line + "\n":
            reason = f"{month} index line {number}: visible row and metadata disagree"
            if errors is None:
                raise ValueError(reason)
            # Enough identity survives to quarantine just this thread on read.
            errors[row.thread] = reason
        entries.append(entry)
    if not entries:
        raise ValueError(f"empty month index: {month}")
    return entries


def render_root(months: dict[str, list[Entry]], legacy: bool, intro: str = "") -> str:
    """Derive navigation from the monthly tables."""
    text = f"# 会话索引\n\n{ROOT}\n\n"
    if intro:
        text += intro.strip() + "\n\n"
    if legacy:
        text += f"[早期会话索引]({LEGACY})\n\n"
    text += "| 月份 | 正文 | 仅存摘要 | 最近更新 |\n| --- | ---: | ---: | --- |\n"
    for month, entries in sorted(months.items(), reverse=True):
        missing = sum(e.row.status == "summary-only" for e in entries)
        latest = max(e.row.stamp for e in entries)
        text += f"| [{month}]({month}/index.md) | {len(entries) - missing} | {missing} | {latest[2:4]}-{latest[4:6]} |\n"
    return text


class Archive:
    """Load lightweight indexes only. Read bodies just for candidate chains."""

    def __init__(self, root: Path, *, selecting: bool = False):
        self.errors = {}
        malformed = {}
        problems = malformed if selecting else None
        self.root = root
        self.months = {}
        self.flat = ""
        self.legacy = False
        self.intro = ""
        entries = []
        path = safe(root, "index.md")
        text = read(path) if path.exists() else ""
        dirs = []
        if root.exists():
            for item in root.iterdir():
                if MONTH.fullmatch(item.name) and any(safe(root, item.name).iterdir()):
                    dirs.append(item.name)
            dirs.sort(reverse=True)
        legacy_path = safe(root, LEGACY)
        if ROOT in text.splitlines():
            self.legacy = legacy_path.exists()
            if self.legacy:
                entries = parse_old(read(legacy_path), errors=problems)
            for month in dirs:
                catalog = parse_month(
                    month,
                    read(safe(root, month + "/index.md")),
                    errors=self.errors if selecting else None,
                )
                self.months[month] = catalog
                entries.extend(catalog)
            self.intro = (
                text.partition(ROOT)[2]
                .partition("| 月份 |")[0]
                .removesuffix(f"[早期会话索引]({LEGACY})\n\n")
                .strip()
            )
            if render_root(self.months, self.legacy, self.intro) != text:
                raise ValueError("session navigation and monthly indexes disagree")
        elif dirs or legacy_path.exists():
            raise ValueError("missing session navigation for existing history")
        elif not text and root.exists() and any(root.glob("[0-9]*.md")):
            raise ValueError("index missing for existing session logs")
        elif text:
            self.flat = text
            entries = parse_old(text, errors=problems)
        self.entries = sorted(entries, key=lambda e: e.row.order)
        self.latest = {}
        self.by_path = {}
        self.bad_legacy = dict(malformed.values())
        expected_order = 1
        for entry in self.entries:
            row = entry.row
            while expected_order in malformed:
                expected_order += 1
            if row.order != expected_order:
                raise ValueError("missing or duplicated session publication order")
            expected_order += 1
            if row.thread in self.bad_legacy:
                continue
            prev = self.latest.get(row.thread)
            if prev and prev.seq >= row.seq:
                self.errors[row.thread] = "checkpoint sequence is not increasing"
            if row.path in self.by_path:
                self.errors[row.thread] = self.errors[self.by_path[row.path].thread] = (
                    "duplicate checkpoint path"
                )
            self.latest[row.thread] = row
            self.by_path[row.path] = row

    def chain(self, latest: Row) -> list[dict]:
        """Return a validated full-first chain without falling back to stale work."""
        if latest.thread in self.errors:
            raise ValueError(self.errors[latest.thread])
        chain = []
        current = latest
        seen = set()
        while True:
            if current.status != "valid":
                raise ValueError(f"checkpoint is {current.status}")
            path = safe(self.root, current.path)
            text = read(path)
            prev, brief = checkpoint(current, text)
            seen.add(current.path)
            chain.append(
                dict(
                    path=str(path),
                    handoff=brief,
                    sha256=hashlib.sha256(text.encode()).hexdigest(),
                )
            )
            if current.mode == "full":
                return chain[::-1]
            if prev in seen:
                raise ValueError("checkpoint chain contains a cycle")
            prior = self.by_path.get(prev)
            if (
                not prior
                or prior.thread != latest.thread
                or prior.seq != current.seq - 1
                or prior.order >= current.order
            ):
                raise ValueError("missing, unrelated or noncontiguous predecessor")
            if len(chain) > MAX_DELTAS:
                raise ValueError("too many incremental checkpoints")
            current = prior


def checkpoint(row: Row, text: str) -> tuple[str, str | None]:
    """Return predecessor and compact handoff. Legacy documents require full reading."""
    if row.version == 1:
        lines = text.splitlines()
        if (
            len(lines) < 14
            or not all(line.strip() for line in lines[:10])
            or lines[10].strip()
            or lines[12].strip()
            or lines[13] != "# Summary"
            or tuple(line for line in lines[13:] if line in OLD_HEADINGS)
            != OLD_HEADINGS
        ):
            raise ValueError("invalid legacy checkpoint")
        match = OLD_MARKER.fullmatch(lines[11])
        if not match or match.groups()[:3] != (row.thread, str(row.seq), row.mode):
            raise ValueError("index and marker disagree")
        if legacy_status("\n".join(lines[:20])) != "valid":
            raise ValueError("explicitly invalid legacy checkpoint")
        return match[4], None
    marker, _, body = text.partition("\n")
    match = re.fullmatch(r"<!-- checkpoint:(\{.*\}) -->", marker)
    if not match:
        raise ValueError("missing checkpoint metadata")
    fields = json.loads(match[1])
    if not isinstance(fields, dict):
        raise ValueError("invalid checkpoint metadata")
    previous = fields.pop("previous", None)
    digest = fields.pop("sha256", None)
    if (
        fields != asdict(row)
        or not isinstance(previous, str)
        or not previous
        or hashlib.sha256(body.encode()).hexdigest() != digest
    ):
        raise ValueError("checkpoint metadata or body is inconsistent")
    return previous, body.partition(DETAILS)[0].strip()
