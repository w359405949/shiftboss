"""派活方状态摘要：支持 CLI 输出与控制目录 `BRIEF.md` 文件兜底两路记录。

能展示钩子输出的 CLI 直接显示 `shiftboss brief`；不支持直接展示的 CLI 不强求终端输出，统一由控制目录 `BRIEF.md` 原子落盘兜底。
"""
from __future__ import annotations

import re
import subprocess
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import psutil

from shiftboss import config, decisions, doorbell, inbox, phase, delivery_progress
from shiftboss.paths import project_root

BRIEF_NAME = "BRIEF.md"
_DEFAULT_CONTROL_DIR = config.control_dir
_DECISION_LINE_RE = re.compile(r"^- ([DEP]\d+)｜([^｜]+)｜(.+)$")
_OPTION_SPLIT_RE = re.compile(r"；(?=\d+\)\s)")


def format_brief_markdown(text: str) -> str:
    """将紧凑 CLI 简报排版为适合编辑器与 CommonMark 预览阅读的 `BRIEF.md`：
    1. 每个顶层 `【…】` 小节前留一行空行，避免被上一节的 `- …` 列表懒续行吞并或相邻小节挤成一段；
    2. 带多选项的待决事项拆为缩进子列表，避免单行过长难读。"""
    out: list[str] = []
    for raw in text.rstrip().splitlines():
        line = raw.rstrip()
        if not line:
            if out and out[-1] != "":
                out.append("")
            continue
        if line.startswith("【") and out and out[-1] != "":
            out.append("")
        match = _DECISION_LINE_RE.match(line)
        if match:
            ident, asked, rest = match.groups()
            parts = rest.split("｜")
            if len(parts) >= 2 and re.match(r"^1\)\s", parts[1]):
                question = parts[0]
                options = _OPTION_SPLIT_RE.split(parts[1])
                tail = f"｜{'｜'.join(parts[2:])}" if len(parts) > 2 else ""
                out.append(f"- **{ident}**｜{asked}｜{question}{tail}")
                for opt in options:
                    out.append(f"  - {opt.strip()}")
                continue
        out.append(line)
    while out and out[-1] == "":
        out.pop()
    return ("\n".join(out) + "\n") if out else ""


def write_brief_file(git_dir: Path, repo: Path, text: str) -> Path | None:
    """将完整简报按 Markdown 排版原子写入控制目录 `BRIEF.md`，作为各 CLI 的统一文件兜底；虚拟测试远端不落盘。"""
    if config.control_dir is _DEFAULT_CONTROL_DIR and not git_dir.exists():
        return None
    directory = config.control_dir(git_dir, repo)
    path = directory / BRIEF_NAME
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(format_brief_markdown(text), encoding="utf-8")
    tmp.replace(path)
    return path



def clock(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M")


def phase_lines(git_dir) -> list[str]:
    from shiftboss.phase_progress import refresh
    return phase.summary(refresh(phase.read(config.control_dir(git_dir))))


def bell_lines() -> list[str]:
    path = doorbell.default_path()
    listeners = doorbell.rival_listeners(path, path, include_current=True)
    if listeners:
        started = min(proc.create_time() for proc in listeners)
        anchor, seconds = doorbell.heartbeat_schedule(path, started=started)
        due = doorbell.next_heartbeat_at(anchor, seconds, time.time())
        lines = [f"- 监听｜在｜固定心跳 {clock(due)}" if due is not None else "- 监听｜在｜心跳关闭"]
    else:
        lines = ["- 监听｜不在｜需重挂"]
    unread = doorbell.unread_events(path, ignore_green=True)
    if unread:
        lines.append(f"- 未读事件｜{len(unread)} 条｜最近：{unread[-1]}")
    return lines


def recovery_lines(git_dir) -> list[str]:
    """自动恢复失败必须在简报可见，不能只留后台日志。"""
    from shiftboss.state import read_state
    directory = config.control_dir(git_dir)
    report = read_state(directory / "auto-recover.json")
    if report.get("status") == "failed":
        return [f"- 自动恢复失败｜退出 {report.get('returncode')}｜{directory / 'auto-recover.log'}"]
    return []


def publication_lines(git_dir) -> list[str]:
    """最近一次发布（派生物与源一致）的提交，及 main 领先它几个第一父链提交：发布落后时先排除这一因。

    最近一轮生成阶段失败时标出「生成失败，发布停滞」：发布落后不一定是还没轮到，
    生成每轮都失败时等多久都发布不出来，须按生成失败开线。
    """
    from shiftboss import verify
    from shiftboss.state import read_state
    index = verify.index_of(git_dir) or {}
    sha = index.get("last_consistent")
    if not sha:
        return ["- 发布｜无记录"]
    run = lambda *args: subprocess.run(["git", f"--git-dir={git_dir}", *args],
                                       capture_output=True, text=True).stdout.strip()
    when = run("log", "-1", "--format=%cd", "--date=format:%m-%d %H:%M", sha)
    behind = run("rev-list", "--count", "--first-parent", f"{sha}..refs/heads/main")
    report = read_state(verify.state_dir(git_dir) / "runs" / f"{index.get('last')}.json") if index.get("last") else None
    stalled = any(item.get("id") == "stage:generate" for item in (report or {}).get("failures", []))
    return [f"- 发布｜{sha[:12]}｜{when}｜main 领先 {behind or '?'} 个提交" + ("｜生成失败，发布停滞" if stalled else "")]


def machine_lines(git_dir) -> list[str]:
    """本机负载：性能数据可不可比，先看这一行。"""
    import os
    load = "／".join(f"{value:.1f}" for value in os.getloadavg())
    return [f"- 负载｜{load}（{os.cpu_count()} 核）"]


def ratchet_lines(repo) -> list[str]:
    """棘轮基线余量（`[brief] ratchets`）：迁移进度看这一行，不逐次手算。"""
    import json
    lines = []
    for rel in config.ratchet_dirs(repo):
        counts = {}
        for path in sorted((repo / rel).glob("*.json")):
            entries = json.loads(path.read_text(encoding="utf-8"))
            counts[path.stem] = sum(e.get("count", 1) for e in entries) if isinstance(entries, list) else 0
        left = sorted(((n, c) for n, c in counts.items() if c), key=lambda item: -item[1])
        detail = "、".join(f"{n} {c}" for n, c in left) or "清零"
        lines.append(f"- {Path(rel).name}｜{sum(counts.values())}｜{detail}")
    return lines


def mistake_lines(git_dir) -> list[str]:
    """错题本（控制目录 `mistakes.md`）：条目数、再犯次数与最近一条的标题，看差错是否在减少。"""
    path = config.control_dir(git_dir) / "mistakes.md"
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    titles = [line[3:].strip() for line in text.splitlines() if line.startswith("## ")]
    again = sum(1 for line in text.splitlines() if line.lstrip("- ").startswith("再犯"))
    return [f"【错题】{len(titles)} 条，再犯 {again} 次" + (f"｜最近：{titles[-1]}" if titles else "")]


def verify_lines(repo) -> list[str]:
    from shiftboss import patrol, verify
    from shiftboss.failure_queue import reported_after_repair
    from shiftboss.state import read_state

    git_dir = inbox.origin_git_dir(repo)
    directory = verify.state_dir(git_dir)
    index = verify.index_of(git_dir)
    latest = index.get("last")
    current = verify.git(git_dir, "rev-parse", "refs/heads/main").stdout.strip()
    state = "尚无验证报告" if not index else ("已验证" if current == latest else "待验证（不能以旧报告报绿）")
    stage = (index.get("active") or {}).get("stage") or "空闲"
    lock = directory / "worker.lock"
    pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
    alive = "在跑" if pid.isdigit() and psutil.pid_exists(int(pid)) else "没在跑"
    lines = [f"- 工具闸｜{alive}｜阶段 {stage}｜main@{current[:12]} {state}"]
    lines += publication_lines(git_dir)
    if not latest:
        return lines
    report = read_state(directory / "runs" / f"{latest}.json")
    failures = report.get("failures", [])
    if report.get("delta") is not None:
        lines.append(f"- 工具闸最近｜{latest[:12]}｜红 {len(failures)} 条｜较上次验证 {report['delta']:+d}")

    # A workflow-only carry gets a new timestamp and source label but has no
    # new verdict. Follow the same observation through any number of carries.
    actual = report
    carried = set()
    while previous := actual.get("carried_from"):
        if previous in carried:
            raise ValueError(f"验证报告的沿用链循环：{previous}")
        carried.add(previous)
        actual = read_state(directory / "runs" / f"{previous}.json")
    source = actual.get("source_commit") or actual.get("commit")
    observed = actual.get("finished", 0)
    claims = read_state(directory / "claims.json")
    reads = {}

    def read(key, load):
        if key not in reads:
            reads[key] = load()
        return reads[key]

    for item in failures:
        ticket = item["ticket"]
        name = claims.get(ticket, {}).get("taskbook")
        info = read(("owner", name), lambda: patrol.owner(git_dir, name)) if name else None
        if info and not info["archived"]:
            owner_label = f"{name}（在修）"
        elif info and info.get("diagnostic"):
            owner_label = f"{name}（已分诊，未修复）"
        else:
            if info and info["merge"] and info.get("archive_path") and not reported_after_repair(
                    git_dir, info, source, observed, read):
                continue
            owner_label = "无人负责"
        lines.append(f"- 工具闸红｜{item['id']}｜{owner_label}｜{ticket}")
    return lines


def branch_merged(git_dir, meta: dict) -> bool:
    """执行方分支已推过且已并进 origin 的 main：交回已合并，余下的是续派或收尾。"""
    if not int(meta.get("轮次") or 0):
        return False
    ref = f"refs/heads/{meta.get('分支') or ''}"
    run = lambda *args: subprocess.run(["git", f"--git-dir={git_dir}", *args], capture_output=True).returncode
    return run("rev-parse", "--verify", "--quiet", ref) == 0 and run("merge-base", "--is-ancestor", ref, "refs/heads/main") == 0


def idle_copy(copy: str) -> bool:
    """副本工作树干净且没有领先 origin/main 的提交。"""
    if not copy or copy == "—" or not Path(copy).is_dir():
        return False
    run = lambda *args: subprocess.run(["git", "-C", copy, *args], capture_output=True, text=True).stdout.strip()
    return not run("status", "--porcelain") and run("rev-list", "--count", "origin/main..HEAD") in ("0", "")


def open_worker_copy(entry: dict) -> str | None:
    """只显示与派发时的进程凭据相符且仍开着的工作副本。"""
    from shiftboss.dispatch import process_identities

    copy = entry.get("copy")
    identities = entry.get("processes")
    if entry.get("closed") or not copy or not identities:
        return None
    try:
        if any(identity in identities for identity in process_identities(copy)):
            return Path(copy.replace("\\", "/")).name
    except (RuntimeError, OSError, psutil.Error):
        return None
    return None


def todo_lines(repo, git_dir) -> list[str]:
    from shiftboss import todo
    return todo.summary_lines(repo, git_dir)


def lane_paths(git_dir: Path):
    from shiftboss import patrol, verify as verify_mod
    verification, pages = verify_mod.state_dir(git_dir), patrol.state_dir(git_dir)
    return [("工具闸", verification / "worker.lock", verification / "stop"),
            ("页面", pages / "worker.lock", pages / "stop"),
            ("定时", pages / "periodic.lock", pages / "periodic-stop")]


def draining_lanes(git_dir: Path) -> list[str]:
    """正常 stop 已受理且进程尚未退出：等待当前工作收尾，不重复要求 stop。"""
    lanes = []
    for label, lock, stop in lane_paths(git_dir):
        pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
        if stop.exists() and pid.isdigit() and psutil.pid_exists(int(pid)):
            lanes.append(label)
    return lanes


def stale_lanes(git_dir: Path) -> list[str]:
    """启动早于 shiftboss 包内最近一次源码改动的常驻进程：内存里还是旧代码，改动对它不生效。"""
    import psutil
    import shiftboss
    # 只由派活方命令行调用、常驻进程不导入的模块改了不算；执行方启动器（workers/）只有派活与收件箱用。
    派活侧 = {"brief", "dispatch", "todo", "inbox", "decisions", "puzzle", "need", "check", "bootstrap",
             "docs_install", "recover", "cli", "native", "idle_audit", "doorbell", "phase", "failure_queue"}
    lane_modules = {"patrol": {"页面", "定时"}, "automerge": {"定时"}, "merge": {"定时"}}
    package = Path(shiftboss.__file__).parent
    newest = {}
    common = 0.0
    for path in package.rglob("*.py"):
        if path.stem in 派活侧 or {"hooks", "workers"} & set(path.relative_to(package).parts):
            continue
        changed = path.stat().st_mtime
        if path.stem in lane_modules:
            for label in lane_modules[path.stem]:
                newest[label] = max(newest.get(label, 0), changed)
        else:
            common = max(common, changed)
    stale = []
    for label, lock, _stop in lane_paths(git_dir):
        pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
        try:
            process = psutil.Process(int(pid)) if pid.isdigit() else None
            if process and process.create_time() < max(common, newest.get(label, 0)):
                stale.append(label)
            # 不带 --publish 的工具闸照验不发布，页面支线一直停在「发布落后」（2026-10-29 重启漏参数停了 4 小时）。
            elif process and label == "工具闸" and "--publish" not in process.cmdline():
                stale.append("工具闸没带 --publish")
        except psutil.NoSuchProcess:
            pass
    return stale


def switch(key: str, repo: Path) -> str:
    """自动任务开关（`shiftboss.toml` `[automation]`）的显示词，标在对应条目名后。"""
    from shiftboss import config
    return "开" if config.automation(key, repo) else "关"


def mark_lanes(lines: list[str], repo: Path) -> list[str]:
    """常驻验证三条支线的行首名后标开关；红、最近等其余行不动。"""
    names = {"- 工具闸｜": "verify", "- 页面｜": "patrol", "- 定时｜": "periodic"}
    out = []
    for line in lines:
        prefix = next((p for p in names if line.startswith(p)), None)
        out.append(f"{prefix[:-1]}：{switch(names[prefix], repo)}｜{line[len(prefix):]}" if prefix else line)
    return out


def docs_drift(repo: Path) -> list[str]:
    from shiftboss.docs_install import drift
    return drift(repo, missing=False)


def _parse_phase_updated_at(text: str) -> datetime | None:
    """解析 PHASE.md 中的「更新时间」字段。"""
    for raw in text.splitlines():
        line = raw.strip()
        for sep in ("：", ":"):
            if line.startswith("更新时间" + sep):
                value = line.split(sep, 1)[1].strip()
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                    try:
                        return datetime.strptime(value, fmt)
                    except ValueError:
                        continue
    return None


def stale_phase_reason(git_dir: Path, current: phase.Phase,
                       *, lag_hours: float = 4.0, merge_threshold: int = 5) -> str | None:
    """检查当前阶段文档是否落后于近期源码合入，避免跨会话遗忘更新 PHASE.md。"""
    if current.status != "active":
        return None
    updated = _parse_phase_updated_at(current.text)
    try:
        snap = delivery_progress.snapshot(git_dir)
    except (ValueError, OSError):
        return None
    last_code_time = snap.get("last_code_time")
    if last_code_time is None:
        return None
    if updated is None:
        return "阶段文档 PHASE.md 缺更新时间"
    updated_ts = updated.timestamp()
    if last_code_time <= updated_ts:
        return None
    if last_code_time - updated_ts >= lag_hours * 3600:
        return "阶段文档 PHASE.md 落后于源码合入，待更新"
    try:
        code_paths = [f":(glob)**/*.{suffix}" for suffix in delivery_progress.CODE_SUFFIXES]
        code_paths += [":(exclude)shiftboss/**", ":(exclude)docs/**", ":(exclude)out/**", ":(exclude)vendor/**"]
        out = subprocess.run(
            ["git", f"--git-dir={git_dir}", "rev-list", "--count", "--first-parent",
             f"--since={int(updated_ts) + 1}", "refs/heads/main", "--", *code_paths],
            capture_output=True, text=True,
        ).stdout.strip()
        if out.isdigit() and int(out) >= merge_threshold:
            return f"阶段文档 PHASE.md 落后 {out} 次源码合入，待更新"
    except OSError:
        pass
    return None


def _count_patrol_red_pages(patrol_lines: list[str], status: str) -> int:
    import re
    total = 0
    for line in patrol_lines:
        match = re.match(rf"^- 页面红 (\d+)｜{re.escape(status)}｜", line)
        if match:
            total += int(match.group(1))
    return total


def actionable(review, closing, ready, todos, bell, verify, patrol_lines, automerged=(), stale=(), drifted=(), audit=None, draining=(), idle_parked=(), orphan_pending=(), *, running_count: int | None = None, phase_stale: str | None = None) -> list[str]:
    """派活方现在就能动手的事项：在等条件的不算。Stop 钩子据此拦下收尾，见 `shiftboss.hooks.show_brief`。"""
    items = []
    if automerged:
        items.append("复核自动合入 " + "、".join(automerged))
    if review:
        items.append(f"待核对 {len(review)}")
    if closing:
        items.append("待收尾 " + "、".join(line.partition("｜")[0] for line in closing))
    if ready:
        items.append(f"可派 {len(ready)}")
    ripe = [ident.removeprefix("- ") for ident, status, _ in (line.split("｜", 2) for line in todos)
            if status == "就绪"]
    if ripe:
        items.append("待办 " + "、".join(ripe))
    # 待办正文写明了票据号的红已由派活方带条件跟进（如「下一轮仍红再开线」），不再计入。
    followed = " ".join(todos)
    reds = [line for line in verify if line.startswith("- 工具闸红｜") and "｜无人负责｜" in line
            and line.rsplit("｜", 1)[-1] not in followed]
    if reds:
        items.append(f"工具闸红无主 {len(reds)}")
    patrol_reds = [line for line in patrol_lines if line.startswith("- 页面红 ") and "｜无人负责｜" in line]
    if patrol_reds:
        items.append(f"页面红无主 {len(patrol_reds)} 组")
    if running_count == 0:
        unowned_pages = _count_patrol_red_pages(patrol_lines, "无人负责")
        triaged_pages = _count_patrol_red_pages(patrol_lines, "已分诊，未修复")
        if unowned_pages or triaged_pages or reds:
            detail = "／".join(
                part for part in (
                    f"无主页 {unowned_pages}" if unowned_pages else "",
                    f"已分诊未修 {triaged_pages}" if triaged_pages else "",
                    f"工具闸无主 {len(reds)}" if reds else "",
                ) if part
            )
            items.append(f"在跑为 0 且仍有待修红（{detail}），须接续派修或写明阻塞")
    if phase_stale:
        items.append(phase_stale)
    if idle_parked:
        items.append("空转终端待关 " + "、".join(idle_parked))
    if orphan_pending:
        items.append("待议无触发源 " + "、".join(orphan_pending))
    if any("不在" in line for line in bell):
        items.append("门铃不在")
    # 改了常驻进程会调用的入口却没重启，旧进程照跑旧代码（错题本两次）。
    restart = [name for name in stale if ("工具闸" if name == "工具闸没带 --publish" else name) not in draining]
    if restart:
        items.append(f"常驻进程代码落后（{'、'.join(restart)}）：shiftboss verify stop 后 start --publish")
    # 包内文档改了没同步，执行方的快速检查会报不一致而停下。
    if drifted:
        items.append(f"工作流文档未同步（{'、'.join(drifted)}）：shiftboss init")
    if audit:
        items.append(f"闲时全项目审查 main@{audit[:12]}")
    return items


def stale_phase_for(git_dir: Path) -> str | None:
    """安全检查控制目录的 PHASE.md 是否落后于源码合入；虚拟/不存在的远端路径不报错。"""
    if not git_dir.exists():
        return None
    try:
        current = phase.read(config.control_dir(git_dir))
    except OSError:
        return None
    return stale_phase_reason(git_dir, current)


def main(argv: list[str] | None = None) -> int:
    repo = project_root()
    git_dir = inbox.origin_git_dir(repo)
    rows, ledger, _active, _live = inbox.status_rows(repo, git_dir)
    out = phase_lines(git_dir)
    progress_actions: list[str] = []
    out += delivery_progress.summary(repo, git_dir, actions=progress_actions)
    # 待你定始终显示：空时写「无」，用户据此区分「确实没有」与「没显示出来」。
    asks = decisions.pending(repo)
    out.append(f"【待你定】{len(asks)}" if asks else "【待你定】：无")
    out += decisions.summary_lines(asks)
    needs = decisions.pending(repo, kind="need")
    out.append(f"【待你补充】{len(needs)}" if needs else "【待你补充】：无")
    out += decisions.summary_lines(needs)
    # 困惑不等答复、不计入「该你处理」：只让用户看见派活方卡在哪。
    puzzles = decisions.pending(repo, kind="puzzle")
    out.append(f"【我的困惑】{len(puzzles)}" if puzzles else "【我的困惑】：无")
    out += decisions.summary_lines(puzzles)
    pending_pos = len(out)
    out += mistake_lines(git_dir)
    from shiftboss.dispatch import read_quota, round_cap_due
    from shiftboss.taskbook import Taskbook, execution_status, unmet_dependencies
    from shiftboss import todo as todo_mod
    todo_by_line: dict[str, list[str]] = {}
    for item in todo_mod.load(git_dir):
        for part in (item.get("line") or "").split(","):
            if part := part.strip():
                todo_by_line.setdefault(part, []).append(str(item.get("id") or "todo"))
    todo_linked = set(todo_by_line)
    running, review, closing, ready, blocked = [], [], [], [], []
    idle_parked, orphan_pending, pending_tasks = [], [], []
    parked = set()
    from shiftboss import automerge
    try:
        awaiting = automerge.awaiting(repo, git_dir)
    except SystemExit:
        awaiting = {}
    for name, scheduled, copy, state, pushed, _model in sorted(rows):
        if state.startswith("在干活"):
            running.append(f"{name}｜{Path(copy).name if copy and copy != '—' else '—'}｜{state.removeprefix('在干活').strip('（）')}")
            continue
        worker_copy = None
        if state == "停着" or state.startswith("做完了没推"):
            if worker_copy := open_worker_copy(ledger.get(name) or {}):
                parked.add(worker_copy)
        book = Taskbook.find(repo, name)
        unreviewed = pushed.startswith("可核对") or state.startswith("做完了没推")
        if unreviewed:
            merge_waits = unmet_dependencies(repo, book, "合入前置") if book else []
            if name in awaiting:
                blocked.append(f"{name}｜等巡检自动合入")
            elif merge_waits:
                blocked.append(f"{name}｜分支待核｜等 {'、'.join(merge_waits)}")
            else:
                label = pushed.removeprefix('可核对').strip('（）') if pushed.startswith('可核对') else state
                if state.startswith("做完了没推") and pushed.startswith("未推分支") and idle_copy(copy):
                    label += f"｜空交回：shiftboss dispatch {name} --recover 续"
                review.append(f"{name}｜{label}")
            continue

        merged = bool(book and branch_merged(git_dir, book.meta()))
        status = execution_status(book.delivery_text()) if merged else None
        linked = lambda item: name in [part.strip() for part in (item.get("line") or "").split(",") if part.strip()]
        waits = [f"用户答 {item['id']}" for item in asks if linked(item)]
        waits += [f"用户补充 {item['id']}" for item in needs if linked(item)]
        waits += [f"困惑 {item['id']}" for item in puzzles if linked(item)]
        label = name
        if merged:
            follow = "待收尾" if status == "完成" else "待续派"
            label += f"｜{status or '—'}｜{follow}"
        if status == "完成":
            if waits:
                blocked.append(f"{label}｜等 {'、'.join(waits)}")
                if state == "停着" and worker_copy:
                    idle_parked.append(name)
            else:
                closing.append(label)
            continue

        reasons = []
        if book:
            waits += unmet_dependencies(repo, book, "派发前置")
            if round_cap_due(book):
                reasons.append("已达轮次上限，待拆分")
        if scheduled.startswith(("编写中", "核对中", "待议", "待定夺")):
            reasons.append(scheduled)
            blocker = book.meta().get("阻塞于") if book else None
            if blocker not in (None, "", "—"):
                reasons.append(blocker)
        if state != "停着":
            reasons.append(state)
        if waits:
            reasons.append(f"等 {'、'.join(waits)}")
        if reasons:
            blocked.append(f"{label}｜{'｜'.join(reasons)}")
            if state == "停着" and worker_copy:
                idle_parked.append(name)
            if scheduled.startswith(("待议", "待定夺")):
                triggers = list(waits) + [f"待办 {tid}" for tid in todo_by_line.get(name, ())]
                detail_parts = [scheduled]
                blocker = book.meta().get("阻塞于") if book else None
                if blocker not in (None, "", "—"):
                    detail_parts.append(blocker)
                detail_parts.append(f"触发源：{'、'.join(triggers)}" if triggers else "无触发源")
                pending_tasks.append(f"{name}｜{'｜'.join(detail_parts)}")
                if not waits and name not in todo_linked:
                    orphan_pending.append(name)
        else:
            ready.append(label + ("｜分支有未合进展" if pushed.startswith("进行中") else ""))
    # 待议始终单列显示在简报顶部，不埋在【排队】阻塞里。
    out[pending_pos:pending_pos] = [
        f"【待议】{len(pending_tasks)}" if pending_tasks else "【待议】：无",
        *(f"- {item}" for item in pending_tasks),
    ]
    out.append(f"【在跑】{len(running)}/{read_quota()} 会话" + ("" if running else "：无"))
    out += [f"- {item}" for item in running]
    if parked:
        out.append(f"【待输入终端】{len(parked)}｜{'、'.join(sorted(parked))}")
    sections = [("待核对", review, ""), ("待收尾", closing, "")]
    for title, items, suffix in sections:
        out.append(f"【{title}】{len(items)}{suffix}" + ("" if items else "：无"))
        out += [f"- {item}" for item in items]
    out.append(f"【排队】{len(ready) + len(blocked)}（就绪 {len(ready)}｜阻塞 {len(blocked)}）")
    out += [f"- 就绪｜{item}" for item in ready]
    out += [f"- 阻塞｜{item}" for item in blocked]
    todos = todo_lines(repo, git_dir)
    counts = Counter(line.split("｜", 2)[1] for line in todos)
    pending = counts.pop("就绪", 0)
    out.append(f"【派活方待办：{switch('todo_bell', repo)}】{len(todos)}"
               f"（就绪 {pending}｜阻塞 {len(todos) - pending}）")
    if counts:
        out.append("- " + "｜".join(f"等{label.removeprefix('阻塞·')} {count}" for label, count in counts.most_common()))
    out += todos
    # 常驻验证的三条并行支线（D53）：工具闸、页面、定时。
    from shiftboss import patrol
    verify = verify_lines(repo)
    patrol_lines = patrol.page_lines(git_dir)
    stale, draining = stale_lanes(git_dir), draining_lanes(git_dir)
    out += [f"【常驻验证：{switch('verify', repo)}】", *mark_lanes([*verify, *patrol_lines, *patrol.periodic_lines(git_dir)], repo),
            f"- 自动合入：{switch('automerge', repo)}"]
    if draining:
        out.append(f"- 正在停止｜{'、'.join(draining)}｜当前任务结束后退出")
    if stale:
        out.append(f"- 常驻代码待更新｜{'、'.join(stale)}")
    if ratchets := ratchet_lines(repo):
        out += ["【棘轮余量】", *ratchets]
    if slowest := patrol.slowest_lines(git_dir):
        out += ["【性能】", *slowest]
    bell = bell_lines()
    out += ["【门铃】", *bell, f"- 空闲审查：{switch('idle_audit', repo)}", f"- 会话恢复：{switch('session_recover', repo)}", *recovery_lines(git_dir),
            "【机器】", *machine_lines(git_dir)]
    automerged = automerge.unreviewed(git_dir)
    from shiftboss import idle_audit
    items = actionable(review, closing, ready, todos, bell, verify, patrol_lines, automerged,
                       stale, docs_drift(repo), audit=idle_audit.pending(repo, git_dir), draining=draining,
                       idle_parked=idle_parked, orphan_pending=orphan_pending,
                       running_count=len(running) if config.automation("verify", repo) else None,
                       phase_stale=stale_phase_for(git_dir))
    items += progress_actions
    header = [
        f"【时间】{datetime.now():%Y-%m-%d %H:%M}",
        # 该你处理放在最前：派活方每次收尾前据此逐项处理，钩子也据此拦下收尾。
        f"【该你处理】{'；'.join(items)}" if items else "【该你处理】：无",
    ]
    text = "\n".join([*header, *out])
    write_brief_file(git_dir, repo, text)
    try:
        print(text)
    except BrokenPipeError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
