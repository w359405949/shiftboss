"""执行方插件接口与平台脚本。"""
from pathlib import Path
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from shiftboss import dispatch
from shiftboss import native
from shiftboss import state
from shiftboss.workers import WORKERS
from shiftboss.workers import codex

INTERFACE = ("PROCESS_NAMES", "CAN_QUEUE", "SESSION_WAIT", "tui_command", "configured",
             "newest_session", "step_count", "parked_at", "model_of", "queue_into",
             "sandbox_warning", "prepare")


class Workers(unittest.TestCase):
    def test_codex_workers_share_memory_in_separate_home(self):
        with (tempfile.TemporaryDirectory() as temp,
              patch.object(codex, "worker_home", return_value=Path(temp)),
              patch.object(codex, "prepare_home") as prepare):
            (Path(temp) / "sessions").mkdir()
            (Path(temp) / "sessions" / "rollout-worker-session.jsonl").touch()
            for resume_id in (None, "worker-session"):
                command = codex.tui_command("/tmp/worker", "按合同交付", resume_id=resume_id)
                disabled = [command[i + 1] for i, arg in enumerate(command) if arg == "--disable"]
                overrides = [command[i + 1] for i, arg in enumerate(command) if arg == "-c"]
                self.assertNotIn("memories", disabled)
                self.assertIn("external_agent_memory_import", disabled)
                self.assertIn("hooks", disabled)
                self.assertIn("memories.use_memories=true", overrides)
                self.assertIn("memories.generate_memories=true", overrides)
                self.assertEqual(command[command.index("--home") + 1], temp)
                self.assertEqual(command[-3:] if resume_id else command[-1:],
                                 ["resume", resume_id, "按合同交付"] if resume_id else ["按合同交付"])
            self.assertEqual(prepare.call_count, 2)
            with self.assertRaisesRegex(SystemExit, "--fresh"):
                codex.tui_command("/tmp/worker", "恢复", resume_id="boss-session")

    def test_worker_home_initialization_excludes_boss_history_and_hooks(self):
        with tempfile.TemporaryDirectory() as temp:
            boss, worker = Path(temp) / "boss", Path(temp) / "worker"
            boss.mkdir()
            (boss / "config.toml").write_text('model = "chosen-model"\n[hooks]\nsecret = "boss-only"\n')
            (boss / "auth.json").write_text('{"test": "login"}')
            (boss / "sessions").mkdir()
            (boss / "memories").mkdir()
            with patch.object(codex, "user_home", return_value=boss):
                codex.prepare_home(worker)
                self.assertEqual({p.name for p in worker.iterdir()}, {"config.toml", "auth.json"})
                config = codex.tomllib.loads((worker / "config.toml").read_text())
                self.assertEqual(config["model"], "chosen-model")
                self.assertTrue(config["memories"]["use_memories"])
                self.assertNotIn("hooks", config)
                (worker / "config.toml").write_text('model = "worker-choice"\n')
                codex.prepare_home(worker)
                self.assertEqual((worker / "config.toml").read_text(), 'model = "worker-choice"\n')
                with self.assertRaisesRegex(ValueError, "不得与甲方共用"):
                    codex.prepare_home(boss)

    def test_worker_launcher_sets_home_and_clears_parent_identity(self):
        with (patch.dict(os.environ, {"CODEX_THREAD_ID": "boss", "CODEX_SESSION_ID": "boss"}),
              patch.object(codex, "resolve_codex", return_value=Path("/bin/codex")),
              patch.object(codex.subprocess, "run") as run):
            codex.main(["--home", "/tmp/worker-home", "-C", "/tmp/copy", "合同"])
            self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], "/tmp/worker-home")
            self.assertNotIn("CODEX_THREAD_ID", run.call_args.kwargs["env"])
            self.assertNotIn("CODEX_SESSION_ID", run.call_args.kwargs["env"])

    def test_rollout_lookup_does_not_read_boss_home(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / "sessions").mkdir()
            worker = home / "sessions" / "rollout-worker.jsonl"
            worker.write_text('{}\n')
            with patch.object(codex, "worker_home", return_value=home):
                self.assertEqual(codex.rollout_of("worker"), worker)
                self.assertIsNone(codex.rollout_of("boss"))

    def test_agy_command_pins_model_for_new_and_resumed_sessions(self):
        agy = WORKERS["agy"]
        with patch.object(agy, "resolve_agy", return_value=Path("/bin/agy")):
            with patch("shiftboss.config._get", side_effect=lambda s, k, d, r=None: d):
                for resume_id in (None, "worker-session"):
                    command = agy.tui_command("/tmp/copy", "按合同交付", resume_id=resume_id)
                    self.assertEqual(command[command.index("--model") + 1], agy.DEFAULT_MODEL)
                    self.assertTrue(agy.configured(command))
                    self.assertEqual(command[-2:], ["-i", "按合同交付"])
            self.assertEqual(agy.DEFAULT_MODEL, "gemini-4-neon-high")
            with patch("shiftboss.config._get", return_value="gemini-4-neon-medium"):
                command = agy.tui_command("/tmp/copy", "x")
                self.assertEqual(command[command.index("--model") + 1], "gemini-4-neon-medium")

    def test_agy_opus_command_pins_opus_model_independently(self):
        opus = WORKERS["agy_opus"]
        agy = WORKERS["agy"]
        with patch.object(agy, "resolve_agy", return_value=Path("/bin/agy")):
            with patch("shiftboss.config._get", side_effect=lambda s, k, d, r=None: d):
                for resume_id in (None, "reviewer-session"):
                    command = opus.tui_command("/tmp/copy", "请独立审查", resume_id=resume_id)
                    self.assertEqual(command[command.index("--model") + 1], "claude-opus-5-5-medium")
                    self.assertTrue(opus.configured(command))
                    self.assertEqual(command[-2:], ["-i", "请独立审查"])
            with patch("shiftboss.config._get", side_effect=lambda s, k, d, r=None: (
                "claude-opus-5-5-low" if k == "agy_opus_model" else d
            )):
                command = opus.tui_command("/tmp/copy", "x")
                self.assertEqual(command[command.index("--model") + 1], "claude-opus-5-5-low")

    def test_junie_command_and_session_lifecycle(self):
        junie = WORKERS["junie"]
        with patch.object(junie, "resolve_junie", return_value=Path("/opt/junie/bin/junie")):
            with patch("shiftboss.config._get", side_effect=lambda s, k, d, r=None: d):
                cmd_new = junie.tui_command("/tmp/copy", "按合同交付")
                self.assertTrue(junie.configured(cmd_new))
                self.assertIn("--brave", cmd_new)
                self.assertIn("--trust-project", cmd_new)
                self.assertEqual(cmd_new[cmd_new.index("-p") + 1], "/tmp/copy")
                self.assertEqual(cmd_new[-2:], ["--prompt", "按合同交付"])
                self.assertNotIn("--resume", cmd_new)

                cmd_resume = junie.tui_command("/tmp/copy", "继续", resume_id="session-1", effort="high")
                self.assertEqual(cmd_resume[cmd_resume.index("--session-id") + 1], "session-1")
                self.assertIn("--resume", cmd_resume)
                self.assertEqual(cmd_resume[cmd_resume.index("--effort") + 1], "high")
                self.assertEqual(cmd_resume[-2:], ["--prompt", "继续"])

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            sid = "session-261222-test"
            sdir = home / "sessions" / sid
            sdir.mkdir(parents=True)
            (home / "processes").mkdir()
            copy = Path(temp) / "junie1"
            copy.mkdir()
            now_ms = int(time.time() * 1000)
            (home / "sessions" / "index.jsonl").write_text(
                json.dumps({"sessionId": sid, "createdAt": now_ms, "projectDir": str(copy)}) + "\n",
                encoding="utf-8",
            )
            (sdir / "settings.json").write_text(
                json.dumps({"model": {"modelId": "claude-opus-5-5", "effortWireId": "medium"}}),
                encoding="utf-8",
            )
            ev_path = sdir / "events.jsonl"
            ev_path.write_text(
                "\n".join([
                    json.dumps({"kind": "UserPromptEvent", "timestampMs": now_ms}),
                    json.dumps({"kind": "SessionA2uxEvent", "event": {"state": "IN_PROGRESS"}, "timestampMs": now_ms + 100}),
                ]) + "\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"JUNIE_HOME": str(home)}):
                self.assertEqual(junie.newest_session(str(copy), (now_ms / 1000.0) - 1), sid)
                self.assertEqual(junie.step_count(sid), 2)
                self.assertIsNone(junie.parked_at(sid))
                self.assertIsNone(junie.failed_at(sid))
                self.assertEqual(junie.model_of(sid), "claude-opus-5-5/medium")

                with ev_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"kind": "SessionA2uxEvent", "event": {"state": "COMPLETED"}, "timestampMs": now_ms + 500}) + "\n")
                self.assertEqual(junie.newest_session(str(copy), (now_ms / 1000.0) - 1, previous=sid, previous_steps=2), sid)
                self.assertIsNotNone(junie.parked_at(sid))
                self.assertIsNone(junie.failed_at(sid))

                with ev_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"kind": "UserPromptEvent", "timestampMs": now_ms + 600}) + "\n")
                    fh.write(json.dumps({"kind": "SessionA2uxEvent", "event": {"state": "FAILED"}, "timestampMs": now_ms + 700}) + "\n")
                self.assertIsNotNone(junie.failed_at(sid))
                self.assertIsNotNone(junie.sandbox_warning(sid))

    def test_builtin_workers_implement_interface(self):
        self.assertEqual(set(WORKERS) >= {"codex", "agy", "agy_opus", "junie", "omp"}, True)
        for name, worker in WORKERS.items():
            missing = [attr for attr in INTERFACE if not hasattr(worker, attr)]
            self.assertEqual(missing, [], name)

    def test_executor_of_and_copy_pool_distinguish_prefix_names(self):
        self.assertEqual(dispatch.executor_of("agy (gemini)"), "agy")
        self.assertEqual(dispatch.executor_of("agy_opus"), "agy_opus")
        self.assertEqual(dispatch.executor_of("agy_opus (claude-opus-5-5-high)"), "agy_opus")
        self.assertEqual(dispatch.executor_of("junie"), "junie")
        self.assertEqual(dispatch.executor_of("OMP"), "omp")
        self.assertEqual(dispatch.executor_of(None), dispatch.default_worker())
        self.assertEqual(dispatch.executor_of("未知执行方"), dispatch.default_worker())
        self.assertEqual(dispatch.copy_pool("/tmp/AIMT.shiftboss/agy1"), "agy")
        self.assertEqual(dispatch.copy_pool("/tmp/AIMT.shiftboss/agy_opus1"), "agy_opus")
        self.assertEqual(dispatch.copy_pool("/tmp/AIMT.shiftboss/junie1"), "junie")

    def test_default_executor_routes_rfc_and_review_to_reviewer_worker(self):
        with (patch("shiftboss.config.reviewer_worker", return_value="agy_opus"),
              patch.object(dispatch, "default_worker", return_value="agy")):
            self.assertEqual(dispatch._default_executor_for({"子类型": "rfc", "类别": "架构"}), "agy_opus")
            self.assertEqual(dispatch._default_executor_for({"子类型": "sweep", "类别": "核对"}), "agy_opus")
            self.assertEqual(dispatch._default_executor_for({"子类型": "task", "类别": "开发"}), "agy")
            self.assertEqual(dispatch._default_executor_for(None), "agy")
        with (patch("shiftboss.config.reviewer_worker", return_value=None),
              patch.object(dispatch, "default_worker", return_value="agy")):
            self.assertEqual(dispatch._default_executor_for({"子类型": "rfc", "类别": "核对"}), "agy")

    def test_workers_without_queue_never_claim_delivery(self):
        for name, worker in WORKERS.items():
            if not worker.CAN_QUEUE:
                self.assertFalse(worker.queue_into("no-such-session", "继续", lambda: True), name)


class DispatcherIdentity(unittest.TestCase):
    def test_workspace_claim_hook_excludes_executor_copies(self):
        import io
        from shiftboss.hooks import claim_dispatcher
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "project"
            repo.mkdir()
            for cwd, expected in ((str(repo), True), (temp, True), (str(Path(temp) / "project.shiftboss/codex1"), False)):
                payload = json.dumps({"cwd": cwd, "session_id": "test-session"})
                with (patch.object(sys, "argv", ["claim_dispatcher", "--repo", str(repo)]),
                      patch.object(sys, "stdin", io.StringIO(payload)),
                      patch("shiftboss.state.claim_dispatcher") as claim,
                      patch.object(claim_dispatcher.os, "chdir")):
                    claim_dispatcher.main()
                    self.assertEqual(claim.called, expected)
            with (patch.object(sys, "argv", ["claim_dispatcher", "--repo", str(repo)]),
                  patch.object(sys, "stdin", io.StringIO(json.dumps({"cwd": str(repo), "session_id": "old-boss",
                                                                     "prompt": "ShiftBoss 门铃通知（后台监听器）：event"}))),
                  patch("shiftboss.state.claim_dispatcher") as claim):
                claim_dispatcher.main()
                claim.assert_not_called()

    def test_codex_worker_cannot_use_dispatcher_commands(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            state.write_state(directory / state.DISPATCHER_NAME, {"session": "boss-session"})
            identities = [{key: "worker-session"}
                          for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID")]
            identities.append({"CODEX_THREAD_ID": "worker-session", "CLAUDE_CODE_SESSION_ID": "boss-session"})
            for identity in identities:
                with (patch.dict(os.environ, identity, clear=True),
                      patch("shiftboss.config.control_dir", return_value=directory),
                      patch("shiftboss.inbox.origin_git_dir"), patch("shiftboss.paths.project_root")):
                    with self.assertRaisesRegex(SystemExit, "本会话不是派活方"):
                        state.require_dispatcher()

    def test_registered_codex_dispatcher_is_allowed(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            state.write_state(directory / state.DISPATCHER_NAME, {"session": "boss-session"})
            with (patch.dict(os.environ, {"CODEX_THREAD_ID": "boss-session"}, clear=True),
                  patch("shiftboss.config.control_dir", return_value=directory),
                  patch("shiftboss.inbox.origin_git_dir"), patch("shiftboss.paths.project_root")):
                state.require_dispatcher()


class Native(unittest.TestCase):
    def test_spawn_passes_argv_verbatim(self):
        """参数经文件传入，不经命令行拼接：空格、引号、反斜杠、换行、中文原样到达。"""
        tricky = ["with space", 'projects={"E:\\MM Editor\\x"={trust_level="trusted"}}',
                  "trail\\", "中文 \"引号\"", "line1\nline2"]
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "argv.json"
            script = ("import json, sys; from pathlib import Path; "
                      f"Path({str(out)!r}).write_text(json.dumps(sys.argv[1:]), encoding='utf-8')")
            pid = native.spawn([sys.executable, "-c", script, *tricky], temp)
            self.assertGreater(pid, 0)
            deadline = time.monotonic() + 30
            while not out.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            time.sleep(0.2)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), tricky)

    def test_missing_operation_is_unsupported_not_emulated(self):
        with self.assertRaisesRegex(RuntimeError, "未支持"):
            native.run("no-such-operation", [])

    def test_entry_bin_prepended_to_path_without_dereferencing_venv_symlink(self):
        fake_venv_python = "/tmp/project-a/.venv/bin/python"
        with patch.object(native.sys, "executable", fake_venv_python), \
             patch.dict(os.environ, {"PATH": "/usr/local/bin:/usr/bin"}, clear=False):
            env = native._env_with_entry_bin()
        parts = env["PATH"].split(os.pathsep)
        self.assertEqual(parts[0], str(Path(os.path.abspath(fake_venv_python)).parent))
        self.assertIn("/usr/bin", parts)


if __name__ == "__main__":
    unittest.main()
