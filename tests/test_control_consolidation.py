"""Regression tests for D6 control/ consolidation and BRIEF.md Markdown typography."""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from shiftboss import brief, config, decisions, dispatch, doorbell, inbox, state, worker_runtime
from shiftboss.hooks import agy, codex_stop, context_refresh


class BriefMarkdownAndDecisionTypographyTests(unittest.TestCase):
    def test_recommend_suffix_is_not_duplicated_when_option_already_marks_it(self) -> None:
        lines = decisions.summary_lines([
            {
                "id": "D9",
                "asked": "2026-12-09T12:40:00",
                "question": "选择方案",
                "options": ["方案甲（推荐）", "方案乙"],
                "recommend": 1,
                "line": "demo-line",
            }
        ])
        self.assertEqual(len(lines), 1)
        self.assertIn("1) 方案甲（推荐）；2) 方案乙", lines[0])
        self.assertNotIn("（推荐）（推荐）", lines[0])

    def test_format_brief_markdown_separates_sections_and_expands_decision_options(self) -> None:
        raw = "\n".join([
            "【时间】2026-12-09 13:05",
            "【该你处理】：无",
            "【当前阶段】阶段标题",
            "- 重心｜测试",
            "【待你定】1",
            "- D9｜12-09 12:40｜选择方案｜1) 方案甲（推荐）；2) 方案乙｜关联 demo-line",
            "【待你补充】：无",
            "【门铃】",
            "- 监听｜在｜固定心跳 13:55",
            "【机器】",
            "- 负载｜0.5／0.4／0.3（20 核）",
        ])
        md = brief.format_brief_markdown(raw)
        # Blank lines before every non-initial 【...】 block prevent CommonMark lazy-list swallowing
        self.assertIn("【时间】2026-12-09 13:05\n\n【该你处理】：无\n\n【当前阶段】阶段标题\n- 重心｜测试\n\n【待你定】1\n", md)
        self.assertIn("- **D9**｜12-09 12:40｜选择方案｜关联 demo-line\n  - 1) 方案甲（推荐）\n  - 2) 方案乙\n\n【待你补充】：无", md)
        self.assertIn("- 监听｜在｜固定心跳 13:55\n\n【机器】\n- 负载｜", md)


class ControlConsolidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.control = self.root / "control"
        self.control.mkdir()
        self.bare = self.root / "hub.git"

    def test_hook_state_dirs_default_under_control_hooks_and_install_omits_agents_state_dir(self) -> None:
        with patch.object(config, "control_dir", return_value=self.control), \
             patch.object(inbox, "origin_git_dir", return_value=self.bare):
            self.assertEqual(agy.default_state_dir(self.repo), self.control / "hooks" / "agy")
            self.assertEqual(codex_stop.default_state_dir(self.repo), self.control / "hooks" / "codex")
        hooks_json = self.root / ".agents" / "hooks.json"
        self.assertTrue(agy.install(self.repo, hooks_json))
        installed = json.loads(hooks_json.read_text(encoding="utf-8"))
        cmd = installed[agy.HOOK_NAME]["PostInvocation"][0]["command"]
        self.assertNotIn("--state-dir", cmd)

    def test_context_refresh_writes_control_context_md_for_codex_agy_and_manual_cli(self) -> None:
        state.write_state(self.control / "dispatcher.json", {"session": "owner"})
        (self.repo / "AGENTS.md").write_text("Rule A\n", encoding="utf-8")
        (self.repo / "README.md").write_text("Project B\n", encoding="utf-8")
        (self.repo / "shiftboss").mkdir()
        (self.repo / "shiftboss" / "README.md").write_text(
            "\n".join(f"### {sec} 节\n正文 {sec}" for sec in context_refresh.WORKFLOW_SECTIONS) + "\n",
            encoding="utf-8",
        )
        with patch.object(config, "control_dir", return_value=self.control), \
             patch.object(inbox, "origin_git_dir", return_value=self.bare):
            resp = context_refresh.refresh(
                self.repo,
                {"hook_event_name": "SessionStart", "source": "compact", "session_id": "owner", "cwd": str(self.repo)},
            )
            self.assertIsNotNone(resp)
            ctx_file = self.control / context_refresh.CONTEXT_NAME
            self.assertTrue(ctx_file.is_file())
            self.assertIn("Project B", ctx_file.read_text(encoding="utf-8"))
            self.assertEqual(state.read_state(self.control / "context-refresh.json")["contextFile"], str(ctx_file))

            # Agy context refresh also writes CONTEXT.md
            (self.repo / "README.md").write_text("Project C\n", encoding="utf-8")
            agy_resp = agy._emit_context_refresh(self.repo, "owner", "PreInvocation")
            self.assertIn("Project C", agy_resp["injectSteps"][0]["systemMessage"]["systemMessage"])
            self.assertIn("Project C", ctx_file.read_text(encoding="utf-8"))

            # Manual --write-only mode works without any hook payload
            (self.repo / "README.md").write_text("Project D\n", encoding="utf-8")
            self.assertEqual(context_refresh.main(["--repo", str(self.repo), "--write-only"]), 0)
            self.assertIn("Project D", ctx_file.read_text(encoding="utf-8"))

    def test_write_status_writes_to_control_status_md_without_creating_repo_out(self) -> None:
        with patch.object(config, "control_dir", return_value=self.control), \
             patch.object(inbox, "status_rows", return_value=([], {}, [], [])), \
             patch.object(inbox, "_git", return_value="abc1234"), \
             patch.object(inbox, "stalled_lines", return_value=[]), \
             patch.object(inbox, "unattended_warning", return_value=[]), \
             patch.object(inbox, "capacity_text", return_value=("配额 0/2", 0, 2)), \
             patch.object(dispatch, "sandbox_warnings", return_value=[]):
            rendered = inbox.write_status(self.repo, self.bare)
        self.assertTrue((self.control / "STATUS.md").is_file())
        self.assertEqual((self.control / "STATUS.md").read_text(encoding="utf-8"), rendered)
        self.assertFalse((self.repo / "out" / "STATUS.md").exists())

    def test_worker_runtime_records_lifecycle_and_enables_crash_detection_and_launch_output(self) -> None:
        copy_dir = self.root / "codex1"
        copy_dir.mkdir()
        rc = worker_runtime.main([
            "--control", str(self.control),
            "--copy", "codex1",
            "--copy-path", str(copy_dir),
            "--task", "demo-task",
            "--executor", "codex",
            "--",
            sys.executable, "-B", "-c", "import sys; raise SystemExit(7)",
        ])
        self.assertEqual(rc, 7)
        recorded = worker_runtime.read_worker_state(self.control, copy_dir)
        self.assertEqual(recorded["status"], "exited")
        self.assertEqual(recorded["returncode"], 7)
        self.assertIsNotNone(worker_runtime.recent_exit_failure(self.control, copy_dir, recorded["started_at"]))

        with patch.object(config, "control_dir", return_value=self.control), \
             patch.object(dispatch, "origin_bare", return_value=self.bare), \
             patch.object(dispatch, "REPO", self.repo), \
             patch("shutil.which", return_value=None):
            saved = dispatch.launch_output("demo-task", 1, copy_win=str(copy_dir))
            self.assertIsNotNone(saved)
            self.assertIn("returncode=7", saved.read_text(encoding="utf-8"))

            entry = {
                "session_id": "sid-1",
                "copy": str(copy_dir),
                "executor": "codex",
                "dispatched_at": recorded["started_at"],
            }
            with patch.object(inbox, "session_failed_at", return_value=None), \
                 patch.object(inbox, "session_parked_at", return_value=None), \
                 patch.object(inbox, "last_push", return_value=None):
                self.assertEqual(inbox.session_state("demo-task", {}, entry, self.bare), "执行中断")

    def test_doorbell_records_structured_bell_state_and_detects_unread_events(self) -> None:
        bell_file = self.control / "bell.log"
        bell_file.write_text("2026-12-09T05:00:00Z codex/line-a\n", encoding="utf-8")
        doorbell.write_mark(bell_file, 0)
        self.assertEqual(doorbell.unread_events(bell_file), ["2026-12-09T05:00:00Z codex/line-a"])

        with ExitStack() as stack:
            for name in ("ring_ripe_todos", "say_stalled", "say_puzzles", "ring_idle_audit"):
                stack.enter_context(patch.object(doorbell, name))
            self.assertEqual(doorbell.watch(bell_file, 0, bell_file, once=True, ignore_green=True), 0)

        bell_state = json.loads((self.control / doorbell.BELL_STATE_NAME).read_text(encoding="utf-8"))
        self.assertEqual(bell_state["status"], "idle")
        self.assertIn("2026-12-09T05:00:00Z codex/line-a", bell_state["last_ring"]["events"])
        self.assertEqual(doorbell.unread_events(bell_file), [])


if __name__ == "__main__":
    unittest.main()
