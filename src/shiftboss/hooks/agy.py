"""Antigravity CLI (`agy`) 甲方生命周期钩子与安装入口。

Antigravity 的 hooks.json 与 Claude Code / Codex 有三处差异：
1. 顶层按具名 hook 对象组织（放在工作区 `.agents/hooks.json`）；
2. stdin JSON 使用 camelCase（`conversationId`、`hookEventName`、`toolCall`、`lastUserInput` 等）；
3. 所有事件都通过 stdout 返回 JSON：
   - `PreToolUse`：`{"decision": "allow"|"deny", "reason": ...}`
   - `SessionStart`：`{"injectSteps": ...}`
   - `PostInvocation`：`{"injectSteps": [...], "terminationBehavior": ""|"force_continue"}`
     （在最终回复结束时运行 `show_brief`、落盘 `control/BRIEF.md` 兜底及本地状态快照，并在出现新增「该你处理」项时拦停；
     Antigravity CLI TUI 不支持直接向用户展示钩子简报，不强求 CLI 输出，放行时不向模型轨迹重复注入简报以免膨胀上下文）
   - `Stop`：`{"decision": "continue"|"allow", "reason": ...}`（作为兜底）

本模块复用现有 ShiftBoss 守卫、上下文刷新、自动恢复与简报逻辑，不复制规则本身。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

MODULE = "shiftboss.hooks.agy"
HOOK_NAME = "shiftboss-dispatcher"
SESSION_ENV = "ANTIGRAVITY_CONVERSATION_ID"
MAX_BELL_WAIT_MS = 1000
TRANSCRIPT_TAIL_BYTES = 131072

AGY_BELL_ADVICE = (
    "Antigravity 甲方挂门铃要单独一条后台 run_command，并用 `--once` 在响铃时退出唤醒：\n"
    "    CommandLine: cd <项目根> && shiftboss bell --once --ignore-green --heartbeat-minutes 50\n"
    "    WaitMsBeforeAsync: 500，IsDaemon: false\n"
    "不要折进带 &、;、|、重定向的复合命令，也不要去掉 `--once`（持续不退出的进程无法靠退出唤醒 agy）。"
)


def _in_dispatcher_workspace(repo: Path, cwd: object) -> bool:
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        resolved = Path(cwd).resolve()
    except OSError:
        return False
    return resolved in (repo, repo.parent)


def _dispatcher_owner(repo: Path) -> str | None:
    from shiftboss.config import control_dir
    from shiftboss.inbox import origin_git_dir
    from shiftboss.state import DISPATCHER_NAME, read_state
    try:
        owner = read_state(control_dir(origin_git_dir(repo), repo) / DISPATCHER_NAME).get("session")
    except SystemExit:
        return None
    return owner if isinstance(owner, str) and owner else None


def default_state_dir(repo: Path) -> Path:
    """钩子运行日志、认领历史与简报快照统一收拢进 `control/hooks/agy/`，不再散落到 `.agents/`。"""
    from shiftboss.config import control_dir
    from shiftboss.inbox import origin_git_dir
    try:
        return control_dir(origin_git_dir(repo), repo) / "hooks" / "agy"
    except (SystemExit, ValueError, OSError):
        return (repo.parent / ".agents").resolve()


def _claim_file(state_dir: Path) -> Path:
    return state_dir / "shiftboss-agy-claims.json"


def _snapshot_file(state_dir: Path) -> Path:
    return state_dir / "shiftboss-stop-brief.json"


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _record_stop(directory: Path, payload: dict, stage: str, **details) -> None:
    entry = {
        "at": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "conversationId": payload.get("conversationId"),
        "cwd": payload.get("cwd"),
        "hookEventName": payload.get("hookEventName"),
        "terminationReason": payload.get("terminationReason"),
        "continuationActive": bool(payload.get("continuationActive")),
        **details,
    }
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "shiftboss-stop-runs.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _latest_planner_response(transcript_path: object) -> tuple[int | None, bool | None]:
    """从 transcript.jsonl 尾部读取最近一条 PLANNER_RESPONSE：返回 (step_index, has_tool_calls)。"""
    if not isinstance(transcript_path, str) or not transcript_path:
        return None, None
    path = Path(transcript_path)
    if not path.is_file():
        return None, None
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > TRANSCRIPT_TAIL_BYTES:
                handle.seek(size - TRANSCRIPT_TAIL_BYTES)
                handle.readline()  # 丢弃截断的首行
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None, None
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            step = json.loads(raw)
        except ValueError:
            continue
        if isinstance(step, dict) and step.get("type") == "PLANNER_RESPONSE":
            idx = step.get("step_index")
            has_tools = bool(step.get("tool_calls"))
            return (idx if isinstance(idx, int) else None), has_tools
    return None, None


def _should_claim(state_dir: Path, session_id: str, payload: dict, owner: str | None) -> bool:
    last_input = payload.get("lastUserInput")
    if not isinstance(last_input, str) or not last_input.strip():
        return False
    if last_input.lstrip().startswith("ShiftBoss 门铃"):
        return False
    if not owner:
        return True
    if owner == session_id:
        return False
    # 另一会话成为当前甲方后，只有本会话收到新的用户输入（或首次见到）才接管派活权；
    # 避免旧会话被后台任务/门铃唤醒且无新用户输入时误抢派活权。
    history = _read_json(_claim_file(state_dir))
    previous = history.get(session_id)
    current_marker = {
        "lastUserInput": last_input,
        "initialNumSteps": payload.get("initialNumSteps"),
    }
    return previous != current_marker


def _remember_claim(state_dir: Path, session_id: str, payload: dict) -> None:
    claim_path = _claim_file(state_dir)
    history = _read_json(claim_path)
    history[session_id] = {
        "lastUserInput": str(payload.get("lastUserInput") or ""),
        "initialNumSteps": payload.get("initialNumSteps"),
    }
    try:
        _write_json_atomic(claim_path, history)
    except OSError:
        pass


def bell_standalone_agy(args: dict) -> str | None:
    """检查 Antigravity `run_command` 挂门铃的正确形态。"""
    from shiftboss.hooks import bell_standalone
    command = str(args.get("CommandLine") or "")
    if not bell_standalone.BELL.search(command) or "--help" in command:
        return None
    if not bell_standalone.STANDALONE.match(command):
        return "门铃折进了复合命令"
    if "--once" not in command.split():
        return "Antigravity 门铃缺少 --once（无法在响铃时退出唤醒）"
    if args.get("IsDaemon"):
        return "Antigravity 门铃不应设 IsDaemon=true（应由 --once 退出唤醒）"
    wait_ms = args.get("WaitMsBeforeAsync")
    if not isinstance(wait_ms, (int, float)) or wait_ms > MAX_BELL_WAIT_MS:
        return f"Antigravity 门铃的 WaitMsBeforeAsync 应 <= {MAX_BELL_WAIT_MS} 以便立即后台化"
    return None


def _run_show_brief(repo: Path, state_dir: Path, payload: dict) -> tuple[dict | None, dict | None]:
    """运行 `shiftboss.hooks.show_brief`，返回 (response, error_dict)。"""
    command_output = {}
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "shiftboss.hooks.show_brief"],
            input=json.dumps(payload),
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=150,
        )
        command_output = {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        if result.returncode:
            raise RuntimeError(f"简报命令退出 {result.returncode}")
        brief_resp = json.loads(result.stdout)
        text = brief_resp.get("systemMessage") if isinstance(brief_resp, dict) else None
        if not isinstance(text, str) or not text:
            raise ValueError("简报命令没有返回完整 systemMessage")
        return brief_resp, None
    except subprocess.TimeoutExpired as exc:
        err = {
            "at": datetime.now(timezone.utc).isoformat(),
            "reason": f"简报生成超过 {exc.timeout} 秒",
            "timeout": exc.timeout,
        }
    except Exception as exc:
        err = {
            "at": datetime.now(timezone.utc).isoformat(),
            "reason": f"{type(exc).__name__}: {exc}",
            **command_output,
        }
    error_path = state_dir / "shiftboss-stop-last-error.json"
    try:
        _write_json_atomic(error_path, err)
        _record_stop(state_dir, payload, "failed", reason=err["reason"], error_file=str(error_path))
    except OSError:
        pass
    err["error_file"] = str(error_path)
    return None, err


def _emit_context_refresh(repo: Path, session_id: str, event: str) -> dict:
    from shiftboss.config import control_dir
    from shiftboss.hooks import context_refresh
    from shiftboss.inbox import origin_git_dir
    from shiftboss.state import write_state
    directory = control_dir(origin_git_dir(repo), repo)
    context, record = context_refresh.build(repo, directory)
    context_path = context_refresh.write_context_file(directory, context)
    record.update(
        event=event,
        host="agy",
        session=session_id,
        at=datetime.now(timezone.utc).isoformat(),
        status="emitted",
        contextFile=str(context_path),
    )
    write_state(directory / "context-refresh.json", record)
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": context,
                }
            }
        ]
    }


def _detect_interrupted_bell(repo: Path) -> dict | None:
    """检测服务重启/异常中断导致的后台门铃意外消失（bell-state 为 listening 但监听进程已不在）。"""
    from shiftboss import doorbell
    from shiftboss.config import control_dir
    from shiftboss.inbox import origin_git_dir
    from shiftboss.state import read_state, write_state
    try:
        directory = control_dir(origin_git_dir(repo), repo)
    except (SystemExit, ValueError, OSError):
        return None
    state_path = directory / doorbell.BELL_STATE_NAME
    bell_state = read_state(state_path)
    if bell_state.get("status") != "listening":
        return None
    bell_file = directory / doorbell.BELL_NAME
    if doorbell.rival_listeners(bell_file, bell_file, include_current=True):
        return None
    dead_pid = bell_state.get("pid")
    hb = bell_state.get("heartbeat_minutes")
    hb_val = hb if isinstance(hb, int) and hb >= 0 else 50
    updated = dict(bell_state, status="interrupted", interrupted_detected_at=datetime.now(timezone.utc).isoformat())
    try:
        write_state(state_path, updated)
    except OSError:
        pass
    unread = doorbell.unread_events(bell_file, ignore_green=True)
    extra = f"；期间未读门铃事件 {len(unread)} 条（最近：{unread[-1]}）" if unread else ""
    msg = (
        f"ShiftBoss 会话恢复检测：后台门铃监听（原 PID {dead_pid}，心跳周期 {hb_val} 分钟）"
        f"在服务重启或会话中断后已停止{extra}。"
        f"请在本轮结束前使用 `--once --ignore-green --heartbeat-minutes {hb_val}` 重新挂起门铃。"
    )
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": msg,
                }
            }
        ]
    }


def handle_pre_invocation(repo: Path, state_dir: Path, payload: dict) -> dict:
    if not _in_dispatcher_workspace(repo, payload.get("cwd")):
        return {}
    from shiftboss.hooks import auto_recover
    from shiftboss.state import claim_dispatcher, payload_session_id
    session_id = payload_session_id(payload)
    if not session_id:
        return {}
    owner = _dispatcher_owner(repo)
    claimed = False
    if _should_claim(state_dir, session_id, payload, owner):
        previous_cwd = os.getcwd()
        try:
            os.chdir(repo)
            claim_dispatcher(session_id)
        finally:
            os.chdir(previous_cwd)
        _remember_claim(state_dir, session_id, payload)
        claimed = True
    elif owner == session_id and payload.get("lastUserInput"):
        _remember_claim(state_dir, session_id, payload)
    auto_recover.launch(repo, payload, session_env=SESSION_ENV)
    # 新会话接管派活权时，SessionStart 早于 PreInvocation 执行且因尚未持权而跳过；
    # 在首次接管的 PreInvocation 补注一次权威上下文，确保新会话第 1 轮即拿到 PHASE.md 与甲方核心规则。
    if claimed:
        return _emit_context_refresh(repo, session_id, "PreInvocation")
    if owner == session_id and payload.get("invocationNum", 0) == 0:
        interrupted = _detect_interrupted_bell(repo)
        if interrupted is not None:
            return interrupted
    return {}


def handle_session_start(repo: Path, payload: dict) -> dict:
    if not _in_dispatcher_workspace(repo, payload.get("cwd")):
        return {}
    from shiftboss.hooks import auto_recover
    from shiftboss.state import payload_session_id
    session_id = payload_session_id(payload)
    if not session_id or session_id != _dispatcher_owner(repo):
        return {}
    auto_recover.launch(repo, payload, session_env=SESSION_ENV)
    return _emit_context_refresh(repo, session_id, "SessionStart")


def handle_pre_tool_use(repo: Path, payload: dict) -> dict:
    if not _in_dispatcher_workspace(repo, payload.get("cwd")):
        return {"decision": "allow"}
    from shiftboss.state import payload_session_id
    session_id = payload_session_id(payload)
    owner = _dispatcher_owner(repo)
    if owner and session_id and session_id != owner:
        return {"decision": "allow"}
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict) or tool_call.get("name") != "run_command":
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}
    command = str(args.get("CommandLine") or "")
    cwd = str(payload.get("cwd") or os.getcwd())

    from shiftboss.hooks import merge_standalone, no_package_sync, no_session_probing, no_test_suites
    # 甲方直接维护 shiftboss 包仓库自身时，允许在包仓库内跑 shiftboss 单元测试；
    # 被管理项目（MMEditor）的测试套件、生成与打包照常拦截。
    in_package_repo = no_package_sync.inside(cwd, no_package_sync.PACKAGE_REPO) or any(
        no_package_sync.inside(m.group(1), no_package_sync.PACKAGE_REPO)
        for m in no_package_sync.CD.finditer(command)
    )
    checks = (
        (no_session_probing.offending(command), no_session_probing.ADVICE),
        (None if in_package_repo else no_test_suites.offending(command), no_test_suites.ADVICE),
        (merge_standalone.offending({"command": command}), merge_standalone.ADVICE),
        (
            no_package_sync.offending({"command": command}, cwd),
            "包仓库只本地提交，推送 GitHub 由用户决定；改包与改项目的命令分开发，等上一条返回再发下一条。",
        ),
        (bell_standalone_agy(args), AGY_BELL_ADVICE),
    )
    for hit, advice in checks:
        if hit is not None:
            return {"decision": "deny", "reason": f"{hit}：这条被工作流拦下了。\n{advice}"}
    return {"decision": "allow"}


def _sync_control_brief(repo: Path, text: str) -> None:
    """确保控制目录 `BRIEF.md` 同步落盘（作为所有 CLI 的统一文件记录兜底）。"""
    from shiftboss import brief, inbox
    try:
        brief.write_brief_file(inbox.origin_git_dir(repo), repo, text)
    except (OSError, SystemExit):
        pass


def handle_post_invocation(repo: Path, state_dir: Path, payload: dict) -> dict:
    """在最终回复（无 tool_calls）结束时，落盘 `control/BRIEF.md` 兜底并在新增待办时拦停一次。"""
    from shiftboss.state import payload_session_id
    session_id = payload_session_id(payload)
    owner = _dispatcher_owner(repo)
    if not _in_dispatcher_workspace(repo, payload.get("cwd")) or not owner or session_id != owner:
        return {}
    step_idx, has_tools = _latest_planner_response(payload.get("transcriptPath"))
    if has_tools is not False:
        # 仍在调工具或读不到最终回复时跳过，避免中间步刷屏；Stop 仍作兜底。
        return {}

    _record_stop(state_dir, payload, "post_invocation_received", stepIndex=step_idx)
    brief_resp, err = _run_show_brief(repo, state_dir, payload)
    if err is not None:
        notice = (f"ShiftBoss 简报失败：{err['reason']}。"
                  f"未取得完整简报，不能据此认定无待办。完整错误：{err['error_file']}")
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": notice,
                    }
                }
            ]
        }

    text = brief_resp["systemMessage"]
    previous = _read_json(_snapshot_file(state_dir))
    initial_steps = payload.get("initialNumSteps")
    already_continued_this_turn = (
        previous.get("conversationId") == session_id
        and previous.get("initialNumSteps") == initial_steps
        and bool(previous.get("continued"))
    )
    should_continue = brief_resp.get("decision") == "block" and not already_continued_this_turn
    snapshot = {
        "conversationId": session_id,
        "initialNumSteps": initial_steps,
        "handledStep": step_idx,
        "at": datetime.now(timezone.utc).isoformat(),
        "brief": text,
        "continued": should_continue,
        "brief_rendered": not should_continue,
    }
    _write_json_atomic(_snapshot_file(state_dir), snapshot)
    _write_text_atomic(state_dir / "shiftboss-last-brief.txt", text + "\n")
    _sync_control_brief(repo, text)
    if should_continue:
        reason = str(brief_resp.get("reason") or "收尾前先处理简报「该你处理」项。")
        _record_stop(state_dir, payload, "post_invocation_completed",
                     decision="force_continue", stepIndex=step_idx, has_brief=True)
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": f"{reason}\n\n{text}",
                    }
                }
            ],
            "terminationBehavior": "force_continue",
        }
    _record_stop(state_dir, payload, "post_invocation_completed",
                 decision="recorded", stepIndex=step_idx, has_brief=True)
    return {}


def handle_stop(repo: Path, state_dir: Path, payload: dict) -> dict:
    from shiftboss.state import payload_session_id
    _record_stop(state_dir, payload, "received")
    session_id = payload_session_id(payload)
    owner = _dispatcher_owner(repo)
    reason_enum = payload.get("terminationReason")
    if (not _in_dispatcher_workspace(repo, payload.get("cwd"))
            or not owner or session_id != owner
            or (reason_enum and reason_enum != "NO_TOOL_CALL")):
        _record_stop(state_dir, payload, "skipped")
        return {"decision": "allow"}

    # 若 PostInvocation 已对本条最终回复渲染了简报，不重复跑 show_brief。
    step_idx, _ = _latest_planner_response(payload.get("transcriptPath"))
    previous = _read_json(_snapshot_file(state_dir))
    if (step_idx is not None
            and previous.get("conversationId") == session_id
            and previous.get("handledStep") == step_idx
            and previous.get("brief_rendered")):
        _record_stop(state_dir, payload, "skipped_already_rendered", stepIndex=step_idx)
        return {"decision": "allow"}

    brief_resp, err = _run_show_brief(repo, state_dir, payload)
    if err is not None:
        if not payload.get("continuationActive"):
            return {
                "decision": "continue",
                "reason": (f"ShiftBoss 简报失败：{err['reason']}。"
                           f"未取得完整简报，不能据此认定无待办。完整错误：{err['error_file']}"),
            }
        return {"decision": "allow"}

    text = brief_resp["systemMessage"]
    should_continue = brief_resp.get("decision") == "block" and not payload.get("continuationActive")
    snapshot = {
        "conversationId": session_id,
        "handledStep": step_idx,
        "at": datetime.now(timezone.utc).isoformat(),
        "brief": text,
        "continued": should_continue,
        "brief_rendered": False,
    }
    _write_json_atomic(_snapshot_file(state_dir), snapshot)
    _sync_control_brief(repo, text)
    if should_continue:
        reason = str(brief_resp.get("reason") or "收尾前先处理简报「该你处理」项。")
        _record_stop(state_dir, payload, "completed", decision="continue", has_brief=True)
        return {"decision": "continue", "reason": f"{reason}\n\n{text}"}
    _record_stop(state_dir, payload, "completed", decision="allow", has_brief=True)
    return {"decision": "allow"}


def dispatch_event(repo: Path, state_dir: Path, payload: dict) -> dict:
    event = payload.get("hookEventName") or payload.get("hook_event_name")
    if event == "PreInvocation":
        return handle_pre_invocation(repo, state_dir, payload)
    if event == "SessionStart":
        return handle_session_start(repo, payload)
    if event == "PreToolUse":
        return handle_pre_tool_use(repo, payload)
    if event == "PostInvocation":
        return handle_post_invocation(repo, state_dir, payload)
    if event == "Stop":
        return handle_stop(repo, state_dir, payload)
    return {}


def hook_spec(repo: Path, state_dir: Path | None = None) -> dict:
    argv = [sys.executable, "-B", "-m", MODULE, "--repo", str(repo)]
    if state_dir is not None:
        argv += ["--state-dir", str(state_dir)]
    command = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
    return {
        "SessionStart": [{"type": "command", "command": command, "timeout": 15}],
        "PreInvocation": [{"type": "command", "command": command, "timeout": 15}],
        "PreToolUse": [
            {
                "matcher": "run_command",
                "hooks": [{"type": "command", "command": command, "timeout": 10}],
            }
        ],
        "PostInvocation": [{"type": "command", "command": command, "timeout": 180}],
        "Stop": [{"type": "command", "command": command, "timeout": 180}],
    }


def install(repo: Path, path: Path) -> bool:
    """幂等安装到工作区 `.agents/hooks.json`；保留所有无关具名 hook，运行态默认写入 `control/hooks/agy/`。"""
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("hooks.json 顶层必须是对象")
    before = json.dumps(data, sort_keys=True)
    data[HOOK_NAME] = hook_spec(repo.resolve())
    if json.dumps(data, sort_keys=True) == before:
        return False
    _write_json_atomic(path, data)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--install-hooks", type=Path, help="幂等安装到工作区 .agents/hooks.json")
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    if args.install_hooks:
        changed = install(repo, args.install_hooks)
        print("已安装 Antigravity 甲方钩子。" if changed else "Antigravity 甲方钩子已是当前配置。")
        return 0
    state_dir = args.state_dir.resolve() if args.state_dir else default_state_dir(repo).resolve()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            payload = {}
    except (ValueError, OSError):
        payload = {}
    response = dispatch_event(repo, state_dir, payload)
    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
