"""定位并描述本机 JetBrains Junie CLI（`junie`）。**junie 的会话细节只有这一份，派活与收件箱都从这里取。**

状态在 `JUNIE_HOME`（缺省 `~/.junie`）：

- `processes/<pid>-<sessionId>-<nonce>.json`：活会话锁文件，含 `pid`、`sessionId`、`projectPath`、`startedAt`（毫秒）；
- `sessions/index.jsonl`：会话索引，一行一条 JSON（`sessionId`、`createdAt`、`updatedAt`、`projectDir`、`lastPromptAt`）；
- `sessions/<sessionId>/events.jsonl`：事件流，按轮记录 `UserPromptEvent`、`TaskStartedEvent` 与带 `event.state`
  （`IN_PROGRESS`／`COMPLETED`／`FAILED`／`CANCELED`）的 `SessionA2uxEvent`；
- `sessions/<sessionId>/tasks.json`：每轮任务起止时刻与终态；
- `sessions/<sessionId>/settings.json` 与 `summary.json`：记录当前会话实际使用的模型与思考档位。

与 agy、omp 相同，稳定版 CLI **没有往活会话里投消息的命令**：会话停在等输入时由派活方关掉再
`--session-id <id> --resume --prompt <交代>` 恢复（实测沿用原会话号，继续追加进同一 `events.jsonl`）；
在干活时拒派。

启动优先直接定位受管安装内的真实二进制（`$JUNIE_DATA/current/junie-app/bin/junie`），避开外层 bash shim
导致进程名变成 `bash` 而被判为外来会话；权限与项目信任每次经 `--brave --trust-project` 传入，不改写共享信任库。
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
from pathlib import Path

from shiftboss.paths import same_dir

HOME = Path(os.environ.get("JUNIE_HOME") or Path.home() / ".junie")
PROCESS_NAMES = ("junie.exe", "junie")
CAN_QUEUE = False
# 首次拉起需启动 JVM/网关并建会话；给足等待秒数。
SESSION_WAIT = 180
BRAVE_FLAG = "--brave"
TRUST_FLAG = "--trust-project"
SKIP_UPDATE_FLAG = "--skip-update-check"
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
TERMINAL_STATES = frozenset({"COMPLETED", "FAILED", "CANCELED"})
ACTIVE_KINDS = frozenset({"UserPromptEvent", "TaskStartedEvent"})


def _junie_home() -> Path:
    return Path(os.environ.get("JUNIE_HOME") or HOME)


def resolve_junie() -> Path:
    """定位 `junie` 可执行文件；非 Windows 优先直指受管安装内的 ELF 二进制以保证进程名为 `junie`。"""
    data_root = Path(os.environ.get("JUNIE_DATA") or Path.home() / ".local/share/junie")
    if os.name == "nt":
        localapp = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
        candidates = (
            data_root / "current/junie-app/bin/junie.exe",
            localapp / "junie/current/junie-app/bin/junie.exe",
            localapp / "junie/bin/junie.exe",
        )
    else:
        candidates = (
            data_root / "current/junie-app/bin/junie",
            data_root / "current/junie/bin/junie",
        )
    for exe in candidates:
        if exe.is_file() and os.access(exe, os.X_OK):
            return exe
    found = shutil.which("junie")
    if found:
        return Path(found)
    raise SystemExit("找不到 junie：查过 ~/.local/share/junie/current 与 PATH。")


def model() -> str | None:
    """可选模型覆盖：`[workers] junie_model`；未配时返回 None（沿用 Junie 自身默认模型配置）。"""
    try:
        from shiftboss.config import _get
        value = _get("workers", "junie_model", None)
    except (OSError, ValueError, SystemExit):
        value = None
    text = str(value).strip() if value else ""
    return text or None


def default_effort() -> str | None:
    """可选思考档位覆盖：`[workers] junie_effort`；未配时返回 None（沿用 Junie 自身配置）。"""
    try:
        from shiftboss.config import _get
        value = _get("workers", "junie_effort", None)
    except (OSError, ValueError, SystemExit):
        value = None
    text = str(value).strip() if value else ""
    return text or None


def tui_command(copy: str, prompt: str, *, resume_id: str | None = None,
                effort: str | None = None) -> list[str]:
    """工作目录由启动方设为副本，并显式传 `-p <副本>`；权限与信任每次随命令行给定。"""
    cmd = [str(resolve_junie()), BRAVE_FLAG, TRUST_FLAG, SKIP_UPDATE_FLAG, "-p", copy]
    chosen_model = model()
    if chosen_model:
        cmd += ["--model", chosen_model]
    chosen_effort = (effort or "").strip() or default_effort()
    if chosen_effort:
        cmd += ["--effort", chosen_effort]
    if resume_id:
        cmd += ["--session-id", resume_id, "--resume"]
    cmd += ["--prompt", prompt]
    return cmd


def configured(argv: list[str]) -> bool:
    return BRAVE_FLAG in argv and TRUST_FLAG in argv


def session_dir(session_id: str | None) -> Path | None:
    if not session_id:
        return None
    path = _junie_home() / "sessions" / session_id
    return path if path.is_dir() else None


def _read_json(path: Path | None):
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None


def _read_jsonl(path: Path | None) -> list[dict]:
    if path is None or not path.is_file():
        return []
    rows = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _events(session_id: str | None) -> list[dict]:
    directory = session_dir(session_id)
    return _read_jsonl(directory / "events.jsonl") if directory else []


def step_count(session_id: str | None) -> int:
    return len(_events(session_id))


def _ts_seconds(raw: object) -> float | None:
    if isinstance(raw, (int, float)):
        return raw / 1000.0 if raw > 1e11 else float(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _iso_from_ms(ms: object) -> str | None:
    stamp = _ts_seconds(ms)
    if stamp is None:
        return None
    return datetime.datetime.fromtimestamp(stamp).astimezone().isoformat(timespec="seconds")


def newest_session(copy_win: str, since: float, previous: str | None = None,
                   previous_steps: int | None = None) -> str | None:
    """`since` 之后这个副本上在用的会话号。

    恢复沿用 `previous`，要它的事件数比 `previous_steps` 多才算接上；
    新会话同时查活锁 `processes/*.json` 与索引 `sessions/index.jsonl`，取符合副本且时间最新的会话号。
    """
    if previous:
        grown = previous_steps is not None and step_count(previous) > previous_steps
        return previous if grown else None

    home = _junie_home()
    newest: tuple[float, str] | None = None

    proc_dir = home / "processes"
    if proc_dir.is_dir():
        for latch in proc_dir.glob("*.json"):
            data = _read_json(latch)
            if not isinstance(data, dict):
                continue
            sid = data.get("sessionId")
            proj = data.get("projectPath")
            started = _ts_seconds(data.get("startedAt"))
            if sid and proj and started is not None and same_dir(str(proj), copy_win) and started >= since - 2:
                if newest is None or started > newest[0]:
                    newest = (started, str(sid))

    for row in _read_jsonl(home / "sessions" / "index.jsonl"):
        sid = row.get("sessionId")
        proj = row.get("projectDir")
        created = _ts_seconds(row.get("createdAt"))
        if sid and proj and created is not None and same_dir(str(proj), copy_win) and created >= since - 2:
            if newest is None or created > newest[0]:
                newest = (created, str(sid))

    return newest[1] if newest else None


def _terminal_turn(session_id: str | None) -> tuple[str | None, object]:
    """返回最近一轮的终态 `(state, timestampMs)`；仍在干活或无事件时返回 `(None, None)`。"""
    events = _events(session_id)
    if not events:
        return None, None
    state: str | None = None
    stamp: object = None
    for row in events:
        kind = row.get("kind")
        if kind in ACTIVE_KINDS:
            state, stamp = None, None
            continue
        if kind == "SessionA2uxEvent":
            ev_state = (row.get("event") or {}).get("state")
            if ev_state == "IN_PROGRESS":
                state, stamp = None, None
            elif ev_state in TERMINAL_STATES:
                state = str(ev_state)
                stamp = row.get("timestampMs") or stamp
    return state, stamp


def parked_at(session_id: str | None) -> str | None:
    """会话停在等输入上的时刻；在干活或读不到返回 None。"""
    state, stamp = _terminal_turn(session_id)
    if state is None:
        return None
    if stamp is not None:
        return _iso_from_ms(stamp)
    directory = session_dir(session_id)
    if directory and (directory / "events.jsonl").is_file():
        return _iso_from_ms((directory / "events.jsonl").stat().st_mtime)
    return None


def failed_at(session_id: str | None) -> str | None:
    """最新一轮以 FAILED 结束的时刻；正常完成、在干活或未知返回 None。"""
    state, stamp = _terminal_turn(session_id)
    if state != "FAILED":
        return None
    return _iso_from_ms(stamp) if stamp is not None else parked_at(session_id)


def model_of(session_id: str | None) -> str | None:
    """实际使用的模型与思考档位，优先取 `settings.json`，回退 `summary.json`。"""
    directory = session_dir(session_id)
    if directory is None:
        return None
    settings = _read_json(directory / "settings.json")
    if isinstance(settings, dict):
        info = settings.get("model")
        if isinstance(info, dict) and info.get("modelId"):
            model_id = str(info["modelId"])
            effort_id = str(info.get("effortWireId") or "").strip()
            return f"{model_id}/{effort_id}" if effort_id else model_id
    summary = _read_json(directory / "summary.json")
    if isinstance(summary, dict):
        usage = (summary.get("mainAgent") or {}).get("modelUsage")
        if isinstance(usage, list) and usage and isinstance(usage[0], dict) and usage[0].get("model"):
            return str(usage[0]["model"])
    return None


def prepare(copies: list[Path], check: bool) -> bool:
    """权限与项目信任随每次启动经 `--brave --trust-project` 传入，无需改写共享信任库。"""
    return True


def queue_into(session_id: str, message: str, alive) -> bool:
    """稳定版 Junie CLI 没有往活会话里投消息的命令。"""
    return False


def sandbox_warning(session_id: str | None) -> str | None:
    """权限每次启动时经命令行给定（见 `configured`）；末轮失败时给出简短告警。"""
    if failed_at(session_id) is None:
        return None
    directory = session_dir(session_id)
    tasks = _read_json(directory / "tasks.json") if directory else None
    if isinstance(tasks, list) and tasks and isinstance(tasks[-1], dict):
        summary = str(tasks[-1].get("outcomeSummary") or "").strip().splitlines()[:1]
        if summary:
            return f"末轮执行失败：{summary[0][:120]}"
    return "末轮执行失败（FAILED）；检查会话日志或重派"
