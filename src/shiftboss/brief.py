"""派活方每次汇报末尾原样附上的状态摘要：该你处理、待你定、待你补充、我的困惑、在跑、待核对、已合并、排队、派活方待办、门铃、机器、常驻验证、常驻巡检。

Stop 钩子（`shiftboss.hooks.show_brief`）在每次回复结束时现算并显示给用户。
"""
from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import psutil

from shiftboss import config, decisions, doorbell, inbox, phase, delivery_progress
from shiftboss.paths import project_root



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


def red_owner(git_dir, owner: str) -> str:
    """验证红页的负责线及其状态：负责线已归档时，按其合并提交是否已在最近验过的提交里分「待复扫」「修复无效」。"""
    if owner.startswith("派活方"):
        return "无人负责"
    from shiftboss import patrol, verify
    info = patrol.owner(git_dir, owner)
    if info is None:
        return f"{owner}（main 上找不到）"
    if not info["archived"]:
        return f"{owner}（在修）"
    verified = (verify.index_of(git_dir) or {}).get("last")
    if not info["merge"] or not verified:
        return f"{owner}（已归档）"
    scanned = subprocess.run(["git", f"--git-dir={git_dir}", "merge-base", "--is-ancestor", info["merge"], verified],
                             capture_output=True).returncode == 0
    return f"{owner}（已归档，{'修复无效，须另开线' if scanned else '待复扫'}）"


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
    from shiftboss import verify
    report = verify.show_report(inbox.origin_git_dir(repo)).splitlines()
    if not report:
        return ["- 报告｜无"]
    head = report[0].removeprefix("后台验证：")
    ref, _, state = head.partition(" ")
    git_dir = inbox.origin_git_dir(repo)
    stage = ((verify.index_of(git_dir) or {}).get("active") or {}).get("stage") or "空闲"
    lock = verify.state_dir(git_dir) / "worker.lock"
    pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
    alive = "在跑" if pid.isdigit() and psutil.pid_exists(int(pid)) else "没在跑"
    lines = [f"- 工具闸｜{alive}｜阶段 {stage}｜{ref} {state.split('（')[0]}"]
    lines += publication_lines(inbox.origin_git_dir(repo))
    for line in report[1:]:
        text = line.strip()
        if match := re.match(r"最近 (\S+)：(红 \d+ 条)，(较上次验证 [+-]?\d+)", text):
            lines.append(f"- 工具闸最近｜{match[1][:12]}｜{match[2]}｜{match[3]}")
        elif match := re.match(r"\[(\w+)\] ([^；]+)；.*负责：(.+)$", text):
            owner = match[3].split(' / ')[0]
            lines.append(f"- 工具闸红｜{match[2]}｜{red_owner(inbox.origin_git_dir(repo), owner)}｜{match[1]}")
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
             "docs_install", "recover", "cli", "native", "idle_audit", "doorbell", "phase"}
    package = Path(shiftboss.__file__).parent
    newest = max(path.stat().st_mtime for path in package.rglob("*.py")
                 if path.stem not in 派活侧
                 and not {"hooks", "workers"} & set(path.relative_to(package).parts))
    stale = []
    for label, lock, _stop in lane_paths(git_dir):
        pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
        try:
            process = psutil.Process(int(pid)) if pid.isdigit() else None
            if process and process.create_time() < newest:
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


def diagnostic_page_lines(repo: Path, lines: list[str]) -> list[str]:
    """只读分诊归档不承诺修复；保留红页，只纠正简报的修复失败分类。"""
    from shiftboss.taskbook import Taskbook
    result = []
    for line in lines:
        parts = line.split("｜", 3)
        if line.startswith("- 页面红 ") and len(parts) == 4 and parts[1] == "修复无效":
            book = Taskbook.find(repo, parts[2])
            meta = book.meta() if book else {}
            scopes = meta.get("写入范围") or []
            readonly_sweep = (meta.get("子类型") == "sweep" and meta.get("类别") == "核对"
                and isinstance(scopes, list) and bool(scopes)
                and all(isinstance(scope, str) and ".." not in scope.split("/")
                    and scope.startswith(f"shiftboss/plans/{parts[2]}/") for scope in scopes))
            if (meta.get("子类型") == "triage" or readonly_sweep) and str(meta.get("调度状态", "")).startswith("已归档"):
                parts[1] = "已分诊，未修复"
                line = "｜".join(parts)
        result.append(line)
    return result


def actionable(review, merged, ready, todos, bell, verify, patrol_lines, automerged=(), stale=(), drifted=(), audit=None, draining=()) -> list[str]:
    """派活方现在就能动手的事项：在等条件的不算。Stop 钩子据此拦下收尾，见 `shiftboss.hooks.show_brief`。"""
    items = []
    if automerged:
        items.append("复核自动合入 " + "、".join(automerged))
    if review:
        items.append(f"待核对 {len(review)}")
    follow = [line.split("｜")[0] for line in merged if "｜等 " not in line]
    if follow:
        items.append("待续派/收尾 " + "、".join(follow))
    if ready:
        items.append(f"可派 {len(ready)}")
    ripe = [line.split("｜")[0].removeprefix("- ") for line in todos if "｜可做｜" in line]
    if ripe:
        items.append("待办 " + "、".join(ripe))
    # 待办正文写明了票据号的红已由派活方带条件跟进（如「下一轮仍红再开线」），不再计入。
    followed = " ".join(todos)
    reds = [line for line in verify if line.startswith("- 工具闸红｜") and ("无人负责" in line or "修复无效" in line)
            and line.rsplit("｜", 1)[-1] not in followed]
    if reds:
        items.append(f"工具闸红无主或修复无效 {len(reds)}")
    patrol_reds = [line for line in patrol_lines if line.startswith("- 页面红 ") and ("｜无人负责" in line or "｜修复无效" in line)]
    if patrol_reds:
        items.append(f"页面红无主或修复无效 {len(patrol_reds)} 组")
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
    out += mistake_lines(git_dir)
    from shiftboss.dispatch import read_quota
    from shiftboss.taskbook import DEPENDENCY_KEYS, Taskbook, unmet_dependencies
    from shiftboss.taskbook import execution_status
    from shiftboss import todo
    running, review, merged, ready, waiting = [], [], [], [], []
    from shiftboss import automerge
    try:
        awaiting = automerge.awaiting(repo, git_dir)
    except SystemExit:
        awaiting = {}
    for name, _scheduled, copy, state, pushed, _model in sorted(rows):
        book = Taskbook.find(repo, name)
        dependency_waits = tuple(w for key in DEPENDENCY_KEYS if book for w in unmet_dependencies(repo, book, key))
        reminder_waits = tuple(todo.line_waits(repo, git_dir, name))
        # 等用户答复只挡派活，不挡核对已交回的分支。
        waits = dependency_waits + reminder_waits + tuple(f"用户答 {item['id']}" for item in asks if item.get("line") == name)
        waits += tuple(f"用户补充 {item['id']}" for item in needs if item.get("line") == name)
        waits += tuple(f"困惑 {item['id']}" for item in puzzles if name in (item.get("line") or "").split(","))
        wait = f"｜等 {'、'.join(waits)}" if waits else ""
        unreviewed = pushed.startswith("可核对") or state.startswith("做完了没推")
        if state.startswith("在干活"):
            running.append(f"{name}｜{Path(copy).name if copy and copy != '—' else '—'}｜{state.removeprefix('在干活').strip('（）')}")
        elif unreviewed and name in awaiting:
            waiting.append(f"{name}｜等巡检自动合入")
        elif unreviewed and not dependency_waits:
            label = pushed.removeprefix('可核对').strip('（）') if pushed.startswith('可核对') else state
            # 会话停下却一行未改、未推：执行方把进度说明当成了收尾，续同一会话即可，不是交回。
            if state.startswith("做完了没推") and pushed.startswith("未推分支") and idle_copy(copy):
                label += f"｜空交回：shiftboss dispatch {name} --recover 续"
            review.append(f"{name}｜{label}")
        elif book and not unreviewed and branch_merged(git_dir, book.meta()):
            status = execution_status(book.delivery_text()) or "—"
            follow = "待收尾" if status == "完成" else "待续派"
            merged.append(f"{name}｜{status}｜{follow}{wait}")
        elif waits:
            waiting.append(f"{name}{wait}" + ("｜分支待核" if unreviewed else ""))
        else:
            ready.append(f"{name}｜可派" + ("｜分支有未合进展" if pushed.startswith("进行中") else ""))
    sections = [("在跑", running, f"/{read_quota()} 会话"),
                ("待核对", review, ""), ("已合并", merged, ""), ("排队", ready + waiting, "")]
    for title, items, suffix in sections:
        out.append(f"【{title}】{len(items)}{suffix}" + ("" if items else "：无"))
        out += [f"- {item}" for item in items]
    todos = todo_lines(repo, git_dir)
    out.append(f"【派活方待办：{switch('todo_bell', repo)}】{len(todos)}" + ("" if todos else "：无"))
    out += todos
    # 常驻验证的三条并行支线（D53）：工具闸、页面、定时。
    from shiftboss import patrol
    verify = verify_lines(repo)
    patrol_lines = diagnostic_page_lines(repo, patrol.page_lines(git_dir))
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
    items = actionable(review, merged, ready, todos, bell, verify, patrol_lines, automerged,
                       stale, docs_drift(repo), audit=idle_audit.pending(repo, git_dir), draining=draining)
    items += progress_actions
    print(f"【时间】{datetime.now():%Y-%m-%d %H:%M}")
    # 该你处理放在最前：派活方每次收尾前据此逐项处理，钩子也据此拦下收尾。
    print(f"【该你处理】{'；'.join(items)}" if items else "【该你处理】：无")
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
