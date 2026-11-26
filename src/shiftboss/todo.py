"""派活方待办：带触发条件的事项，状态摘要逐条列出，条件满足时敲一次门铃。

换会话靠它接上在途事项，不靠交接文件；条件由工具现算，不靠派活方记忆。

条件（`--when`）：
    publish:<提交>    常驻验证的最近一次发布已包含该提交
    archived:<任务书>  该任务书已归档
    answered:<编号>    用户已答复该待定事项（D）或已补充（E）
    after:<时长>       登记后过了这么久（如 30m、2h），用于隔段时间重试
    load:<上限>        本机 5 分钟平均负载低于上限（如 load:12），用于等低负载实测
    cpu:<秒>          单线程基准耗时低于该秒数（如 cpu:0.5），用于等主机不降频（关屏时降频）
    省略              立即可做

用法：
    shiftboss todo add "要做的事" [--when publish:abc123] [--line 任务书名,另一任务书名]
    shiftboss todo wait <编号> --on 页面巡检 --reason "等哪条原路由的正式结果"
    shiftboss todo ready <编号>    缺少的结果已到，恢复到原触发条件判定
    shiftboss todo done <编号>
    shiftboss todo list
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from shiftboss import config
from shiftboss.paths import project_root
from shiftboss.state import read_state, write_state


def store(remote: Path) -> Path:
    return config.control_dir(remote) / "todo.json"


def load(remote: Path) -> list[dict]:
    return (read_state(store(remote)) or {}).get("items", [])


def save(remote: Path, items: list[dict], last: int | None = None) -> None:
    # 编号只增不复用：了结的编号再出现会让简报与汇报里的指代混淆。
    previous = (read_state(store(remote)) or {}).get("last", 0)
    numbers = [int(item["id"][1:]) for item in items]
    write_state(store(remote), {"items": items, "last": max([previous, last or 0, *numbers])})


def wait_details(source: str, reason: str) -> dict[str, str]:
    source, reason = source.strip(), reason.strip()
    if not source or not reason or any(separator in source + reason for separator in ("｜", "\n", "\r")):
        raise ValueError("等待来源和理由须为非空单行，不能含分隔符 ｜")
    return {"source": source, "reason": reason}


def add(remote: Path, text: str, when: str | None = None, line: str | None = None,
        waiting: tuple[str, str] | None = None) -> str:
    if when and (match := re.fullmatch(r"after:(\d+)([mh])", when)):
        when = f"at:{int(time.time()) + int(match[1]) * (60 if match[2] == 'm' else 3600)}"
    elif when and not re.fullmatch(r"(publish|archived|answered):\S+|(load|cpu):\d+(\.\d+)?", when):
        raise ValueError("条件写成 publish:<提交>、archived:<任务书>、answered:<编号>、after:<分钟m|小时h>、load:<上限> 或 cpu:<秒>")
    # 「X 归档后合入 Y」是线与线的先后：写成待办挡不住自动合入，须写进 Y 表头「合入前置」（README 第 3 节）。
    if when and when.startswith("archived:"):
        from shiftboss.patrol import owner
        for name in re.findall(r"合[入并]\s*`?([a-z0-9][a-z0-9-]+)", text):
            if (info := owner(remote, name)) and not info["archived"]:
                raise ValueError(f"「{name}」是在办任务书：合入先后写进它的表头"
                                 f"（shiftboss taskbook set {name} --field 合入前置={when.split(':', 1)[1]}），不登记待办")
    items = load(remote)
    number = max([(read_state(store(remote)) or {}).get("last", 0),
                  *(int(item["id"][1:]) for item in items)]) + 1
    item = {"id": f"T{number}", "text": text, "when": when, "created": time.time(), "notified": False}
    if line:
        item["line"] = ",".join(dict.fromkeys(name.strip() for name in line.split(",") if name.strip()))
    if waiting is not None:
        item["waiting"] = wait_details(*waiting)
    items.append(item)
    save(remote, items, number)
    return item["id"]


def done(remote: Path, ident: str) -> None:
    items = load(remote)
    kept = [item for item in items if item["id"] != ident]
    if len(kept) == len(items):
        raise ValueError(f"没有待办 {ident}")
    save(remote, kept)


def set_waits(remote: Path, waits: dict[str, tuple[str, str] | None]) -> None:
    """登记已知的证据缺口。保留原触发条件、通知状态和验收正文。"""
    items = load(remote)
    by_id = {item["id"]: item for item in items}
    unknown = waits.keys() - by_id.keys()
    if unknown:
        raise ValueError(f"没有待办 {'、'.join(sorted(unknown))}")
    for ident, waiting in waits.items():
        if waiting is None:
            by_id[ident].pop("waiting", None)
            continue
        by_id[ident]["waiting"] = wait_details(*waiting)
    save(remote, items)


def _git(remote: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", f"--git-dir={remote}", *args], capture_output=True, text=True)


_cpu_sample: tuple[float, float] = (0.0, 0.0)


def cpu_seconds() -> float:
    """固定量的单线程纯计算耗时（三次取最慢）；关屏降频时约升 5–8 倍。同一进程 10 分钟内复用上次结果。"""
    global _cpu_sample
    if time.time() - _cpu_sample[0] < 600:
        return _cpu_sample[1]
    # 降频是间歇的，单次采样会撞上短暂的满速：连跑三次取最慢的一次。
    runs = []
    for _ in range(3):
        start = time.perf_counter()
        sum(i % 7 for i in range(3_000_000))
        runs.append(time.perf_counter() - start)
    _cpu_sample = (time.time(), max(runs))
    return _cpu_sample[1]


def condition(remote: Path, repo: Path, when: str | None) -> tuple[bool, str]:
    """→（是否满足，等待说明）。"""
    if not when:
        return True, ""
    kind, _, value = when.partition(":")
    if kind == "publish":
        from shiftboss import verify
        published = (verify.index_of(remote) or {}).get("last_consistent")
        ok = bool(published) and _git(remote, "merge-base", "--is-ancestor", value, published).returncode == 0
        return ok, f"等发布越过 {value[:10]}"
    if kind == "archived":
        from shiftboss.taskbook import Taskbook
        book = Taskbook.find(repo, value)
        return bool(book and book.archived), f"等 {value} 归档"
    if kind == "at":
        return time.time() >= int(value), f"等到 {time.strftime('%H:%M', time.localtime(int(value)))}"
    if kind == "load":
        current = os.getloadavg()[1]
        return current < float(value), f"等负载低于 {value}（现 {current:.1f}）"
    if kind == "cpu":
        current = cpu_seconds()
        return current < float(value), f"等主机不降频：基准低于 {value} 秒（现 {current:.2f}）"
    if kind == "answered":
        from shiftboss import decisions
        open_ids = {item.get("id") for item in decisions.load(repo) if item.get("answer") is None}
        return value not in open_ids, f"等用户{'补充' if value.startswith('E') else '答'} {value}"
    return False, f"条件不认识：{when}"


def summary_lines(repo: Path, remote: Path) -> list[str]:
    lines = []
    sources = {"publish": "发布", "archived": "任务归档", "at": "时间",
               "load": "负载", "cpu": "主机状态", "answered": "用户答复"}
    for item in load(remote):
        when = item.get("when")
        ok, wait = condition(remote, repo, when)
        waiting = item.get("waiting")
        if not ok:
            source = sources.get(when.partition(":")[0], "触发条件")
            status = f"阻塞·{source}｜{wait}"
            if waiting:
                status += f"；{waiting['reason']}"
        elif waiting:
            status = f"阻塞·{waiting['source']}｜{waiting['reason']}"
        else:
            status = "就绪"
        lines.append(f"- {item['id']}｜{status}｜{item['text']}")
    return lines


def ripe(repo: Path, remote: Path) -> list[dict]:
    """条件刚满足、尚未敲过门铃的待办；调用方敲铃后它们记为已通知。"""
    items, fresh = load(remote), []
    for item in items:
        if not item.get("notified") and item.get("when") and condition(remote, repo, item["when"])[0]:
            item["notified"] = True
            fresh.append(item)
    if fresh:
        save(remote, items)
    return fresh


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["add", "done", "list", "wait", "ready"])
    parser.add_argument("value", nargs="?", help="add：要做的事；wait / ready / done：编号")
    parser.add_argument("--when", help="触发条件，见上")
    parser.add_argument("--line", help="关联的任务书名，多个用逗号分隔；提醒未到期不阻止核对新交回")
    parser.add_argument("--on", help="add / wait：等待的结果来源，如页面巡检或工具闸")
    parser.add_argument("--reason", help="add / wait：仍缺哪一项结果")
    args = parser.parse_args(argv)
    from shiftboss.verify import origin
    repo = project_root()
    remote = origin(repo)
    if args.command == "add":
        if not args.value:
            parser.error("add 需要要做的事")
        if bool(args.on) != bool(args.reason):
            parser.error("--on 和 --reason 须一起提供")
        waiting = (args.on, args.reason) if args.on else None
        print(f"已登记 {add(remote, args.value, args.when, args.line, waiting)}")
    elif args.command == "done":
        if not args.value:
            parser.error("done 需要编号")
        done(remote, args.value)
        print(f"已完成 {args.value}")
    elif args.command in ("wait", "ready"):
        if not args.value:
            parser.error(f"{args.command} 需要编号")
        if args.command == "wait" and not (args.on and args.reason):
            parser.error("wait 需要 --on 和 --reason")
        set_waits(remote, {args.value: (args.on, args.reason) if args.command == "wait" else None})
        print(f"{args.value} 已{'登记阻塞' if args.command == 'wait' else '解除结果等待'}")
    else:
        print("\n".join(summary_lines(repo, remote)) or "没有待办")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
