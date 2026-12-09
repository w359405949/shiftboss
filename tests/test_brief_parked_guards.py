"""Brief guards for parked idle terminals and unowned 待议 tasks."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shiftboss import brief


class ParkedTaskGuards(unittest.TestCase):
    def render_brief(
        self,
        *,
        statuses,
        ledger=None,
        asks=(),
        needs=(),
        puzzles=(),
        reminders=(),
        dispatch_deps=(),
        delivery_status="停下",
    ) -> str:
        root = Path("/repo")
        books = {
            name: SimpleNamespace(name=name, meta=lambda: {}, delivery_text=lambda: f"执行状态：{delivery_status}")
            for name, *_ in statuses
        }
        output = StringIO()
        with ExitStack() as stack:
            def mock(target, **kwargs):
                return stack.enter_context(patch(target, **kwargs))

            mock("shiftboss.brief.project_root", return_value=root)
            mock("shiftboss.brief.inbox.origin_git_dir", return_value=Path("/remote"))
            mock("shiftboss.brief.inbox.status_rows", return_value=(statuses, ledger or {}, [], []))
            mock("shiftboss.taskbook.Taskbook.find", side_effect=lambda repo, name: books.get(name))
            mock(
                "shiftboss.taskbook.unmet_dependencies",
                side_effect=lambda repo, book, key: list(dispatch_deps) if key == "派发前置" else [],
            )
            mock("shiftboss.taskbook.execution_status", return_value=delivery_status)
            mock("shiftboss.todo.load", return_value=list(reminders))
            mock(
                "shiftboss.brief.decisions.pending",
                side_effect=lambda repo, kind="ask": list(
                    {"ask": asks, "need": needs, "puzzle": puzzles}[kind]
                ),
            )
            mock("shiftboss.brief.branch_merged", return_value=True)
            mock("shiftboss.delivery_progress.summary", return_value=[])
            mock("shiftboss.dispatch.read_quota", return_value=20)
            mock("shiftboss.automerge.awaiting", return_value={})
            mock("shiftboss.automerge.unreviewed", return_value=[])
            mock("shiftboss.idle_audit.pending", return_value=None)
            for name in [
                "phase_lines",
                "mistake_lines",
                "verify_lines",
                "stale_lanes",
                "draining_lanes",
                "ratchet_lines",
                "bell_lines",
                "recovery_lines",
                "machine_lines",
                "docs_drift",
            ]:
                mock("shiftboss.brief." + name, return_value=[])
            mock("shiftboss.brief.switch", return_value="开")
            mock("shiftboss.brief.mark_lanes", side_effect=lambda lines, repo: lines)
            for name in ["page_lines", "periodic_lines", "slowest_lines"]:
                mock("shiftboss.patrol." + name, return_value=[])
            with redirect_stdout(output):
                self.assertEqual(brief.main([]), 0)
        return output.getvalue()

    def action_line(self, text: str) -> str:
        return next(line for line in text.splitlines() if line.startswith("【该你处理】"))

    def test_blocked_task_with_open_terminal_flags_idle_parked_until_closed(self) -> None:
        identity = {"pid": 300, "created": 100.0}
        ledger = {"parked-line": {"copy": "/copy-1", "processes": [identity]}}
        statuses = [("parked-line", "待议", "/copy-1", "停着", "已合并", "")]
        reminders = [{"id": "T1", "line": "parked-line", "when": "at:9999999999", "text": "Wait"}]
        with patch("shiftboss.dispatch.process_identities", return_value=[identity]):
            actions = self.action_line(self.render_brief(statuses=statuses, ledger=ledger, reminders=reminders))
        self.assertIn("空转终端待关 parked-line", actions)
        self.assertNotIn("待议无触发源", actions)

        ledger_closed = {"parked-line": {"copy": "/copy-1", "processes": [identity], "closed": True}}
        with patch("shiftboss.dispatch.process_identities", return_value=[identity]):
            actions = self.action_line(self.render_brief(statuses=statuses, ledger=ledger_closed, reminders=reminders))
        self.assertEqual(actions, "【该你处理】：无")

    def test_review_task_with_open_terminal_is_not_flagged_as_idle_parked(self) -> None:
        identity = {"pid": 301, "created": 100.0}
        ledger = {"review-line": {"copy": "/copy-2", "processes": [identity]}}
        statuses = [("review-line", "在办", "/copy-2", "停着", "可核对（停下）", "")]
        with patch("shiftboss.dispatch.process_identities", return_value=[identity]):
            actions = self.action_line(self.render_brief(statuses=statuses, ledger=ledger))
        self.assertIn("待核对 1", actions)
        self.assertNotIn("空转终端待关", actions)

    def test_pending_without_wakeup_source_flags_orphan_pending(self) -> None:
        statuses = [("lonely-line", "待议", "—", "停着", "已合并", "")]
        actions = self.action_line(self.render_brief(statuses=statuses))
        self.assertIn("待议无触发源 lonely-line", actions)

    def test_pending_section_always_renders_in_brief(self) -> None:
        empty = self.render_brief(statuses=[])
        self.assertIn("【待议】：无", empty)

        statuses = [("owned-line", "待议", "—", "停着", "已合并", "")]
        reminders = [{"id": "T9", "line": "owned-line", "when": "at:9999999999", "text": "Follow"}]
        text = self.render_brief(statuses=statuses, reminders=reminders)
        self.assertIn("【待议】1", text)
        self.assertIn("- owned-line｜待议｜触发源：待办 T9", text)
        self.assertLess(text.index("【待议】1"), text.index("【在跑】"))

    def test_any_structured_wakeup_source_clears_orphan_pending(self) -> None:
        statuses = [("owned-line", "待定夺", "—", "停着", "已合并", "")]
        cases = [
            ("ask", {"asks": [{"id": "D1", "line": "owned-line", "asked": "2026-11-26T11:00:00", "question": "Decide"}]}),
            ("need", {"needs": [{"id": "E1", "line": "owned-line", "asked": "2026-11-26T11:00:00", "question": "Info"}]}),
            ("puzzle", {"puzzles": [{"id": "Q1", "line": "other,owned-line", "asked": "2026-11-26T11:00:00", "question": "Why"}]}),
            ("dispatch_dep", {"dispatch_deps": ["prereq-line"]}),
            ("todo_line", {"reminders": [{"id": "T9", "line": "other,owned-line", "when": "at:9999999999", "text": "Follow"}]}),
        ]
        for label, kwargs in cases:
            with self.subTest(source=label):
                actions = self.action_line(self.render_brief(statuses=statuses, **kwargs))
                self.assertNotIn("待议无触发源", actions)

    def test_actionable_signature_keeps_defaults_backward_compatible(self) -> None:
        self.assertEqual(brief.actionable([], [], [], [], [], [], []), [])
        self.assertEqual(
            brief.actionable([], [], [], [], [], [], [], idle_parked=["a"], orphan_pending=["b"]),
            ["空转终端待关 a", "待议无触发源 b"],
        )

    def test_actionable_flags_zero_running_with_unfixed_reds_and_stale_phase(self) -> None:
        patrol_lines = [
            "- 页面红 5｜无人负责｜a、b、c、d、e",
            "- 页面红 3｜已分诊，未修复｜triage-x｜f、g、h",
        ]
        idle_items = brief.actionable(
            [], [], [], [], [], [], patrol_lines,
            running_count=0,
            phase_stale="阶段文档 PHASE.md 落后于源码合入，待更新",
        )
        self.assertTrue(any("在跑为 0 且仍有待修红（无主页 5／已分诊未修 3）" in item for item in idle_items))
        self.assertIn("阶段文档 PHASE.md 落后于源码合入，待更新", idle_items)

        active_items = brief.actionable(
            [], [], [], [], [], [], patrol_lines,
            running_count=2,
            phase_stale=None,
        )
        self.assertFalse(any("在跑为 0" in item for item in active_items))

    def test_stale_phase_reason_detects_lagging_timestamp(self) -> None:
        from shiftboss import phase as phase_mod
        stale = phase_mod.Phase(
            path=Path("/tmp/PHASE.md"),
            status="active",
            text="# 阶段\n重心：测试\n更新时间：2026-11-26 10:00\n",
        )
        fresh = phase_mod.Phase(
            path=Path("/tmp/PHASE.md"),
            status="active",
            text="# 阶段\n重心：测试\n更新时间：2026-11-27 15:00\n",
        )
        from datetime import datetime
        latest_code_ts = int(datetime(2026, 11, 27, 14, 58).timestamp())
        with patch("shiftboss.delivery_progress.snapshot", return_value={"last_code_time": latest_code_ts}):
            self.assertIn("待更新", brief.stale_phase_reason(Path("/tmp/hub.git"), stale) or "")
            self.assertIsNone(brief.stale_phase_reason(Path("/tmp/hub.git"), fresh))

    def test_brief_writes_control_fallback_file_and_tolerates_broken_pipe(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            control = Path(tmp) / "control"
            control.mkdir()
            with patch("shiftboss.config.control_dir", return_value=control):
                rendered = self.render_brief(statuses=[])
                fallback = (control / brief.BRIEF_NAME).read_text(encoding="utf-8")
                self.assertEqual(fallback, brief.format_brief_markdown(rendered))
                self.assertIn("【时间】", fallback)
                self.assertIn("\n\n【该你处理】", fallback)
                with patch("builtins.print", side_effect=BrokenPipeError):
                    self.render_brief(statuses=[])
                self.assertTrue((control / brief.BRIEF_NAME).is_file())


if __name__ == "__main__":
    unittest.main()
