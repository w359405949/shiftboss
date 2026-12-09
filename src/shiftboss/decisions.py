"""待用户定夺的事项：派活方登记后照常推进别的活，用户随时在状态摘要里看到并答复。

用户不一直盯着会话；弹出选择框会让派活方停下等待，期间别的活全部积压。所以需要用户决定的事
一律登记在这里，由 Stop 钩子的状态摘要（`shiftboss brief`）每次列出，用户答复后派活方 `--resolve` 记下答复。
`shiftboss ask` 是立即返回的登记命令，不是交互式问答。登记后继续合并、派发和其他可做事项；
不得另开 Ask／request_user_input、选择框或轮询等待用户答复。只搁置依赖答案的事项，不暂停主线，
也不得把超时、默认选项或未回复当作批准。补充事项同样处理。

用法：
    shiftboss ask "问题" --option "甲：说明" --option "乙：说明" [--recommend 1] [--line 任务书名]
    shiftboss ask --list
    shiftboss ask --resolve <编号> "用户的答复"

要用户补充的数据或证据（操作步骤、截图、文件、本机现场）用 `shiftboss need` 登记，编号以 E 开头，
状态摘要单列「待你补充」，与要用户取舍的「待你定」分开：
    shiftboss need "要补充什么、用来做什么" [--line 任务书名]
    shiftboss need --resolve <编号> "用户补充的内容"

派活方卡住、反复失败或拿不准原因的事用 `shiftboss puzzle` 登记，编号以 P 开头，状态摘要单列「我的困惑」：
不等用户答复、不挡收尾，只让用户看见派活方在哪件事上兜圈子，必要时插手；解决后 `--resolve` 写明原因与处理。
    shiftboss puzzle "卡在哪、试过什么、现在怎么处理；命令失败附复现命令与报错首行" [--line 任务书名,任务书名]
`--line` 列出的线在简报里改为「等 困惑 P…」，不再算可派；隔段重试另登记 `shiftboss todo --when after:30m`。
    shiftboss puzzle --resolve <编号> "查明的原因与处理"
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from shiftboss.config import control_dir
from shiftboss.paths import project_root


def store_path(repo: Path | None = None) -> Path:
    from shiftboss import inbox
    repo = repo or project_root()
    return control_dir(inbox.origin_git_dir(repo)) / "decisions.json"


def load(repo: Path | None = None) -> list[dict]:
    path = store_path(repo)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save(items: list[dict], repo: Path | None = None) -> None:
    path = store_path(repo)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


KINDS = {"decide": "D", "need": "E", "puzzle": "P"}
PROG = {"decide": "ask", "need": "need", "puzzle": "puzzle"}
EMPTY = {"decide": "没有待你定的事项", "need": "没有待你补充的事项", "puzzle": "没有困惑"}


def pending(repo: Path | None = None, kind: str = "decide") -> list[dict]:
    return [item for item in load(repo) if item.get("answer") is None and item.get("kind", "decide") == kind]


def _format_option(index: int, text: str, recommend: int | None) -> str:
    clean = text.rstrip()
    suffix = "（推荐）" if index == recommend and not clean.endswith(("（推荐）", "(推荐)")) else ""
    return f"{index}) {clean}{suffix}"


def summary_lines(items: list[dict]) -> list[str]:
    """状态摘要里每条一行：编号｜登记时间｜问题｜选项（推荐项标出）｜关联任务书。"""
    lines = []
    for item in items:
        cells = [item["id"], item["asked"][5:16].replace("T", " "), item["question"]]
        if item.get("options"):
            cells.append("；".join(_format_option(index, text, item.get("recommend"))
                                  for index, text in enumerate(item["options"], 1)))
        if item.get("line"):
            cells.append(f"关联 {item['line']}")
        lines.append("- " + "｜".join(cells))
    return lines


def need_main(argv: list[str] | None = None) -> int:
    return main(argv, kind="need")


def puzzle_main(argv: list[str] | None = None) -> int:
    return main(argv, kind="puzzle")


def main(argv: list[str] | None = None, kind: str = "decide") -> int:
    parser = argparse.ArgumentParser(prog="shiftboss " + PROG[kind], description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question", nargs="?", help="要用户定夺的问题；与 --resolve 连用时为用户的答复")
    parser.add_argument("--option", action="append", default=[], help="一个选项，可重复")
    parser.add_argument("--recommend", type=int, help="推荐的选项序号（从 1 起）")
    parser.add_argument("--line", help="关联的任务书名")
    parser.add_argument("--list", action="store_true", help="列出未答复的事项")
    parser.add_argument("--resolve", metavar="编号", help="记下用户对该事项的答复")
    args = parser.parse_args(argv)
    items = load()
    if args.resolve:
        item = next((item for item in items if item["id"] == args.resolve), None)
        if item is None:
            raise SystemExit(f"没有事项 {args.resolve}")
        if not args.question:
            raise SystemExit("--resolve 须给出用户的答复原文")
        item["answer"] = args.question
        item["answered"] = datetime.now().isoformat(timespec="seconds")
        save(items)
        print(f"已记下 {item['id']} 的答复")
        return 0
    # 裸词 list 与 todo 的子命令同形，按 --list 处理，不登记成事项。
    if args.list or not args.question or args.question == "list":
        lines = summary_lines(pending(kind=kind))
        print("\n".join(lines) if lines else EMPTY[kind])
        return 0
    if args.recommend is not None and not 1 <= args.recommend <= len(args.option):
        raise SystemExit("--recommend 须是已给选项的序号")
    prefix = KINDS[kind]
    number = max((int(item["id"][1:]) for item in items if item["id"].startswith(prefix)), default=0) + 1
    item = {"id": f"{prefix}{number}", "kind": kind, "asked": datetime.now().isoformat(timespec="seconds"),
            "question": args.question, "options": args.option, "recommend": args.recommend,
            "line": args.line, "answer": None}
    items.append(item)
    save(items)
    print(f"已登记 {item['id']}：{args.question}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
