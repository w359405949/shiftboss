"""Retirement affects the live queue, preserving raw verification evidence."""
import json
import os
from datetime import datetime
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from shiftboss import brief, patrol, verify
from shiftboss.state import write_state


class FailureQueue(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.before = self.commit("old source", 1)
        self.fix = self.commit("merged repair", 2)
        self.name = "example"
        self.meta = self.repo / "shiftboss/plans/archive/example/meta.json"
        self.meta.parent.mkdir(parents=True)
        self.meta.write_text(json.dumps({"调度状态": f"已归档（合并 {self.fix}）", "子类型": "repair"}))
        self.git("add", ".")
        self.archive = self.commit("archive repair", 3)
        self.new = self.commit("later source", 4)
        self.control = self.repo / "control"
        self.control.mkdir()
        patcher = patch("shiftboss.config.control_dir", return_value=self.control)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.route = "/?view=route"
        self.page = {"first": "2026-11-01T12:00:00", "last": "2026-11-03T12:00:00",
                     "commit": self.fix, "log": "original.log", "reasons": ["layout: bad"]}
        self.claim = {"taskbook": self.name, "first": self.page["first"]}
        self.ticket = "old-ticket"

    def git(self, *args, day=1):
        date = f"2026-11-{day:02}T12:00:00"
        env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                                        "-C", str(self.repo), *args], text=True, env=env).strip()

    def commit(self, text, day):
        self.git("commit", "-q", "--allow-empty", "-m", text, day=day)
        return self.git("rev-parse", "HEAD")

    def page_status(self, **changes):
        return patrol.red_state(self.repo, dict(self.page, **changes), self.claim, route=self.route)

    def test_page_old_report_retires_and_new_result_returns_unowned(self):
        self.assertEqual(self.page_status(), ("修复已归档", self.name))
        self.assertEqual(self.page_status(commit=self.before, last="2026-11-04T12:00:00"),
                         ("修复已归档", self.name))
        self.assertEqual(self.page_status(commit=self.new, last="2026-11-04T12:00:00"), ("无人负责", ""))
        self.assertEqual(self.page_status(last="2026-11-04T12:00:00"), ("无人负责", ""))

    def test_cutover_retires_previous_archived_repairs_without_deleting_page_history(self):
        write_state(self.control / "retired-failures.json",
                    {"before": datetime.fromisoformat("2026-11-04T13:00:00").timestamp()})
        directory = patrol.state_dir(self.repo)
        directory.mkdir()
        snapshot = {"red": {self.route: dict(self.page, last="2026-11-04T12:00:00")}}
        write_state(directory / "state.json", snapshot)
        write_state(directory / "claims.json", {self.route: self.claim})
        self.assertEqual(len(patrol.page_lines(self.repo)), 1)
        self.assertIn("修复已归档", patrol.page_lines(self.repo, detail=True)[-1])
        self.assertEqual(json.loads((directory / "state.json").read_text()), snapshot)
        self.assertEqual(self.page_status(last="2026-11-05T12:00:00"), ("无人负责", ""))

    def test_triage_and_unmerged_archive_do_not_retire_failures(self):
        for subtype, merge, expected in (
            ("triage", f"合并 {self.fix}", ("已分诊，未修复", self.name)),
            ("repair", "未合入，分支 codex/example 保留", ("无人负责", "")),
        ):
            with self.subTest(subtype=subtype):
                self.meta.write_text(json.dumps({"调度状态": f"已归档（{merge}）", "子类型": subtype}))
                self.git("add", ".")
                self.commit("update metadata", 5)
                self.assertEqual(self.page_status(), expected)

    def test_new_page_red_can_be_claimed_by_an_active_reason_rule(self):
        owner = self.repo / "shiftboss/plans/ongoing/meta.json"
        owner.parent.mkdir()
        owner.write_text(json.dumps({"调度状态": "在办"}))
        self.git("add", ".")
        self.commit("new repair line", 5)
        patrol.state_dir(self.repo).mkdir()
        write_state(patrol.state_dir(self.repo) / "claim-rules.json", {"layout": {"taskbook": "ongoing"}})
        self.assertEqual(self.page_status(last="2026-11-04T12:00:00"), ("已认领", "ongoing"))

    def test_late_archive_does_not_require_its_unrelated_main_tip_in_the_result(self):
        self.git("branch", "codex/example", self.fix)
        self.meta.write_text(json.dumps({"调度状态": f"已归档（合并 {self.new}）",
                                         "分支": "codex/example"}))
        self.git("add", ".")
        self.commit("record main tip at archive", 5)
        self.assertEqual(self.page_status(last="2026-11-06T12:00:00"), ("无人负责", ""))

    def test_tool_gate_uses_actual_result_not_workflow_carry(self):
        directory = verify.state_dir(self.repo)
        runs = directory / "runs"
        runs.mkdir(parents=True)
        write_state(directory / "claims.json", {self.ticket: {"taskbook": self.name}})

        def write_report(ref, day, carried_from=None):
            report = {"source_commit": ref, "finished": datetime.fromisoformat(f"2026-11-{day:02}T12:00:00").timestamp(),
                      "delta": 0, "failures": [{"ticket": self.ticket, "id": "test:case"}]}
            if carried_from:
                report["carried_from"] = carried_from
            write_state(runs / f"{ref}.json", report)

        write_report(self.fix, 2)
        write_report(self.archive, 3, carried_from=self.fix)
        write_report(self.new, 4, carried_from=self.archive)
        write_state(directory / "index.json", {"schema": verify.SCHEMA, "last": self.new})
        with patch.object(brief.inbox, "origin_git_dir", return_value=self.repo):
            lines = brief.verify_lines(self.repo)
            self.assertTrue(any("红 1 条" in line for line in lines))
            self.assertEqual(brief.actionable([], [], [], [], [], lines, []), [])
            write_report(self.new, 4)
            lines = brief.verify_lines(self.repo)
            self.assertIn(f"- 工具闸红｜test:case｜无人负责｜{self.ticket}", lines)
            self.assertEqual(brief.actionable([], [], [], [], [], lines, []), ["工具闸红无主 1"])


if __name__ == "__main__":
    unittest.main()
