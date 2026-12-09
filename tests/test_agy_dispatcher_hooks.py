"""Unit tests for Antigravity CLI (`agy`) dispatcher infrastructure."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiftboss import doorbell, state
from shiftboss.hooks import agy, auto_recover


class AgyDispatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "MMEditor"
        self.repo.mkdir()
        self.control = self.root / "control"
        self.control.mkdir()
        self.state_dir = self.root / ".agents"

    def _patch_control(self):
        return (
            mock.patch("shiftboss.inbox.origin_git_dir", return_value=self.root / "hub.git"),
            mock.patch("shiftboss.config.control_dir", return_value=self.control),
            mock.patch("shiftboss.paths.project_root", return_value=self.repo),
        )

    def test_current_session_id_and_require_dispatcher_recognize_agy(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3:
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy-owner"}, clear=True):
                self.assertEqual(state.current_session_id(), "agy-owner")
                state.require_dispatcher()
            with mock.patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy-other"}, clear=True):
                with self.assertRaises(SystemExit) as ctx:
                    state.require_dispatcher()
                self.assertIn("agy-owner", str(ctx.exception))

    def test_rearm_command_prefers_once_for_agy(self) -> None:
        cmd = doorbell.rearm_command({"ANTIGRAVITY_CONVERSATION_ID": "conv-1"})
        self.assertIn("shiftboss bell --once --ignore-green --heartbeat-minutes 50", cmd)
        self.assertIn("WaitMsBeforeAsync=500", cmd)

    def test_watched_path_uses_process_cwd_origin_when_no_path_flag(self) -> None:
        fake_proc = mock.Mock()
        fake_proc.cmdline.return_value = ["python", "-m", "shiftboss.doorbell", "--once"]
        fake_proc.cwd.return_value = str(self.repo)
        other_bell = self.root / "tmp-test" / "bell.log"
        prod_origin = self.root / "prod-hub.git"
        prod_bell = self.root / "prod-control" / "bell.log"
        with mock.patch("shiftboss.paths.origin_path", return_value=prod_origin), \
             mock.patch.object(doorbell, "bell_path", return_value=prod_bell):
            resolved = doorbell.watched_path(fake_proc, other_bell)
        self.assertEqual(resolved, prod_bell)
        self.assertNotEqual(resolved, other_bell)

    def test_codex_worker_strips_agy_dispatcher_env(self) -> None:
        from shiftboss.workers import codex
        captured = {}

        def fake_run(argv, env=None):
            captured["env"] = dict(env or {})
            return subprocess.CompletedProcess(argv, 0)

        with mock.patch.object(codex, "resolve_codex", return_value=Path("/bin/codex")), \
             mock.patch.object(codex.subprocess, "run", side_effect=fake_run), \
             mock.patch.dict(
                 os.environ,
                 {
                     "ANTIGRAVITY_CONVERSATION_ID": "conv-1",
                     "ANTIGRAVITY_AGENT": "1",
                     "ANTIGRAVITY_TRAJECTORY_ID": "traj-1",
                     "CODEX_THREAD_ID": "thread-1",
                 },
                 clear=False,
             ):
            rc = codex.main(["--home", str(self.root / "codex-home"), "status"])
        self.assertEqual(rc, 0)
        self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", captured["env"])
        self.assertNotIn("ANTIGRAVITY_AGENT", captured["env"])
        self.assertNotIn("ANTIGRAVITY_TRAJECTORY_ID", captured["env"])
        self.assertNotIn("CODEX_THREAD_ID", captured["env"])

    def test_pre_invocation_claims_owner_and_does_not_steal_on_stale_wakeup(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3, \
             mock.patch.object(auto_recover, "launch") as launch_mock, \
             mock.patch("shiftboss.hooks.context_refresh.build", return_value=("CTX", {"documents": [], "omitted": [], "errors": []})):
            # 1. Session A receives user prompt -> claims authority and injects fresh context on first claim
            resp = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-A",
                    "cwd": str(self.root),
                    "lastUserInput": "开始派活",
                    "initialNumSteps": 1,
                },
            )
            self.assertEqual(resp, {"injectSteps": [{"systemMessage": {"systemMessage": "CTX"}}]})
            self.assertEqual(
                state.read_state(self.control / state.DISPATCHER_NAME)["session"],
                "agy-A",
            )
            self.assertEqual(state.read_state(self.control / "context-refresh.json")["event"], "PreInvocation")
            launch_mock.assert_called_once()
            self.assertEqual(launch_mock.call_args.kwargs["session_env"], agy.SESSION_ENV)

            # 1b. Same owner subsequent turn returns {} without re-injecting full context
            follow = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-A",
                    "cwd": str(self.root),
                    "lastUserInput": "继续",
                    "initialNumSteps": 5,
                },
            )
            self.assertEqual(follow, {})

            # 2. Session B receives a user prompt -> takes over authority and gets fresh context
            takeover = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-B",
                    "cwd": str(self.repo),
                    "lastUserInput": "换我接手",
                    "initialNumSteps": 1,
                },
            )
            self.assertEqual(takeover, {"injectSteps": [{"systemMessage": {"systemMessage": "CTX"}}]})
            self.assertEqual(
                state.read_state(self.control / state.DISPATCHER_NAME)["session"],
                "agy-B",
            )

            # 3. Session A wakes up with its last seen lastUserInput/initialNumSteps -> must NOT steal or inject
            stale_resp = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-A",
                    "cwd": str(self.root),
                    "lastUserInput": "继续",
                    "initialNumSteps": 5,
                },
            )
            self.assertEqual(stale_resp, {})
            self.assertEqual(
                state.read_state(self.control / state.DISPATCHER_NAME)["session"],
                "agy-B",
            )

            # 4. Foreign worker copy directory never claims authority
            foreign = self.root / "codex1"
            foreign.mkdir()
            foreign_resp = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-worker",
                    "cwd": str(foreign),
                    "lastUserInput": "干活",
                    "initialNumSteps": 1,
                },
            )
            self.assertEqual(foreign_resp, {})
            self.assertEqual(
                state.read_state(self.control / state.DISPATCHER_NAME)["session"],
                "agy-B",
            )

    def test_session_start_injects_context_only_for_owner(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3, \
             mock.patch.object(auto_recover, "launch") as launch_mock, \
             mock.patch("shiftboss.hooks.context_refresh.build", return_value=("CTX", {"documents": [], "omitted": [], "errors": []})):
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})

            denied = agy.handle_session_start(
                self.repo,
                {"hookEventName": "SessionStart", "conversationId": "agy-other", "cwd": str(self.root)},
            )
            self.assertEqual(denied, {})
            launch_mock.assert_not_called()

            allowed = agy.handle_session_start(
                self.repo,
                {"hookEventName": "SessionStart", "conversationId": "agy-owner", "cwd": str(self.root)},
            )
            self.assertEqual(
                allowed,
                {"injectSteps": [{"systemMessage": {"systemMessage": "CTX"}}]},
            )
            launch_mock.assert_called_once()
            refresh_record = state.read_state(self.control / "context-refresh.json")
            self.assertEqual(refresh_record["host"], "agy")
            self.assertEqual(refresh_record["session"], "agy-owner")

    def test_pre_tool_use_guards_for_run_command(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3:
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})

            def check(args: dict, cwd: Path | None = None) -> dict:
                return agy.handle_pre_tool_use(
                    self.repo,
                    {
                        "hookEventName": "PreToolUse",
                        "conversationId": "agy-owner",
                        "cwd": str(cwd or self.repo),
                        "toolCall": {"name": "run_command", "args": args},
                    },
                )

            # Good agy bell (bare and project-local .venv/bin/shiftboss / python -m)
            self.assertEqual(
                check({
                    "CommandLine": "cd /home/w/MMEditor/MMEditor && shiftboss bell --once --ignore-green --heartbeat-minutes 50",
                    "WaitMsBeforeAsync": 500,
                })["decision"],
                "allow",
            )
            self.assertEqual(
                check({
                    "CommandLine": "cd /home/w/AIMT/AIMT && /home/w/AIMT/.venv/bin/shiftboss bell --once --ignore-green --heartbeat-minutes 50",
                    "WaitMsBeforeAsync": 500,
                })["decision"],
                "allow",
            )
            self.assertEqual(
                check({
                    "CommandLine": "cd /home/w/AIMT/AIMT && /home/w/AIMT/.venv/bin/python -B -m shiftboss.doorbell --once --ignore-green --heartbeat-minutes 50",
                    "WaitMsBeforeAsync": 500,
                })["decision"],
                "allow",
            )
            # Project-local bell folded into compound command must still be blocked
            self.assertEqual(
                check({
                    "CommandLine": "/home/w/AIMT/.venv/bin/shiftboss bell --once --ignore-green && echo done",
                    "WaitMsBeforeAsync": 500,
                })["decision"],
                "deny",
            )
            # Bell missing --once
            self.assertEqual(
                check({
                    "CommandLine": "shiftboss bell --ignore-green --heartbeat-minutes 50",
                    "WaitMsBeforeAsync": 500,
                })["decision"],
                "deny",
            )
            # Bell with slow WaitMsBeforeAsync
            self.assertEqual(
                check({
                    "CommandLine": "shiftboss bell --once --ignore-green",
                    "WaitMsBeforeAsync": 5000,
                })["decision"],
                "deny",
            )
            # Bell marked IsDaemon=True
            self.assertEqual(
                check({
                    "CommandLine": "shiftboss bell --once --ignore-green",
                    "WaitMsBeforeAsync": 500,
                    "IsDaemon": True,
                })["decision"],
                "deny",
            )
            # Full test suite blocked
            self.assertEqual(
                check({"CommandLine": "python -m unittest discover -s tests"})["decision"],
                "deny",
            )
            # Single named test allowed
            self.assertEqual(
                check({"CommandLine": "python -m unittest tests.test_x.Case.test_one"})["decision"],
                "allow",
            )
            # Standalone project-local merge allowed; compound project-local merge blocked
            self.assertEqual(
                check({
                    "CommandLine": "cd /home/w/AIMT/AIMT && /home/w/AIMT/.venv/bin/shiftboss merge origin/codex/a 2>&1 | tail -15",
                })["decision"],
                "allow",
            )
            self.assertEqual(
                check({
                    "CommandLine": "shiftboss merge origin/codex/a && shiftboss merge --done a",
                })["decision"],
                "deny",
            )
            self.assertEqual(
                check({
                    "CommandLine": "/home/w/AIMT/.venv/bin/shiftboss merge origin/codex/a && /home/w/AIMT/.venv/bin/shiftboss merge --done a",
                })["decision"],
                "deny",
            )
            # Codex session probing blocked
            self.assertEqual(
                check({"CommandLine": "ps aux | grep codex"})["decision"],
                "deny",
            )

    def test_stop_continues_once_on_block_and_records_snapshot(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3:
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})
            fake_block = subprocess.CompletedProcess(
                ["python"],
                0,
                stdout=json.dumps({
                    "systemMessage": "【该你处理】可派 1",
                    "decision": "block",
                    "reason": "先处理可派 1",
                }, ensure_ascii=False),
                stderr="",
            )
            with mock.patch.object(agy.subprocess, "run", return_value=fake_block):
                first = agy.handle_stop(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "Stop",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "terminationReason": "NO_TOOL_CALL",
                        "continuationActive": False,
                    },
                )
                self.assertEqual(first["decision"], "continue")
                self.assertIn("先处理可派 1", first["reason"])
                self.assertIn("【该你处理】可派 1", first["reason"])

                # When continuationActive is True, allow stop instead of looping
                second = agy.handle_stop(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "Stop",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "terminationReason": "NO_TOOL_CALL",
                        "continuationActive": True,
                    },
                )
                self.assertEqual(second, {"decision": "allow"})

            snapshot = json.loads((self.state_dir / "shiftboss-stop-brief.json").read_text(encoding="utf-8"))
            self.assertEqual(snapshot["brief"], "【该你处理】可派 1")
            self.assertEqual((self.control / "BRIEF.md").read_text(encoding="utf-8"), "【该你处理】可派 1\n")

    def test_post_invocation_renders_brief_on_final_reply_and_skips_tool_steps(self) -> None:
        p1, p2, p3 = self._patch_control()
        transcript = self.root / "transcript.jsonl"
        with p1, p2, p3:
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})

            # Intermediate step with tool_calls -> skipped without running show_brief
            transcript.write_text(
                json.dumps({"step_index": 10, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command"}]}) + "\n",
                encoding="utf-8",
            )
            with mock.patch.object(agy.subprocess, "run") as run_mock:
                skipped = agy.handle_post_invocation(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "PostInvocation",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "transcriptPath": str(transcript),
                        "initialNumSteps": 5,
                    },
                )
            self.assertEqual(skipped, {})
            run_mock.assert_not_called()

            # Final reply without tool_calls -> renders user_markdown inline without polluting model context
            transcript.write_text(
                json.dumps({"step_index": 11, "type": "PLANNER_RESPONSE", "content": "done"}) + "\n",
                encoding="utf-8",
            )
            fake_ok = subprocess.CompletedProcess(
                ["python"],
                0,
                stdout=json.dumps({"systemMessage": "【时间】2026-11-26\n【该你处理】：无"}, ensure_ascii=False),
                stderr="",
            )
            with mock.patch.object(agy.subprocess, "run", return_value=fake_ok):
                rendered = agy.handle_post_invocation(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "PostInvocation",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "transcriptPath": str(transcript),
                        "initialNumSteps": 5,
                    },
                )
            self.assertEqual(rendered, {})
            self.assertIn("【时间】2026-11-26", (self.state_dir / "shiftboss-last-brief.txt").read_text(encoding="utf-8"))
            self.assertIn("【时间】2026-11-26", (self.control / "BRIEF.md").read_text(encoding="utf-8"))

            # Subsequent Stop for the same step does not re-run show_brief
            with mock.patch.object(agy.subprocess, "run") as stop_run:
                stop_resp = agy.handle_stop(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "Stop",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "transcriptPath": str(transcript),
                        "terminationReason": "NO_TOOL_CALL",
                    },
                )
            self.assertEqual(stop_resp, {"decision": "allow"})
            stop_run.assert_not_called()

    def test_post_invocation_force_continues_once_on_block(self) -> None:
        p1, p2, p3 = self._patch_control()
        transcript = self.root / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"step_index": 20, "type": "PLANNER_RESPONSE", "content": "done"}) + "\n",
            encoding="utf-8",
        )
        with p1, p2, p3:
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})
            fake_block = subprocess.CompletedProcess(
                ["python"],
                0,
                stdout=json.dumps({
                    "systemMessage": "【该你处理】可派 2",
                    "decision": "block",
                    "reason": "先处理可派 2",
                }, ensure_ascii=False),
                stderr="",
            )
            with mock.patch.object(agy.subprocess, "run", return_value=fake_block):
                first = agy.handle_post_invocation(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "PostInvocation",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "transcriptPath": str(transcript),
                        "initialNumSteps": 19,
                    },
                )
                self.assertEqual(first["terminationBehavior"], "force_continue")
                self.assertIn("先处理可派 2", first["injectSteps"][0]["systemMessage"]["systemMessage"])

                # Same turn second time -> renders user_markdown instead of looping
                second = agy.handle_post_invocation(
                    self.repo,
                    self.state_dir,
                    {
                        "hookEventName": "PostInvocation",
                        "conversationId": "agy-owner",
                        "cwd": str(self.root),
                        "transcriptPath": str(transcript),
                        "initialNumSteps": 19,
                    },
                )
                self.assertEqual(second, {})
                self.assertIn("【该你处理】可派 2", (self.state_dir / "shiftboss-last-brief.txt").read_text(encoding="utf-8"))

    def test_install_hooks_is_idempotent_and_preserves_other_hooks(self) -> None:
        hooks_path = self.state_dir / "hooks.json"
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(json.dumps({"other-hook": {"Stop": [{"type": "command", "command": "true"}]}}), encoding="utf-8")

        self.assertTrue(agy.install(self.repo, hooks_path))
        self.assertFalse(agy.install(self.repo, hooks_path))

        installed = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("other-hook", installed)
        spec = installed[agy.HOOK_NAME]
        self.assertEqual(set(spec.keys()), {"SessionStart", "PreInvocation", "PreToolUse", "PostInvocation", "Stop"})
        self.assertEqual(spec["PreToolUse"][0]["matcher"], "run_command")

    def test_pre_invocation_detects_interrupted_bell_and_preserves_heartbeat_minutes(self) -> None:
        p1, p2, p3 = self._patch_control()
        with p1, p2, p3, \
             mock.patch.object(auto_recover, "launch"), \
             mock.patch.object(doorbell, "rival_listeners", return_value=[]):
            state.write_state(self.control / state.DISPATCHER_NAME, {"session": "agy-owner"})
            agy._remember_claim(self.state_dir, "agy-owner", {"lastUserInput": "之前", "initialNumSteps": 1})
            state.write_state(
                self.control / doorbell.BELL_STATE_NAME,
                {"status": "listening", "pid": 999999, "heartbeat_minutes": 120},
            )
            resp = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-owner",
                    "cwd": str(self.root),
                    "lastUserInput": "把门铃恢复一下",
                    "initialNumSteps": 5,
                    "invocationNum": 0,
                },
            )
            msg = resp["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("会话恢复检测", msg)
            self.assertIn("--heartbeat-minutes 120", msg)
            self.assertEqual(state.read_state(self.control / doorbell.BELL_STATE_NAME)["status"], "interrupted")

            # Subsequent PreInvocation in same or next turn before re-arm does not spam duplicate injection
            second = agy.handle_pre_invocation(
                self.repo,
                self.state_dir,
                {
                    "hookEventName": "PreInvocation",
                    "conversationId": "agy-owner",
                    "cwd": str(self.root),
                    "lastUserInput": "把门铃恢复一下",
                    "initialNumSteps": 6,
                    "invocationNum": 0,
                },
            )
            self.assertEqual(second, {})


if __name__ == "__main__":
    unittest.main()
