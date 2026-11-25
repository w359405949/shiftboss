"""门铃通知的游标、过滤与甲方路由。"""
from contextlib import ExitStack
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import psutil

from shiftboss import doorbell
from shiftboss.state import read_state


class Notifications(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX 后台脚本与 Git hook 集成")
    def test_git_push_reaches_detached_notifier_after_launcher_exits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, bare = root / "project", root / "project.shiftboss" / "hub.git"
            repo.mkdir()
            def git(*args):
                return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
            git("init", "-q", "-b", "main")
            git("init", "--bare", "-q", str(bare))
            git("remote", "add", "origin", str(bare))
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--allow-empty", "-qm", "notification fixture")
            (repo / "shiftboss.toml").write_text("[automation]\ntodo_bell=false\nidle_audit=false\n")
            control = bare.parent / "control"
            control.mkdir()
            (control / "dispatcher.json").write_text('{"session":"test-boss"}')
            path = control / "bell.log"
            path.touch()
            hook = bare / "hooks" / "post-receive"
            hook.write_text(f"#!{sys.executable}\n" + doorbell.HOOK.replace("BELL_PATH", repr(str(path))))
            hook.chmod(0o755)
            binary = root / "bin"
            binary.mkdir()
            received = root / "received.json"
            fake_codex = binary / "codex"
            fake_codex.write_text(f"#!{sys.executable}\nimport json, os, sys\nfrom pathlib import Path\n"
                                 f"Path({str(received)!r}).write_text(json.dumps([sys.argv[1:], os.environ['CODEX_HOME']]))\n"
                                 "print('Queued message test')\n")
            fake_codex.chmod(0o755)
            env = {**os.environ, "CODEX_THREAD_ID": "test-boss", "CODEX_HOME": str(root / "boss-home"),
                   "PATH": str(binary) + os.pathsep + os.environ["PATH"]}
            report = control / "bell-notify.json"
            pid = None
            try:
                launch = subprocess.run([sys.executable, "-B", "-m", "shiftboss.doorbell", "--detach",
                                         "--ignore-green", "--heartbeat-minutes", "0"],
                                        cwd=repo, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(launch.returncode, 0, launch.stdout + launch.stderr)
                pid = read_state(report)["pid"]
                self.assertTrue(psutil.pid_exists(pid))
                restart = subprocess.run([sys.executable, "-B", "-m", "shiftboss.doorbell", "--detach",
                                          "--ignore-green", "--heartbeat-minutes", "0"],
                                         cwd=repo, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(restart.returncode, 0, restart.stdout + restart.stderr)
                previous_pid, pid = pid, read_state(report)["pid"]
                self.assertNotEqual(previous_pid, pid)
                self.assertTrue(psutil.pid_exists(pid))
                git("push", "-q", "origin", "HEAD:refs/heads/codex/notification-fixture")
                deadline = time.monotonic() + 10
                while not received.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(received.exists(), (control / "bell-listener.log").read_text())
                argv, home = json.loads(received.read_text())
                self.assertEqual(home, str(root / "boss-home"))
                self.assertEqual(argv[:3], ["queue", "--thread", "test-boss"])
                self.assertIn("codex/notification-fixture", argv[-1])
            finally:
                if pid and psutil.pid_exists(pid):
                    process = psutil.Process(pid)
                    process.terminate()
                    process.wait(timeout=5)

    def test_failed_delivery_retries_before_advancing_cursor(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            path = Path(temp) / "bell.log"
            path.write_text("2026-10-29T10:00:00Z codex/example\n")
            doorbell.write_mark(path, 0)
            for name in ("ring_ripe_todos", "say_stalled", "say_puzzles", "ring_idle_audit"):
                stack.enter_context(patch.object(doorbell, name))
            stack.enter_context(patch("shiftboss.state.require_dispatcher"))
            stack.enter_context(patch.object(doorbell.time, "sleep"))
            received = []

            def notify(event):
                self.assertEqual(doorbell.read_mark(path), 0)
                received.append(event)
                if len(received) == 1:
                    raise subprocess.CalledProcessError(1, ["codex", "queue"])

            doorbell.watch(path, 0, path, once=True, notify=notify)
            self.assertEqual(len(received), 2)
            self.assertEqual(received[0], received[1])
            self.assertEqual(doorbell.read_mark(path), path.stat().st_size)

    def test_green_results_do_not_notify(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bell.log"
            path.write_text("verification " + "a" * 40 + " red=0 done\ncodex/task\n")
            offset, rang = doorbell.drain(path, 0, ignore_green=True)
            self.assertTrue(rang)
            self.assertEqual(offset, path.stat().st_size)
            path.write_text("verification " + "a" * 40 + " red=0 done\n")
            self.assertFalse(doorbell.drain(path, 0, ignore_green=True)[1])
            path.write_text("verification " + "a" * 40 + " red=2 delta=0\n")
            self.assertFalse(doorbell.drain(path, 0, ignore_green=True)[1])

    def test_notifications_use_dispatcher_home_and_report_queue_result(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "notify.json"
            notifier = doorbell.codex_notifier("boss-session", Path(temp) / "boss-home", report)
            result = subprocess.CompletedProcess(["codex"], 0, "Queued message example", "")
            with (patch("shiftboss.workers.codex.resolve_codex", return_value=Path("/bin/codex")),
                  patch.object(doorbell.subprocess, "run", return_value=result) as run):
                notifier("codex/task")
            self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], str(Path(temp) / "boss-home"))
            self.assertIn("boss-session", run.call_args.args[0])
            self.assertEqual(run.call_args.args[0][-1], "ShiftBoss 门铃：\n分支已推送：codex/task")
            self.assertEqual(read_state(report)["status"], "queued")

    def test_listener_stops_when_dispatcher_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bell.log"
            path.touch()
            with patch("shiftboss.state.require_dispatcher", side_effect=SystemExit("owner changed")):
                with self.assertRaisesRegex(SystemExit, "owner changed"):
                    doorbell.watch(path, 0, path, notify=lambda event: self.fail("wrong owner"))


if __name__ == "__main__":
    unittest.main()
