"""统一的执行方进程包装器与 `control/workers/<副本>.json` 生命周期记录。

所有执行方 CLI（Codex、Antigravity、omp 及后续新增执行方）在各自终端窗口启动时均经本包装器拉起：
- 原样继承真实终端 TTY（stdin/stdout/stderr 不重定向，TUI 全屏交互不受影响）；
- 启动即在 `control/workers/<副本>.json` 原子落盘 `wrapper_pid`、`child_pid`、`create_time`、任务书名与启动时刻；
- 退出或启动异常时原子落盘 `status="exited"`、`returncode`、`exited_at` 及错误摘要，并同步写入 `<副本>.launch.log`。

由此 `dispatch` 与 `inbox` 判活、判异常退出及无 `tmux` 平台抓取启动失败原因时，均以 `control/workers/` 为首选统一事实，不再强耦合宿主私有 SQLite／rollout 或特定终端复用器。
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import traceback

import psutil

WORKERS_DIR_NAME = "workers"


def copy_key(copy: str | Path) -> str:
    text = str(copy or "").rstrip("/\\")
    name = Path(text.replace("\\", "/")).name
    return name or "unknown"


def workers_dir(control: Path) -> Path:
    return Path(control) / WORKERS_DIR_NAME


def worker_state_path(control: Path, copy: str | Path) -> Path:
    return workers_dir(control) / f"{copy_key(copy)}.json"


def worker_log_path(control: Path, copy: str | Path) -> Path:
    return workers_dir(control) / f"{copy_key(copy)}.launch.log"


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read_worker_state(control: Path, copy: str | Path) -> dict:
    """安全读取副本运行状态；缺失或半写损坏时返回空字典，不中断收件箱与简报。"""
    path = worker_state_path(control, copy)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _match_process(pid: object, created: object) -> psutil.Process | None:
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return None
        if isinstance(created, (int, float)) and abs(proc.create_time() - float(created)) > 2.0:
            return None
        return proc
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return None


def live_worker_processes(control: Path, copy: str | Path) -> list[psutil.Process]:
    """从 `control/workers/<副本>.json` 返回仍在运行的子进程（子进程尚未建好时回退到包装器进程）。"""
    state = read_worker_state(control, copy)
    if not state or state.get("status") == "exited":
        return []
    child = _match_process(state.get("child_pid"), state.get("child_created"))
    if child is not None:
        return [child]
    wrapper = _match_process(state.get("wrapper_pid"), state.get("wrapper_created"))
    if wrapper is not None:
        return [wrapper]
    return []


def _parse_iso(stamp: object) -> datetime | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def recent_exit_failure(control: Path, copy: str | Path | None, since_iso: str | None) -> dict | None:
    """若本轮派出（`since_iso`）之后包装器记录了非零退出码或启动异常，返回该失败记录。"""
    if not copy:
        return None
    state = read_worker_state(control, copy)
    if state.get("status") != "exited":
        return None
    rc = state.get("returncode")
    err = state.get("error")
    if (rc in (None, 0)) and not err:
        return None
    if since_iso:
        since_dt = _parse_iso(since_iso)
        exited_dt = _parse_iso(state.get("exited_at") or state.get("started_at"))
        if since_dt is not None and exited_dt is not None:
            # 允许启动早于台账落盘几秒（launch_tui 先启动、dispatch 随后写 dispatched_at）。
            if (exited_dt - since_dt).total_seconds() < -5.0:
                return None
    return state


def format_launch_diagnostics(control: Path, copy: str | Path) -> str:
    """汇总 `control/workers/<副本>.json` 与 `<副本>.launch.log`，供无 tmux 或窗口已关闭时诊断启动失败。"""
    lines = []
    state = read_worker_state(control, copy)
    if state:
        lines.append(
            f"[worker_runtime] copy={state.get('copy')} task={state.get('taskbook')} "
            f"executor={state.get('executor')} status={state.get('status')} "
            f"returncode={state.get('returncode')} started_at={state.get('started_at')} "
            f"exited_at={state.get('exited_at')}"
        )
        if state.get("error"):
            lines.append(f"[worker_runtime error] {state['error']}")
    log_path = worker_log_path(control, copy)
    if log_path.is_file():
        try:
            body = log_path.read_text(encoding="utf-8", errors="replace").strip()
            if body:
                lines.append(body)
        except OSError:
            pass
    return "\n".join(lines).strip()


def wrap_command(control: Path, copy_win: str, taskbook: str, executor: str, command: list[str]) -> list[str]:
    """将执行方启动命令包进 `shiftboss.worker_runtime`，在各自终端内落盘统一生命周期状态。"""
    return [
        sys.executable,
        "-B",
        "-m",
        "shiftboss.worker_runtime",
        "--control",
        str(Path(control).resolve()),
        "--copy",
        copy_key(copy_win),
        "--copy-path",
        str(copy_win),
        "--task",
        str(taskbook),
        "--executor",
        str(executor),
        "--",
        *command,
    ]


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _proc_created(pid: int) -> float | None:
    try:
        return psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return None


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if "--" in raw:
        sep = raw.index("--")
        head, child_argv = raw[:sep], raw[sep + 1:]
    else:
        head, child_argv = raw, []
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--control", type=Path, required=True)
    parser.add_argument("--copy", required=True)
    parser.add_argument("--copy-path", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--executor", required=True)
    args = parser.parse_args(head)
    if not child_argv:
        parser.error("缺少被包装的执行方命令（`-- <argv...>`）")

    state_file = worker_state_path(args.control, args.copy)
    log_file = worker_log_path(args.control, args.copy)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    started_at = _now_iso()
    record: dict = {
        "copy": args.copy,
        "copy_path": args.copy_path,
        "taskbook": args.task,
        "executor": args.executor,
        "wrapper_pid": os.getpid(),
        "wrapper_created": _proc_created(os.getpid()),
        "child_pid": None,
        "child_created": None,
        "status": "starting",
        "started_at": started_at,
        "exited_at": None,
        "returncode": None,
        "error": None,
        "argv": child_argv,
    }
    _write_json_atomic(state_file, record)
    try:
        log_file.write_text(
            f"[{started_at}] launch task={args.task} executor={args.executor} copy={args.copy_path}\n",
            encoding="utf-8",
        )
    except OSError:
        pass

    child: subprocess.Popen | None = None

    def _forward_signal(signum: int, _frame) -> None:
        if child is not None and child.poll() is None:
            try:
                child.send_signal(signum)
            except OSError:
                pass

    for sig_name in ("SIGINT", "SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _forward_signal)
            except (OSError, ValueError):
                pass

    try:
        child = subprocess.Popen(child_argv)
        record.update(
            status="running",
            child_pid=child.pid,
            child_created=_proc_created(child.pid),
        )
        _write_json_atomic(state_file, record)
        returncode = child.wait()
        record.update(
            status="exited",
            returncode=int(returncode),
            exited_at=_now_iso(),
        )
        _write_json_atomic(state_file, record)
        if returncode != 0:
            try:
                with log_file.open("a", encoding="utf-8") as handle:
                    handle.write(f"[{record['exited_at']}] exited with returncode={returncode}\n")
            except OSError:
                pass
        return int(returncode)
    except BaseException as exc:
        err_text = f"{type(exc).__name__}: {exc}"
        record.update(
            status="exited",
            returncode=127 if isinstance(exc, FileNotFoundError) else 1,
            exited_at=_now_iso(),
            error=err_text,
        )
        try:
            _write_json_atomic(state_file, record)
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(f"[{record['exited_at']}] error: {err_text}\n{traceback.format_exc()}")
        except OSError:
            pass
        print(f"worker_runtime 启动失败：{err_text}", file=sys.stderr)
        return int(record["returncode"])


if __name__ == "__main__":
    raise SystemExit(main())
