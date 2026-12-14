"""Integration tests for independently installed monthly archiving and restoration."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2]
SAVE = SKILLS / "session-log/scripts/create_session_log.py"
LOAD = SKILLS / "resume-session/scripts/select_session_logs.py"
MOVE = SAVE.with_name("migrate_sessions.py")
FULL = """# Build [offline] | parser

模拟测试不能作为后续上线依据。

## 约束与进度

离线运行，仅用标准库。尚未决定是否允许重复编号。

## 下一步

确认去重规则。

<!-- session:details -->
## 详细依据

Optional evidence that should stay on disk.
"""
DELTA = """# Parser changes
已允许重复编号。
## 下一步
补测并运行测试。
"""
OLD = """# 开发会话索引

有历史说明。

| Thread ID | Save Seq | Mode | Timestamp | Slug | Path | Summary |
| --- | ---: | --- | --- | --- | --- | --- |
| `sample` | 1 | full | `261231-235959` | `one` | [one](261231-235959-one.md) | 模拟测试不能作为后续上线依据。 |
"""
LOG = (
    "Line.\n" * 10
    + """
session: thread_id=sample save_seq=1 mode=full previous=none

# Summary
## Goal
## Context
## Key Decisions
## Work Performed
## Files Changed
## Validation
## Open Questions / Next Steps
[Help](../README.md#here)
"""
)


class MonthlyTest(unittest.TestCase):
    """Run all file mutations in independent disposable projects."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name)
        self.root = self.project / "docs/sessions"

    def cli(self, script, *args, body=None, fail=False):
        result = subprocess.run(
            [sys.executable, str(script), *args],
            cwd=self.project,
            env={
                **os.environ,
                "CODEX_THREAD_ID": "sample",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            input=body,
            capture_output=True,
            text=True,
        )
        if fail:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return (
            json.loads(result.stdout)
            if result.stdout.startswith("{")
            else result.stdout
        )

    def save(self, body=FULL, when="261231-235959", *, state=None, fail=False):
        state = state or self.cli(SAVE, "--inspect")
        return self.cli(
            SAVE,
            "--slug",
            "offline-parser-test",
            "--timestamp",
            when,
            "--mode",
            state["recommended_mode"],
            "--expected-fingerprint",
            state["fingerprint"],
            "--expected-previous",
            state["previous"],
            "--json",
            body=body,
            fail=fail,
        )

    def legacy(self):
        self.root.mkdir(parents=True)
        (self.root / "index.md").write_text(OLD)
        path = self.root / "261231-235959-one.md"
        path.write_text(LOG)
        return path

    def test_protocol_copies_are_identical(self):
        self.assertEqual(
            SAVE.with_name("session_archive.py").read_bytes(),
            LOAD.with_name("session_archive.py").read_bytes(),
        )

    def test_new_year_rotation_and_context(self):
        self.assertFalse(self.cli(SAVE, "--inspect")["chain_valid"])
        self.assertFalse(self.root.exists())
        anchor = self.save()
        second = self.save(DELTA, "270101-000000")
        third = self.save(DELTA, "270201-120000")
        state = self.cli(LOAD, "--count", "1")["threads"][0]
        self.assertEqual(
            state["chain_paths"], [e["path"] for e in (anchor, second, third)]
        )
        self.assertIn("仅用标准库", state["handoffs"][0])
        self.assertNotIn("Optional evidence", str(state))
        self.assertIn("Optional evidence", Path(anchor["path"]).read_text())
        self.assertIn("已允许重复编号", state["handoffs"][1])
        for e in [anchor, second]:
            self.assertIn("../" + e["relative_path"], state["handoffs"][2])
        self.assertEqual(self.save(FULL, "270203-000000")["mode"], "full")
        self.assertEqual(len(self.cli(LOAD)["threads"][0]["chain_paths"]), 1)

    def test_disappearing_or_edited_predecessor_rejects_delta(self):
        path = Path(self.save()["path"])
        state = self.cli(SAVE, "--inspect")
        path.write_text(path.read_text() + "changed")
        for _ in range(2):
            self.assertIn(
                "changed after inspection", self.save(DELTA, state=state, fail=True)
            )
            self.assertEqual(self.cli(LOAD)["selected_count"], 0)
            path.unlink(missing_ok=True)
        self.assertEqual(self.cli(SAVE, "--inspect")["next_save_seq"], 2)
        self.assertEqual(self.save()["mode"], "full")

    def test_bad_index_line_never_skips_a_sequence(self):
        self.legacy()
        index = self.root / "index.md"
        index.write_text(OLD.replace("| `sample", "! `sample"))
        self.assertIn(
            "invalid session index row", self.cli(SAVE, "--inspect", fail=True)
        )
        index.write_text(OLD)
        entry = self.save(DELTA, "270101-010101")
        index = Path(entry["month_index_path"])
        index.write_text(index.read_text().replace("| 01-01", "! 01-01"))
        self.cli(SAVE, "--inspect", fail=True)

    def test_broken_latest_does_not_fall_back(self):
        self.cli(SAVE, "--slug", "other", "--thread-id", "other", "--json", body=FULL)
        self.save()
        late = self.save(DELTA)
        Path(late["path"]).unlink()
        result = self.cli(LOAD)
        self.assertEqual([t["thread_id"] for t in result["threads"]], ["other"])
        self.assertEqual(result["skipped"][0]["thread_id"], "sample")

    def test_directory_and_index_symlinks(self):
        outside = self.project / "outside"
        outside.mkdir()
        for name in [
            "docs",
            "docs/sessions",
            "docs/sessions/2026-12",
            "docs/sessions/index.md",
        ]:
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(outside)
            self.cli(
                SAVE,
                "--slug",
                "test",
                "--timestamp",
                "261202-120000",
                body=FULL,
                fail=True,
            )
            self.assertFalse(list(outside.iterdir()))
            path.unlink()

    def test_migration_and_rollback(self):
        path = self.legacy()
        path.chmod(0o600)
        index = self.root / "index.md"
        old = (
            OLD
            + "| `gone` | 1 | full | `261231-235958` | `gone` | `old.md`（仅存摘要） | A historical summary. |\n"
        )
        index.write_text(old)
        plan = self.cli(MOVE)
        self.assertEqual(plan["summary_only"], 1)
        self.assertEqual(
            plan["needs_review"][path.name]["sha256"],
            hashlib.sha256(LOG.encode()).hexdigest(),
        )
        labels = self.project / "labels.json"
        labels.write_text(
            json.dumps(
                {
                    path.name: dict(
                        title="Parser",
                        summary="Offline test complete.",
                        sha256=hashlib.sha256(LOG.encode()).hexdigest(),
                    )
                }
            )
        )
        path.write_text(LOG + "new")
        self.cli(MOVE, "--labels", str(labels), "--apply", "backup", fail=True)
        self.assertTrue(path.exists())
        path.write_text(LOG)
        self.cli(MOVE, "--labels", str(labels), "--apply", "backup")
        self.assertTrue(self.cli(MOVE)["already_monthly"])
        self.assertIn(
            "A historical summary.", (self.root / "summary-only.md").read_text()
        )
        self.assertEqual(self.cli(LOAD)["selected_count"], 1)
        moved = self.root / "2026-12" / path.name
        self.assertEqual(moved.stat().st_mode & 0o777, 0o600)
        self.assertIn("../../README.md#here", moved.read_text())
        original = moved.read_text()
        moved.write_text(original + "change")
        self.cli(MOVE, "--rollback", "backup", fail=True)
        moved.write_text(original)
        self.cli(MOVE, "--rollback", "backup")
        self.assertEqual(index.read_text(), old)
        self.assertEqual(path.read_text(), LOG)
        self.assertFalse(moved.exists())

    def test_mixed_chain_then_migrate(self):
        path = self.legacy()
        self.save(DELTA, "270101-000001")
        self.assertTrue(path.exists())
        self.assertEqual((self.root / "legacy-index.md").read_text(), OLD)
        state = self.cli(LOAD)["threads"][0]
        self.assertIsNone(state["handoffs"][0])
        labels = self.cli(MOVE)["needs_review"]
        labels[path.name].update(title="Parser", summary="Offline test complete.")
        (self.project / "labels").write_text(json.dumps(labels))
        self.cli(MOVE, "--labels", "labels", "--apply", "backup")
        result = self.cli(LOAD)["threads"][0]
        self.assertIn("2026-12/" + path.name, result["handoffs"][1])
        self.assertEqual(result["latest_save_seq"], 2)

    def test_recover_after_hard_exit(self):
        entry = self.save()
        before = {p: p.read_bytes() for p in self.root.rglob("*.md")}
        code = """import sys,os
sys.path.insert(0,sys.argv[1])
from pathlib import Path
import create_session_log as writer
real_replace=os.replace
def stop(src,dest):
    if dest==Path.cwd()/'docs/sessions/index.md':
        os._exit(31)
    real_replace(src,dest)
os.replace=stop
writer.publish(workspace=Path.cwd(),thread_id='second',slug='another-save',timestamp='270101-000001',requested_mode='full',expected_previous='none',body=sys.stdin.read())
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code, str(SAVE.parent)],
            input=FULL,
            cwd=self.project,
            text=True,
        )
        self.assertEqual(proc.returncode, 31)
        self.assertIn("--recover", self.cli(LOAD, fail=True))
        self.cli(SAVE, "--recover")
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*.md")})
        self.assertEqual(self.cli(LOAD)["threads"][0]["latest_path"], entry["path"])

    def test_corrupt_row_with_identity_only_quarantines_one_thread(self):
        self.legacy()
        index = self.root / "index.md"
        index.write_text(OLD + "| `damaged` | bad row |\n")
        result = self.cli(LOAD)
        self.assertEqual(result["threads"][0]["thread_id"], "sample")
        self.assertEqual(result["skipped"][0]["thread_id"], "damaged")
        self.cli(SAVE, "--inspect", fail=True)
        index.write_text(OLD)
        self.save(DELTA, "270201-000001")
        other = self.cli(
            SAVE,
            "--thread-id",
            "other",
            "--slug",
            "another-thread",
            "--timestamp",
            "270201-000002",
            "--json",
            body=FULL,
        )
        catalog = Path(other["month_index_path"])
        catalog.write_text(catalog.read_text().replace("02-01 00:00:02", "broken time"))
        result = self.cli(LOAD)
        self.assertEqual(result["threads"][0]["thread_id"], "sample")
        self.assertEqual(result["skipped"][0]["thread_id"], "other")
        self.cli(SAVE, "--inspect", fail=True)

    def test_unavailable_incremental_body_is_not_a_full_anchor(self):
        self.cli(
            SAVE,
            "--mode",
            "incremental",
            "--slug",
            "no-predecessor",
            "--expected-previous",
            "none",
            body=DELTA,
            fail=True,
        )
        self.assertFalse(list(self.root.rglob("*.md")))

    def test_plain_restriction_is_not_invalidation(self):
        self.save(FULL)
        self.assertEqual(self.cli(LOAD)["selected_count"], 1)
        self.cli(SAVE, "--slug", "explicit-invalid", "--status", "invalid", body=FULL)
        self.assertEqual(self.cli(LOAD)["selected_count"], 0)
        self.assertEqual(self.cli(SAVE, "--inspect")["recommended_mode"], "full")

    def test_linked_summary_only(self):
        self.legacy()
        (self.root / "index.md").write_text(
            OLD
            + "| `lost` | 1 | full | `261231-235958` | `lost` | [lost](summary-only.md#261231-235958) | Original. |\n"
        )
        result = self.cli(LOAD)
        self.assertEqual(result["selected_count"], 1)
        self.assertIn("summary-only", result["skipped"][0]["reason"])

    def test_newly_created_month_has_no_hidden_state_after_failure(self):
        self.cli(
            SAVE,
            "--slug",
            "broken",
            "--timestamp",
            "260231-000001",
            body=FULL,
            fail=True,
        )
        self.assertFalse(self.root.exists())
        self.cli(
            SAVE,
            "--slug",
            "broken",
            body=FULL + "\n<!-- session:details -->\n",
            fail=True,
        )
        self.assertFalse(self.root.exists())
