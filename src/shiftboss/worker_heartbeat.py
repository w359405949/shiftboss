#!/usr/bin/env python3
"""在途任务 10 分钟乙方工作状态专项检查（与 4 小时在线训练全量巡检完全解耦）。

用法：
    shiftboss worker-heartbeat [--json]

设计边界：
1. **只查乙方会话与在途任务书状态**（运行中 / 做完未推 / 进程退出 / 执行中断 / 已推待核对 / 待收尾），
   严禁混入项目业务的全量训练巡检（不碰训练日志、GPU、显存、损失或模型存档）。
2. 采用可扩展的检查器列表 `CHECKERS`；后续需要新增乙方专项巡检项（如配额告警、长期无输出等）
   只需向 `CHECKERS` 追加检查函数，不影响 4 小时训练巡检链路。
3. 末尾输出唯一确定性裁定行 `VERDICT:`：
   - `ALL_CLEAR_CANCEL_TIMER`：所有派出任务已交回收尾（在途/待核对/待收尾均为 0），须立即撤销 10 分钟定时器；
   - `ACTION_NEEDED`：存在需要介入的乙方（已交回待核对、做完未推、进程退出/执行中断、待收尾），按列出的动作处理；
   - `OK_RUNNING`：在途乙方均在正常推进，无需打断，保持 10 分钟定时器继续监听。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import subprocess
from typing import Any, Callable

from shiftboss import inbox, recover
from shiftboss.paths import project_root


@dataclass
class HeartbeatContext:
    repo: Path
    git_dir: Path
    rows: list[tuple[str, str, str, str, str, str]]
    ledger: dict[str, dict[str, Any]]


@dataclass
class HeartbeatReport:
    timestamp: str
    running: list[dict[str, Any]] = field(default_factory=list)
    review_ready: list[dict[str, Any]] = field(default_factory=list)
    done_unpushed: list[dict[str, Any]] = field(default_factory=list)
    interrupted: list[dict[str, Any]] = field(default_factory=list)
    parked_waiting: list[dict[str, Any]] = field(default_factory=list)
    extra_findings: list[dict[str, Any]] = field(default_factory=list)

    @property
    def active_total(self) -> int:
        return (
            len(self.running)
            + len(self.review_ready)
            + len(self.done_unpushed)
            + len(self.interrupted)
            + len(self.parked_waiting)
        )

    @property
    def action_items(self) -> list[dict[str, Any]]:
        return [*self.interrupted, *self.done_unpushed, *self.review_ready, *self.parked_waiting, *self.extra_findings]

    @property
    def verdict(self) -> str:
        if self.action_items:
            return "ACTION_NEEDED"
        if self.running:
            return "OK_RUNNING"
        return "ALL_CLEAR_CANCEL_TIMER"

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "verdict": self.verdict,
            "active_total": self.active_total,
            "running": self.running,
            "review_ready": self.review_ready,
            "done_unpushed": self.done_unpushed,
            "interrupted": self.interrupted,
            "parked_waiting": self.parked_waiting,
            "extra_findings": self.extra_findings,
        }


CheckFn = Callable[[HeartbeatContext, HeartbeatReport], None]


def _dirty_file_count(copy_path: str) -> int | None:
    if not copy_path or copy_path == "—":
        return None
    target = Path(copy_path)
    if not target.exists():
        return None
    proc = subprocess.run(
        ["git", "-C", str(target), "status", "--porcelain"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode != 0:
        return None
    return sum(1 for line in proc.stdout.splitlines() if line.strip())


def check_worker_rows(ctx: HeartbeatContext, report: HeartbeatReport) -> None:
    """扫描收件箱与台账行，分类在跑、已交回待核对、做完未推与异常等待会话。"""
    for name, _scheduled, copy, state, pushed, model in sorted(ctx.rows):
        entry = ctx.ledger.get(name) or {}
        copy_name = Path(copy).name if copy and copy != "—" else "—"
        if state.startswith("在干活"):
            report.running.append({
                "task": name,
                "copy": copy_name,
                "state": state,
                "model": model,
            })
            continue
        if state.startswith("做完了没推"):
            dirty = _dirty_file_count(copy)
            report.done_unpushed.append({
                "task": name,
                "copy": copy_name,
                "state": state,
                "pushed": pushed,
                "dirty_files": dirty,
                "action": f"shiftboss dispatch {name} --recover -m '请完成验证、delivery.md、commit 并 push'",
            })
            continue
        if pushed.startswith("可核对") or (state == "停着" and pushed.startswith("进行中")):
            report.review_ready.append({
                "task": name,
                "copy": copy_name,
                "state": state,
                "pushed": pushed,
                "action": f"shiftboss inbox list && 复核并 shiftboss merge origin/codex/{name}",
            })
            continue
        if state == "停着" and entry and not entry.get("closed"):
            dirty = _dirty_file_count(copy)
            if dirty and dirty > 0:
                report.parked_waiting.append({
                    "task": name,
                    "copy": copy_name,
                    "state": state,
                    "dirty_files": dirty,
                    "action": f"检查副本 {copy} 未提交改动（{dirty} 个文件），视情况 --recover 或 --close",
                })


def check_interrupted_sessions(ctx: HeartbeatContext, report: HeartbeatReport) -> None:
    """复用 recover.running_lines 检出进程退出或执行中断的在途线。"""
    already = {item["task"] for item in report.interrupted}
    for name, state in recover.running_lines(ctx.repo):
        if name in already:
            continue
        report.interrupted.append({
            "task": name,
            "state": state,
            "action": f"shiftboss dispatch {name} --recover",
        })


# 可扩展的乙方专项检查链：后续新增 10 分钟乙方检查直接注册到这里。
CHECKERS: tuple[CheckFn, ...] = (
    check_worker_rows,
    check_interrupted_sessions,
)


def inspect_workers(repo: Path) -> HeartbeatReport:
    git_dir = inbox.origin_git_dir(repo)
    rows, ledger, _active, _live = inbox.status_rows(repo, git_dir)
    ctx = HeartbeatContext(repo=repo, git_dir=git_dir, rows=rows, ledger=ledger)
    report = HeartbeatReport(timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    for checker in CHECKERS:
        checker(ctx, report)
    return report


def format_report(report: HeartbeatReport) -> str:
    lines = [
        f"[worker-heartbeat] {report.timestamp} | in_flight={report.active_total} "
        f"(running={len(report.running)}, review={len(report.review_ready)}, "
        f"unpushed={len(report.done_unpushed)}, interrupted={len(report.interrupted)}, "
        f"parked_dirty={len(report.parked_waiting)})",
    ]
    for item in report.running:
        lines.append(f"  [RUNNING]     {item['task']} | {item['copy']} | {item['state']} ({item['model']})")
    for item in report.interrupted:
        lines.append(f"  [INTERRUPTED] {item['task']} | {item['state']} -> {item['action']}")
    for item in report.done_unpushed:
        dirty_text = f", dirty={item['dirty_files']}" if item.get("dirty_files") is not None else ""
        lines.append(f"  [UNPUSHED]    {item['task']} | {item['copy']} | {item['state']}{dirty_text} -> {item['action']}")
    for item in report.review_ready:
        lines.append(f"  [REVIEW]      {item['task']} | {item['copy']} | {item['pushed']} -> {item['action']}")
    for item in report.parked_waiting:
        lines.append(f"  [PARKED]      {item['task']} | {item['copy']} | dirty={item['dirty_files']} -> {item['action']}")
    for item in report.extra_findings:
        lines.append(f"  [FINDING]     {item}")
    lines.append(f"VERDICT: {report.verdict}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="10 分钟在途乙方工作状态专项检查（与 4 小时在线训练巡检解耦）",
    )
    ap.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    args = ap.parse_args(argv)
    repo = project_root()
    report = inspect_workers(repo)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
