"""门铃：写的、装的、听的都在这一处。

- 写：执行方 push 由 bare 仓库的 `post-receive`（`HOOK`）写一行；常驻验证经 `ring()` 写一行。
- 装：`install_hook()`；文件名只经 `bell_path()` 取。
- 听：本模块的命令行；执行方一 push 就打印一行，同时按固定周期敲心跳，响铃后继续监听。

一次 push 一行。**这里跟那个 hook 守同一条规矩：不做判断。** 只报「哪条分支动了」
「该查一次了」，做完没做完由 `shiftboss.inbox list` 从分支上的任务书现算。
漏一响只影响快慢，不影响对错——refs 本身才是那份持久事件日志。

从**当前文件末尾**开始盯，不回放历史：历史该用 `shiftboss.inbox list` 看，
那条路不依赖任何会话记得什么。

用法：

    shiftboss bell
    shiftboss bell --path <门铃文件> --heartbeat-minutes 0
"""

from __future__ import annotations
from shiftboss.paths import project_root

import argparse
import contextlib
import io
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil

# **盯一个文件用轮询，不用目录变更通知。** 一次 `os.stat` 是几十微秒，一秒一次
# 一天不到四秒 CPU；而变更通知那条路会在缓冲区溢出或句柄失效后静默作废——
# 「以为在听、其实早聋了」是这里最坏的坏法，因为它和「没人 push」长得一模一样。
POLL_SECONDS = 1.0
MODULE = "shiftboss.doorbell"
# 两种起法都算监听器：`python -m shiftboss.doorbell` 与 `shiftboss bell` 命令。
LISTENER_MODULES = (MODULE,)
BELL_NAME = "bell.log"
BELL_STATE_NAME = "bell-state.json"
MAX_RING_HISTORY = 20


HOOK = r'''"""门铃：执行方 push 完在这里敲一下，好让活着的会话立刻知道，而不用等轮询。

**这个 hook 不许做判断。** 「做完没有」由 `shiftboss.inbox` 从分支上的任务书现算——
refs 本身就是持久事件日志，门铃丢了只影响快慢，不影响对错。所以这里只记
「哪条分支动了」，且**无论如何 exit 0**：通知的 bug 绝不能挡住交付。
"""

import os
import sys
from datetime import datetime, timezone

try:
    bell = BELL_PATH
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = []
    for row in sys.stdin:
        parts = row.split()
        if len(parts) != 3:
            continue
        _old, new, ref = parts
        if not ref.startswith("refs/heads/codex/") or set(new) == {"0"}:
            continue
        lines.append(f"{stamp} {ref[len('refs/heads/'):]}\n")
    if lines:
        with open(bell, "a", encoding="utf-8", newline="") as handle:
            handle.write("".join(lines))
except BaseException:
    pass
'''


def install_hook(git_dir: Path) -> None:
    """把门铃装进 origin。hook 不进 git，所以装它的动作要是代码，不能是备忘。

    听这个门铃的是 `shiftboss.doorbell`。
    **派的是 TUI，执行方进程不会自己退出**，所以 `push` 才是那个要盯的时间点。
    """
    path = git_dir / "hooks" / "post-receive"
    from shiftboss.bootstrap import python_hook, write_hook
    # 控制目录可由 shiftboss.toml 改到别处，hook 不读配置，所以装的时候把门铃的绝对路径写进去。
    write_hook(python_hook(path, HOOK.replace("BELL_PATH", repr(str(bell_path(git_dir))))))
    print(f"门铃装好：{path}")


def ring(git_dir: Path, message: str) -> None:
    """常驻验证敲门铃：与 hook 写同一个文件，同一种读法。"""
    with bell_path(git_dir).open("a", encoding="utf-8") as handle:
        stamp = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        handle.write(f"{stamp} verification {message}\n")


def bell_path(git_dir: Path) -> Path:
    """门铃文件：写的（hook 与常驻验证）与听的都只经这一处取名。"""
    from shiftboss.config import control_dir
    return control_dir(Path(git_dir)) / BELL_NAME


def default_path() -> Path:
    """门铃在 origin 里。**位置从仓库配置读，不写死**——改目录层级时写死的那份会指到
    仓库外面，返回空，然后在第一次用到它的地方才报错。"""
    repo = project_root()
    from shiftboss.paths import origin_path
    path = origin_path(repo)
    if path is None:
        raise SystemExit(f"在 {repo} 读不到本机 remote.origin，不知道去哪儿盯")
    return bell_path(path)


def watched_path(proc: psutil.Process, fallback: Path) -> Path | None:
    """另一个监听器盯的是哪个门铃：命令行给了 `--path` 用它；否则优先按该进程自己的 cwd 推导。"""
    try:
        argv = proc.cmdline()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None
    for flag in ("--path", "-Path"):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 < len(argv):
                return Path(argv[i + 1])
    try:
        cwd = Path(proc.cwd())
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return fallback
    from shiftboss.paths import origin_path
    try:
        origin = origin_path(cwd)
    except Exception:
        origin = None
    return bell_path(origin) if origin is not None else fallback


def rival_listeners(path: Path, fallback: Path, *, include_current: bool = False) -> list[psutil.Process]:
    """**只挤掉盯同一个门铃的。** 判据是它盯的那个文件，不是命令行里有没有
    `doorbell` 这个词——按词判会让临时 `--path` 起的监听器把生产那个一起杀掉，
    而它们盯的是另一个文件、另一把锁，根本不冲突。

    监听器是参数恰为模块名或脚本路径的那个进程；把整条命令串成一个参数的外壳（含本进程的祖先）不算。"""
    # 换监听器时排除本进程及祖先，避免杀掉启动器；状态查询须包含它们，
    # 门铃启动的 brief 同样要看到正在监听的祖先进程。
    me = set() if include_current else {os.getpid(), *(p.pid for p in psutil.Process().parents())}
    out = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        if proc.pid in me:
            continue
        argv = proc.info.get("cmdline") or []
        if "--detach" in argv:
            continue  # 后台启动器不持门铃锁，不作为待替换的监听器。
        names = [a.replace("\\", "/") for a in argv]
        is_listener = (any(a in LISTENER_MODULES or a.endswith("shiftboss/doorbell.py")
                           for a in names)
                       or (len(names) > 1 and any(a.endswith(("shiftboss", "shiftboss.exe", "shiftboss-script.py")) for a in names)
                           and "bell" in names))
        if not is_listener:
            continue
        theirs = watched_path(proc, fallback)
        if theirs and _same_file(theirs, path):
            out.append(proc)
    return out


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def listening(path: Path | None = None) -> bool:
    """这一刻有没有监听器盯着这个门铃。

    **判据与挤锁那条完全相同**（`rival_listeners`：盯的是哪个文件，不是命令行里有没有
    `doorbell` 这个词），免得两处各自判活、答案还不一样。
    """
    fallback = default_path()
    try:
        return bool(rival_listeners(path or fallback, fallback, include_current=True))
    except Exception:
        return True          # 判不了就别报警，宁可不说也不误报


def lock_nowait(handle) -> None:
    """不等待地独占锁住文件，抢不到抛 OSError；锁随进程释放。"""
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def acquire(lock_path: Path, path: Path, fallback: Path):
    """独占锁：**后来的挤掉先来的。**

    同一时刻只许一个监听器，否则一次 push 会唤醒好几个会话，它们各自去核对、
    各自去合并同一份活。

    **为什么是后来者赢：** 锁随进程释放，前提是持锁进程跟着会话一起死。会话被强行
    拆掉时它会活下来，于是锁被一个没人管的孤儿占着，新会话永远挂不上门铃。正常情况下
    先起的那个更可能已经是孤儿——真正还开着的会话不会去重挂门铃。所以抢不到就把占着的
    杀掉再抢。代价是万一那个会话真的还开着，它会失去门铃，**那只影响快慢**：
    它开工跑的 `shiftboss.inbox list` 不依赖门铃。
    """
    for attempt in (1, 2):
        handle = open(lock_path, "a+b")
        try:
            lock_nowait(handle)
            return handle
        except OSError:
            handle.close()
            if attempt == 2:
                say("杀掉占锁进程之后仍然抢不到门铃，这个会话不监听。")
                say("用 shiftboss.inbox list 手查，不会漏。")
                raise SystemExit(0)
            rivals = rival_listeners(path, fallback)
            for proc in rivals:
                say(f"挤掉先前的监听器：PID {proc.pid}")
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except (psutil.NoSuchProcess, psutil.AccessDenied,
                        psutil.TimeoutExpired) as err:
                    say(f"  杀不掉（{type(err).__name__}）")
            if not rivals:
                say("锁被占着但找不到监听器进程；再试一次。")
            time.sleep(0.5)
    raise SystemExit(0)


def say(text: str) -> None:
    print(text, flush=True)


# 不叫醒派活方的行：全绿的验证、红数与上一份相同的验证（上一份已响过），以及派活方自己 `verify claim` 回响的认领。
# 巡检的红页逐页记进门铃但不叫醒：一遍可能上百页，派活方醒来时按 `shiftboss patrol status` 成批归因。
GREEN = re.compile(r"verification (?:[0-9a-f]{40} red=(?:0 |\d+ delta=0(?:;|$))|claimed |patrol red )")


def drain(path: Path, offset: int, ignore_green: bool = False) -> tuple[int, bool]:
    """把 `offset` 之后新长出来的字节读出来，一行一条；返回新的 offset 与响没响。

    `ignore_green` 时全绿、红数未变的验证行与认领回响照样打印，但不算响：那一行没有要派活方做的新事。
    """
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return offset, False
    if size < offset:          # 被截断过就从头来
        offset = 0
    if size == offset:
        return offset, False
    with path.open("rb") as handle:
        handle.seek(offset)
        blob = handle.read(size - offset)
    offset += len(blob)
    rang = False
    for line in blob.decode("utf-8", "replace").splitlines():
        if line.strip():
            say(f"门铃 {line.strip()}")
            rang = rang or not (ignore_green and GREEN.search(line))
    return offset, rang


def say_stalled() -> None:
    """每次通知都顺带检查全部挂住的线，不等下一个固定心跳周期。"""
    try:
        from shiftboss.inbox import origin_git_dir, stalled_lines, survey, STALE_HOURS, humanize
        repo = project_root()
        git_dir = origin_git_dir(repo)
        live = {row["name"]: row for row in survey(repo, git_dir)}
        rows = stalled_lines(repo, git_dir, live)
    except Exception:
        return
    if not rows:
        return
    say(f"⚠ 挂住超过 {STALE_HOURS:g} 小时的 {len(rows)} 条（门铃响一次报一次）：")
    for name, age, copy, signs in rows:
        say(f"    {name}（{copy}）：已 {humanize(age)}；{signs}")
    say("    逐条试派一次（`shiftboss dispatch <名字>` 会判断会话停没停），不凭状态列认定还在干；")
    say("    试派被拒（判为还在做本轮）的，多是执行方报错中断却没停在等输入，用 `shiftboss dispatch <名字> --recover` 投「继续」接回。")


def say_puzzles() -> None:
    """门铃响一次，就把未结的困惑报一次，派活方当即试一下（用户定）。

    困惑多是网络波动、偶发失败这类隔一会儿就可能好的事；等定时待办才重试会白等。
    读不到登记时静默跳过，不拦门铃。
    """
    try:
        from shiftboss import decisions
        puzzles = decisions.pending(project_root(), kind="puzzle")
    except Exception:
        return
    if not puzzles:
        return
    say(f"困惑未结 {len(puzzles)} 条（门铃响一次报一次）：逐条当即试一下，好了 `shiftboss puzzle --resolve <编号> <原因与处理>`")
    for line in decisions.summary_lines(puzzles):
        say(f"    {line}")


def _event_time(line: str) -> float | None:
    """门铃一行开头的时刻（epoch 秒）。hook 写 UTC 带 `Z`，`ring()` 与心跳写本地无时区。"""
    try:
        moment = datetime.fromisoformat(line.split(" ", 1)[0].replace("Z", "+00:00"))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.astimezone()).timestamp()


# 推荐的重挂命令只在这里写一处。**心跳必须短于宿主的后台时限**：Claude Code 的后台命令
# 默认满 30 分钟即被结束，起门铃时把时限设为 6 小时（`timeout` 21600000，工作区 settings 的
# BASH_MAX_TIMEOUT_MS 把上限抬到 6 小时）；超过时限的心跳永远等不到。
# 心跳固定每 50 分钟一次：不因推送或其他通知顺延；监听器响铃后持续运行。
HEARTBEAT_MINUTES = 50


def rearm_command(env: dict[str, str] | os._Environ[str] | None = None) -> str:
    source = os.environ if env is None else env
    if source.get("CODEX_THREAD_ID") or source.get("CODEX_SESSION_ID"):
        return f"shiftboss bell --detach --ignore-green --heartbeat-minutes {HEARTBEAT_MINUTES}"
    if source.get("ANTIGRAVITY_CONVERSATION_ID") or source.get("ANTIGRAVITY_AGENT"):
        return (f"shiftboss bell --once --ignore-green --heartbeat-minutes {HEARTBEAT_MINUTES}"
                "（单独一条后台 run_command，WaitMsBeforeAsync=500）")
    return f"shiftboss bell --ignore-green --heartbeat-minutes {HEARTBEAT_MINUTES}（单独一条后台命令）"


REARM_COMMAND = rearm_command()


def heartbeat_schedule_path(path: Path) -> Path:
    return path.with_name(path.name + ".heartbeat.json")


def heartbeat_schedule(path: Path, minutes: int | None = None,
                       started: float | None = None) -> tuple[float, float]:
    """固定周期的起点持久保存；普通事件不改它，监听器重启也不重新计时。"""
    from shiftboss.state import read_state, write_state
    started = time.time() if started is None else started
    state = read_state(heartbeat_schedule_path(path))
    seconds = max(0, minutes) * 60 if minutes is not None else state.get("seconds", HEARTBEAT_MINUTES * 60)
    if state.get("seconds") == seconds and isinstance(state.get("anchor"), (int, float)):
        return state["anchor"], seconds
    anchor = started
    # 首次升级沿用最近的心跳；推送、合入和验证行均不能作为周期起点。
    if path.exists():
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - 65536))
            lines = handle.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            if line.split()[-1:] == ["heartbeat"]:
                stamp = _event_time(line)
                if stamp is not None:
                    anchor = stamp
                    break
    if minutes is not None:
        write_state(heartbeat_schedule_path(path), {"anchor": anchor, "seconds": seconds})
    return anchor, seconds


def next_heartbeat_at(anchor: float, seconds: float, now: float) -> float | None:
    if seconds <= 0:
        return None
    return anchor + (max(0, int((now - anchor) // seconds)) + 1) * seconds


def mark_path(path: Path) -> Path:
    return path.with_name(path.name + ".read")


def read_mark(path: Path) -> int:
    """从上一个监听器读到的位置接着读，不从文件末尾起。

    `--once` 响一次就退出，到派活方重挂之间长出来的行没人听；从末尾起就把它们漏了。
    没有记号（第一次挂）才从末尾起。
    """
    size = path.stat().st_size if path.exists() else 0
    try:
        mark = int(mark_path(path).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return size
    return mark if 0 <= mark <= size else 0


def write_mark(path: Path, offset: int) -> None:
    try:
        mark_path(path).write_text(str(offset), encoding="ascii")
    except OSError:
        pass


def bell_state_path(path: Path) -> Path:
    return path.parent / BELL_STATE_NAME


def unread_events(path: Path, *, ignore_green: bool = True) -> list[str]:
    """只读检查 `bell.log` 游标之后尚未被消费的有效门铃事件（不推进游标）。"""
    if not path.is_file():
        return []
    offset = read_mark(path)
    try:
        size = path.stat().st_size
        if size <= offset:
            return []
        with path.open("rb") as handle:
            handle.seek(offset)
            blob = handle.read(size - offset)
    except OSError:
        return []
    events = []
    for raw in blob.decode("utf-8", "replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if ignore_green and GREEN.search(line):
            continue
        events.append(line)
    return events


def record_bell_state(path: Path, *, ring_entry: dict | None = None, **updates) -> None:
    """在 `control/bell-state.json` 维护门铃监听状态、游标与最近响铃事件台账，防宿主丢唤醒通知。"""
    import json
    state_file = bell_state_path(path)
    try:
        existing = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
        if not isinstance(existing, dict):
            existing = {}
    except (OSError, ValueError):
        existing = {}
    history = list(existing.get("recent_rings") or [])
    if ring_entry is not None:
        history.append(ring_entry)
        history = history[-MAX_RING_HISTORY:]
        existing["last_ring"] = ring_entry
        existing["recent_rings"] = history
    existing.update(updates)
    existing["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        tmp = state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(state_file)
    except OSError:
        pass


def ring_ripe_todos(path: Path) -> None:
    """待办条件刚满足时往门铃文件写一行，叫醒派活方去做；每条只敲一次。"""
    from shiftboss import todo
    from shiftboss.paths import project_root
    from shiftboss.verify import origin
    try:
        repo = project_root()
        remote = origin(repo)
    except (ValueError, RuntimeError):
        return
    from shiftboss import config
    if not config.automation("todo_bell", repo):
        return
    for item in todo.ripe(repo, remote):
        with path.open("a", encoding="utf-8") as bell:
            bell.write(f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} todo {item['id']} 可做：{item['text']}\n")


def ring_idle_audit(path: Path) -> None:
    """门铃每响一次核一次空闲；连续两次无事可做且 main 已前进时，写一行提议全项目审查。"""
    from shiftboss import idle_audit
    from shiftboss.paths import project_root
    from shiftboss.verify import origin
    try:
        line = idle_audit.observe(origin(project_root()))
    except (ValueError, RuntimeError, OSError):
        return
    if line:
        with path.open("a", encoding="utf-8") as bell:
            bell.write(f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")


def watch(path: Path, heartbeat_minutes: int, fallback: Path, once: bool = False,
          ignore_green: bool = False, notify=None, ready=None) -> int:
    lock_path = path.parent / "bell.lock"
    if not path.parent.exists():
        raise SystemExit(f"门铃所在目录不存在：{path.parent}")
    handle = acquire(lock_path, path, fallback)
    started = time.time()
    try:
        anchor, heartbeat_seconds = heartbeat_schedule(path, heartbeat_minutes, started)
        due = next_heartbeat_at(anchor, heartbeat_seconds, started)
        next_heartbeat = None if due is None else time.monotonic() + due - time.time()
        offset = read_mark(path)
        write_mark(path, offset)
        record_bell_state(
            path,
            status="listening",
            pid=os.getpid(),
            once=bool(once),
            ignore_green=bool(ignore_green),
            heartbeat_minutes=heartbeat_minutes,
            offset=offset,
            started_at=datetime.fromtimestamp(started).astimezone().isoformat(timespec="seconds"),
            next_heartbeat_at=(datetime.fromtimestamp(due).astimezone().isoformat(timespec="seconds")
                               if due is not None else None),
        )
        if ready:
            ready()
        while True:
            if notify:
                from shiftboss.state import require_dispatcher
                require_dispatcher()
            # 先独立判定周期，再读取事件；持续有推送也不能饿死心跳。
            now = time.monotonic()
            if next_heartbeat is not None and now >= next_heartbeat:
                with path.open("a", encoding="utf-8") as bell:
                    bell.write(f"{datetime.now().strftime('%Y-%m-%dT%H:%M:%S')} heartbeat\n")
                # 跳过阻塞期间错过的周期，保持原相位，不补发一串过期心跳。
                next_heartbeat += (int((now - next_heartbeat) // heartbeat_seconds) + 1) * heartbeat_seconds
            ring_ripe_todos(path)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                next_offset, rang = drain(path, offset, ignore_green)
            if rang:
                event = output.getvalue().rstrip()
                with contextlib.redirect_stdout(output):
                    say_stalled()
                    say_puzzles()
                if notify:
                    try:
                        notify(event)
                    except (OSError, subprocess.SubprocessError) as exc:
                        say(f"门铃投递失败，保留游标稍后重试：{exc}")
                        time.sleep(10)
                        continue
                say(output.getvalue().rstrip())
                previous_offset = offset
                offset = next_offset
                write_mark(path, offset)
                record_bell_state(
                    path,
                    offset=offset,
                    ring_entry={
                        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "pid": os.getpid(),
                        "offset_before": previous_offset,
                        "offset_after": offset,
                        "events": [line.removeprefix("门铃 ").strip()
                                   for line in event.splitlines() if line.strip()],
                    },
                )
                ring_idle_audit(path)
                if once:
                    return 0
            else:
                if output.getvalue().strip():
                    say(output.getvalue().rstrip())
                offset = next_offset
                write_mark(path, offset)
            time.sleep(POLL_SECONDS)
    finally:
        record_bell_state(
            path,
            status="idle",
            pid=os.getpid(),
            offset=read_mark(path),
            last_exit_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        )
        handle.close()


def codex_notifier(session_id: str, home: Path, report: Path):
    """通知只写发生的事件；处理动作由工作流文档规定。"""
    from shiftboss.state import write_state
    from shiftboss.workers.codex import resolve_codex

    def notify(event: str) -> None:
        events = []
        for line in event.splitlines():
            text = re.sub(r"^门铃 \S+ (?:verification )?", "", line)
            if text.startswith("codex/"):
                text = "分支已推送：" + text
            elif text.startswith("automerged "):
                text = "已自动合入：" + text.removeprefix("automerged ")
            events.append(text)
        message = "ShiftBoss 门铃：\n" + "\n".join(events)
        result = subprocess.run([str(resolve_codex()), "queue", "--thread", session_id,
                                 "--message", message],
                                env={**os.environ, "CODEX_HOME": str(home)},
                                capture_output=True, text=True, encoding="utf-8", timeout=30)
        status = {"pid": os.getpid(), "session": session_id, "codex_home": str(home),
                  "at": datetime.now().isoformat(), "event": event,
                  "status": "queued" if result.returncode == 0 else "failed",
                  "result": (result.stdout + result.stderr).strip()}
        write_state(report, status)
        result.check_returncode()

    return notify


def detach(path: Path, args) -> int:
    from shiftboss import native
    from shiftboss.state import current_session_id
    from shiftboss.workers.codex import user_home
    session_id = current_session_id()
    if not session_id or not (os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID")):
        raise SystemExit("--detach 需要从 Codex 甲方 TUI 运行，以取得通知目标会话号")
    argv = [sys.executable, "-B", "-m", MODULE, "--path", str(path),
            "--heartbeat-minutes", str(args.heartbeat_minutes),
            "--notify-thread", session_id, "--codex-home", str(user_home())]
    if args.ignore_green:
        argv.append("--ignore-green")
    pid = native.spawn(argv, str(project_root()))
    from shiftboss.state import read_state
    report = path.parent / "bell-notify.json"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = read_state(report)
        if status.get("pid") == pid and status.get("status") in ("listening", "queued"):
            break
        time.sleep(0.1)
    else:
        raise SystemExit(f"门铃后台进程未确认就绪：PID {pid}；检查 {path.parent / 'bell-listener.log'}")
    print(f"门铃已 detach：PID {pid}，通知甲方会话 {session_id}。")
    print(f"投递报告：{path.parent / 'bell-notify.json'}；运行日志：{path.parent / 'bell-listener.log'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--path", type=Path, default=None,
                        help="门铃文件；默认取控制目录里的 bell.log")
    parser.add_argument("--heartbeat-minutes", type=int, default=HEARTBEAT_MINUTES,
                        help="固定心跳周期（分钟），推送等事件不重置计时；默认持续监听，0 表示关闭心跳")
    parser.add_argument("--once", action="store_true",
                        help="响一次（门铃或心跳）就退出，供后台等待一次事件")
    parser.add_argument("--ignore-green", action="store_true",
                        help="全绿的验证行照样打印但不算响，不叫醒派活方")
    parser.add_argument("--detach", action="store_true", help="后台持续监听，响铃时定向通知当前 Codex 甲方 TUI")
    parser.add_argument("--notify-thread", help=argparse.SUPPRESS)
    parser.add_argument("--codex-home", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    from shiftboss.state import require_dispatcher
    require_dispatcher()
    fallback = default_path()
    path = (args.path or fallback).resolve()
    if args.detach:
        if args.once or args.notify_thread:
            parser.error("--detach 持续监听，不与 --once 或 --notify-thread 共用")
        return detach(path, args)
    if args.notify_thread:
        if not args.codex_home:
            parser.error("--notify-thread 需要 --codex-home")
        from shiftboss.state import write_state
        report = path.parent / "bell-notify.json"
        write_state(report, {"pid": os.getpid(), "session": args.notify_thread,
                             "codex_home": str(args.codex_home), "status": "starting"})
        notify = codex_notifier(args.notify_thread, args.codex_home, report)
        def ready():
            write_state(report, {"pid": os.getpid(), "session": args.notify_thread,
                                 "codex_home": str(args.codex_home), "status": "listening"})
        with (path.parent / "bell-listener.log").open("a", encoding="utf-8", buffering=1) as log:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                return watch(path, args.heartbeat_minutes, fallback, args.once, args.ignore_green, notify, ready)
    try:
        return watch(path, args.heartbeat_minutes, fallback, args.once,
                     args.ignore_green)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
