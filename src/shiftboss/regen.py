#!/usr/bin/env python3
"""合并之后按固定顺序重新生成派生物，并跑一遍闸。

    shiftboss regen            # 生成 ＋ 跑闸
    shiftboss regen --check    # 只跑闸，不生成

**为什么要有这个入口**：顺序写在项目文档里、靠人记得跑，2026-09-02 我一天里漏了
三次——两次是同一条合同报「写回链与发布 target 脱节」，一次是模块图视图过期。
**每次都不是不知道，是合并完转头去核下一条线了。**
一条能跑的命令拦得住，一段文档拦不住。

**这份是工作流的通用外壳，具体跑什么由项目给。** 项目在仓库根放一个
`regen.json`：

    {"stages": [{"name": "…", "command": ["python", "-B", "-m", "…"],
                 "inputs": ["路径前缀/"], "after": ["上游阶段"]}, …],
     "gates": [["python", "-B", "-m", "..."], …]}

只跑输入被改动的阶段及其下游；`--full` 按顺序跑全部阶段，即完整生成。
旧格式 `steps`（每次全跑）仍可用，迁完即撤。

没有这个文件就什么都不做并说明——**不要在这里写死任何项目专有的模块名**。
"""

from __future__ import annotations
from shiftboss.paths import project_root

import argparse
import codecs
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from shiftboss.outputs import CATALOG, REPORT_ENV, SCHEMA, catalog_document, exact_paths, merge_catalog

REPO = project_root()


def load_plan() -> dict:
    """
    顺序由项目的生成计划给（`shiftboss.toml` 的 `[regen] plan`），**这里不写死任何项目专有的模块名**
    """
    from shiftboss import config
    path = REPO / config.plan_file()
    if not path.exists():
        raise SystemExit(
            f"没有 {path}。这份脚本是通用外壳，要跑什么由项目在生成计划里给：\n"
            '  {"steps": [[…生成命令…]], "gates": [[…闸…]]}')
    from shiftboss.state import read_state
    return read_state(path)


def test_ownership(plan: dict) -> dict[str, str]:
    """Derive test ownership from runnable unittest commands, never a second list."""
    layers = plan["gate_layers"]
    gates = plan["gates"]
    indices = [index for layer in layers.values() for index in layer["gates"]]
    if sorted(indices) != list(range(len(gates))):
        missing = [i for i in range(len(gates)) if i not in indices]
        extra = sorted({i for i in indices if indices.count(i) > 1 or i >= len(gates)})
        detail = "；".join(filter(None, [
            "未归层：" + "、".join(f"{i} {' '.join(gates[i])}" for i in missing) if missing else "",
            f"重复或越界下标：{extra}" if extra else ""]))
        raise ValueError(f"每道闸必须恰好归属一层（{detail}；gates 中间插入会使其后下标顺移）")
    owners = {}
    for name, layer in layers.items():
        if not layer["gates"]:
            raise ValueError(f"{name}: 层没有可运行的闸")
        for required in layer.get("requires", []):
            if required not in layers:
                raise ValueError(f"{name}: 未知依赖层 {required}")
        for index in layer["gates"]:
            command = gates[index]
            if command[:4] != ["python", "-B", "-m", "unittest"]:
                continue
            for module in command[4:]:
                if module.startswith("-"):
                    continue
                path = module.replace(".", "/") + ".py"
                if path in owners:
                    raise ValueError(f"测试重复归层：{path}")
                owners[path] = name
    return owners


def validate_layers(plan: dict) -> dict[str, str]:
    owners = test_ownership(plan)
    if plan.get("test_root"):
        actual = {path.relative_to(REPO).as_posix()
                  for path in (REPO / plan["test_root"]).rglob("test_*.py")}
        missing, stale = actual - owners.keys(), owners.keys() - actual
    else:
        # 没声明测试根就不查未归层，只查登记的模块是否存在。
        missing, stale = set(), {path for path in owners if not (REPO / path).is_file()}
    if missing or stale:
        raise ValueError(f"测试归层不完整：未归层={sorted(missing)}；不存在={sorted(stale)}")
    layers = plan["gate_layers"]
    for names in [plan["always_layers"], *plan["path_layers"].values()]:
        if not set(names) <= layers.keys():
            raise ValueError(f"路径规则引用未知层：{names}")
    return owners


STAGE_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
SHELL_CHARS = re.compile(r"[;&|<>`$\n]")


def matches_prefix(path: str, prefix: str) -> bool:
    return path == prefix or (prefix.endswith("/") and path.startswith(prefix))


# 「完整生成」只是按顺序跑全部阶段，套壳本身没有代码；阶段细节只在各自的命令里。
# 防跑偏靠这里与 `merge_catalog`：一条命令只调一个模块、不串第二条命令，一个产物只归一个阶段。
def validate_stages(plan: dict) -> list[dict] | None:
    """生成计划的 `stages`；仍用旧格式 `steps` 时为 None。"""
    stages = plan.get("stages")
    if stages is None:
        return None
    if plan.get("steps"):
        raise ValueError("stages 与 steps 不能同时声明")
    names: list[str] = []
    commands: set[tuple[str, ...]] = set()
    from shiftboss import config
    from shiftboss.testguard import command_identity
    prefixes = config.load(REPO).get("verify", {}).get("runtime_prefixes", [])
    for stage in stages:
        name, command = stage.get("name"), stage.get("command")
        if not isinstance(name, str) or not STAGE_NAME.fullmatch(name) or name in names:
            raise ValueError(f"阶段名须唯一且为小写短横线：{name!r}")
        valid = isinstance(command, list) and all(isinstance(arg, str) for arg in command)
        logical = list(command_identity(command, prefixes)) if valid else []
        python = (len(logical) >= 4 and logical[:3] == ["python", "-B", "-m"]
                  and "-m" not in logical[4:] and "-c" not in logical[3:])
        node = (len(logical) >= 2 and logical[0] == "node"
                and logical[1].endswith((".mjs", ".js")) and not logical[1].startswith(("-", "/"))
                and not any(arg.startswith("-e") or arg in ("-p", "--eval", "--print") for arg in logical[1:]))
        if (not (python or node) or any(SHELL_CHARS.search(arg) for arg in logical)):
            raise ValueError(f"{name}: 命令只能是 python -B -m <一个模块> [参数] 或 node <仓库内脚本> [参数]，不串接其他命令")
        if tuple(logical) in commands:
            raise ValueError(f"{name}: 与其他阶段命令重复")
        inputs = stage.get("inputs")
        if not isinstance(inputs, list) or not inputs or not all(isinstance(p, str) and p for p in inputs):
            raise ValueError(f"{name}: 须声明输入路径前缀 inputs")
        after = stage.get("after", [])
        if not isinstance(after, list) or not set(after) <= set(names):
            raise ValueError(f"{name}: after 只能引用排在它前面的阶段：{after}")
        names.append(name)
        commands.add(tuple(logical))
    return stages


def select_stages(stages: list[dict], paths: list[str] | None, requested: list[str],
                  catalog_stages: set[str]) -> list[dict]:
    """输入改动的、点名的、从未生成过的阶段，连同全部下游；`paths` 为 None 即全量。"""
    names = [stage["name"] for stage in stages]
    unknown = set(requested) - set(names)
    if unknown:
        raise ValueError(f"未知阶段：{sorted(unknown)}")
    selected = set(names) if paths is None else set(requested) | (set(names) - catalog_stages)
    for stage in stages:
        if paths and any(matches_prefix(path, prefix) for path in paths for prefix in stage["inputs"]):
            selected.add(stage["name"])
        if selected & set(stage.get("after", [])):
            selected.add(stage["name"])
    return [stage for stage in stages if stage["name"] in selected]


def previous_catalog() -> dict | None:
    path = REPO / CATALOG
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def with_closure(stages: list[dict], root: Path | None = None) -> list[dict]:
    """声明的输入加上项目命令算出的代码读取闭包：生成计划只声明数据输入，代码依赖不手抄进计划。"""
    from shiftboss import config
    command = config.closure_command(root)
    if not command:
        return stages
    if command[0] == "python":
        command = [sys.executable, *command[1:]]
    timed_out = None
    try:
        done = subprocess.run(command, cwd=root or REPO, capture_output=True, text=True, encoding="utf-8", timeout=600)
        stdout, stderr, returncode = done.stdout, done.stderr, done.returncode
    except subprocess.TimeoutExpired as error:
        timed_out = error
        # TimeoutExpired retains raw bytes even when run(text=True) was used.
        stdout, stderr, returncode = error.stdout or b"", error.stderr or b"", None
    if timed_out is not None or returncode:
        from shiftboss import process_output
        from shiftboss.verify import origin
        cwd = root or REPO
        remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=cwd,
                                capture_output=True, text=True)
        directory = (config.artifact_dir(origin(cwd), cwd) / "verification" / "closure-failures"
                     if remote.returncode == 0 else cwd / "out" / "generation-checks" / "closure-failures")
        directory.mkdir(parents=True, exist_ok=True)
        # Every failure owns its original output; a later retry cannot overwrite it.
        record = Path(tempfile.mkdtemp(prefix=f"{time.time_ns()}-", dir=directory))
        outputs = {}
        for name, text in (("stdout", stdout), ("stderr", stderr)):
            data = text if isinstance(text, bytes) else text.encode("utf-8")
            path = record / f"{name}.log"
            with process_output.writer(path, cwd) as output:
                output.write(data)
            outputs[name] = {"path": str(path), "bytes": len(data),
                             "sha256": hashlib.sha256(data).hexdigest()}
        source = subprocess.run(["git", "rev-parse", "HEAD"], cwd=cwd,
                                capture_output=True, text=True)
        (record / "result.json").write_text(json.dumps({
            "command": command, "cwd": str(cwd), "returncode": returncode,
            "timed_out": timed_out is not None,
            "timeout_seconds": timed_out.timeout if timed_out is not None else None,
            "source": source.stdout.strip() if source.returncode == 0 else None,
            "outputs": outputs,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        error = stderr.strip() or stdout.strip()
        if isinstance(error, bytes):
            error = error.decode("utf-8", errors="replace")
        preview = error if len(error) <= 1500 else error[:1000] + "\n…\n" + error[-500:]
        if timed_out is not None:
            raise ValueError(f"闭包命令超时（{timed_out.timeout} 秒，{' '.join(command)}）：{preview}\n完整原件：{record / 'result.json'}") from timed_out
        raise ValueError(f"闭包命令失败（{' '.join(command)}）：{preview}\n完整原件：{record / 'result.json'}")
    closure = json.loads(stdout)
    unknown = set(closure) - {stage["name"] for stage in stages}
    if unknown:
        raise ValueError(f"闭包命令给出未知阶段：{sorted(unknown)}")
    return [{**stage, "inputs": [*stage["inputs"], *closure.get(stage["name"], [])]} for stage in stages]


def stage_selection(stages: list[dict], args) -> list[dict]:
    # 点名阶段只连带下游；干净检出的清单缺席不应把它扩大成全量。
    if args.stage:
        return select_stages(stages, [], args.stage, {stage["name"] for stage in stages})
    stages = with_closure(stages)
    old = previous_catalog() or {}
    done = {p["stage"] for p in old.get("producers") or [] if p.get("stage")}
    paths = None if args.full else generation_paths(
        changed_paths(args.base), change_base(args.base), None)
    if paths:
        print(f"生成输入改动 {len(paths)} 个路径（基准 {args.base or 'merge-base'}）", flush=True)
    return select_stages(stages, paths, args.stage, done)


def change_base(base: str | None = None) -> str:
    """共同基准用于路径枚举和分节比较；工作树内容不能替换成 HEAD。"""
    if base is None:
        merge_head = subprocess.run(["git", "rev-parse", "--verify", "-q", "MERGE_HEAD"],
                                    cwd=REPO, capture_output=True)
        base = "HEAD" if merge_head.returncode == 0 else subprocess.run(
            ["git", "merge-base", "HEAD", "origin/main"], cwd=REPO,
            check=True, capture_output=True, text=True).stdout.strip()
    return base


def changed_paths(base: str | None = None) -> list[str]:
    """Include commits, index, worktree, both sides of renames and new files."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=REPO, check=True,
                              capture_output=True).stdout.decode("utf-8")
    base = change_base(base)
    tracked = git("diff", "--name-only", "--no-renames", "-z", "--end-of-options", base, "--")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(filter(None, (tracked + untracked).split("\0"))))


def select_layers(plan: dict, paths: list[str], requested: list[str] | None = None) -> list[str]:
    owners = test_ownership(plan)
    layers = plan["gate_layers"]
    selected = set(plan["always_layers"]) | set(requested or [])
    if not selected <= layers.keys():
        raise ValueError(f"未知层：{sorted(selected - layers.keys())}")
    for path in paths:
        if path in owners:
            selected.add(owners[path])
            continue
        matches = [prefix for prefix in plan["path_layers"] if
                   path == prefix or (prefix.endswith("/") and path.startswith(prefix))]
        if matches:
            selected.update(plan["path_layers"][max(matches, key=len)])
        else:
            # New source roots cannot silently escape the gates.
            selected.update(layers)
    pending = list(selected)
    while pending:
        for required in layers[pending.pop()].get("requires", []):
            if required not in selected:
                selected.add(required)
                pending.append(required)
    return [name for name in layers if name in selected]


def changed_files() -> dict[str, str]:
    """工作树里相对 HEAD 有改动或未跟踪的文件及其内容摘要；不存在的记为空串。"""
    listed = subprocess.run(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
                            cwd=REPO, check=True, capture_output=True).stdout.decode("utf-8").split("\0")
    out = {}
    for row in listed:
        if len(row) < 4:
            continue
        name = row[3:]
        path = REPO / name
        out[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    return out


def observed_writes(before: dict[str, str], after: dict[str, str]) -> set[str]:
    """两次快照之间内容变了且运行后仍存在的文件（新建、改写、恢复原样都算）。

    删除不算写入：退役的旧产物与临时文件不是发布，口径同 `shiftboss.outputs` 对 Python 删除的处理。
    """
    return {name for name in before.keys() | after.keys()
            if before.get(name) != after.get(name) and (REPO / name).is_file()}


def run_producer(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    """透传生产端真实输出，同时保留两条原始输出供失败诊断使用。"""
    def drain(stream):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        parts = []
        while chunk := stream.read1(65536):
            value = decoder.decode(chunk)
            parts.append(value)
            if value:
                print(value, end="", flush=True)
        tail = decoder.decode(b"", final=True)
        parts.append(tail)
        if tail:
            print(tail, end="", flush=True)
        return "".join(parts)

    with subprocess.Popen(command, cwd=str(REPO), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env={**env, "PYTHONUNBUFFERED": "1"}) as process:
        with ThreadPoolExecutor(max_workers=2) as readers:
            stdout = readers.submit(drain, process.stdout)
            stderr = readers.submit(drain, process.stderr)
            code = process.wait()
            return subprocess.CompletedProcess(command, code, stdout.result(), stderr.result())


def run_all(label: str, cmds: list[list[str]], *, stop_on_failure: bool = False,
            outputs: list[dict] | None = None, parallel: bool = False, on_output=None,
            names: list[str] | None = None, after: list[list[str]] | None = None) -> bool:
    """`after` 给出各命令的上游阶段名：失败只跳过其下游，其余分支照跑，一轮报出全部独立失败。

    没给 `after` 时按 `stop_on_failure` 失败即停；上游不在本次选中范围内的视为已满足。
    """
    if parallel and (outputs is not None or stop_on_failure or after is not None):
        raise ValueError("有产物依赖或失败即停的命令必须顺序执行")
    ok = True
    report_root = None
    if outputs is not None:
        parent = REPO / "out" / "producer-outputs"
        parent.mkdir(parents=True, exist_ok=True)
        report_root = Path(tempfile.mkdtemp(prefix="run-", dir=parent))

    def run_one(number: int, command: list[str]) -> tuple[bool, str]:
        lines: list[str] = []
        # 和调用入口用同一个 Python，不依赖 shell 是否激活了项目环境。
        cmd = [sys.executable, *command[1:]] if command[0] == "python" else command
        shown = subprocess.list2cmdline(command)
        started = time.monotonic()
        env = os.environ.copy()
        env.pop(REPORT_ENV, None)
        report_path = report_root / f"{number}.json" if report_root else None
        if report_path:
            env[REPORT_ENV] = str(report_path)
        try:
            # Node 生产端没有 Python 的审计钩子：它只声明产物，写了什么由这里前后对照工作树独立观察。
            from shiftboss import config
            from shiftboss.testguard import command_identity
            logical = command_identity(command, config.load(REPO).get("verify", {}).get("runtime_prefixes", []))
            before = changed_files() if report_path and logical[0] == "node" else None
            if outputs is not None:
                proc = run_producer(cmd, env)
            else:
                proc = subprocess.run(cmd, cwd=str(REPO), capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", env=env)
            if proc.returncode == 0 and report_path:
                report = json.loads(report_path.read_text(encoding="utf-8"))
                if report.get("schema") != SCHEMA:
                    raise ValueError("生产端没有给出受支持的产物报告")
                if before is not None:
                    declared = set(exact_paths(report["files"]))
                    written = observed_writes(before, changed_files()) - {report_path.relative_to(REPO).as_posix()}
                    if not written <= declared:
                        raise ValueError(f"Node 生产端写了未声明的文件：{sorted(written - declared)[:10]}")
                    report = {**report, "written": sorted(written), "retained": sorted(declared - written)}
                files = exact_paths(report["files"])
                actual = set(exact_paths(report["written"])) | set(exact_paths(report["retained"]))
                if set(files) != actual:
                    raise ValueError("生产端产物声明与实际不符；仅报告，不自动扩展")
                entry = {"command": command, "files": files}
                if names:
                    entry = {"stage": names[number - 1], **entry}
                outputs.append(entry)
                if on_output:
                    on_output(outputs)
        except OSError as exc:
            proc = subprocess.CompletedProcess(cmd, 1, "", str(exc))
        except (ValueError, KeyError, TypeError) as exc:
            proc = subprocess.CompletedProcess(cmd, 1, "", str(exc))
        out = (proc.stdout + proc.stderr).strip()
        tail = out.splitlines()
        mark = "✔" if proc.returncode == 0 else "✘"
        lines.append(f"  {mark} {label} {number}/{len(cmds)} {shown}  ({int(time.monotonic() - started)}s)")
        if proc.returncode == 0 and report_path:
            lines.append(f"      生产端声明 {len(files)} 个路径；实写 {len(report['written'])}，"
                  f"原样 {len(report['retained'])}；{report_path}")
        if proc.returncode != 0:
            for line in tail[-4:]:
                lines.append(f"      {line[:160]}")
            # **红了就把整份输出落盘。** 上面这 4 行尾巴恰好是 unittest 的汇总
            # （「Ran N tests / FAILED」），**永远不是那条 traceback**——
            # 2026-09-02 我因此只知道「errors=1」，不知道是哪一页，
            # 只能整批重跑一遍七分钟，而那一遍还碰巧过了。
            # 文件名从命令里取，但**只留能进文件名的字符**——
            # 命令里带引号/分号时直接拼会得到非法路径（我第一版就是这么写的，
            # 反证时立刻 OSError）。取不出名字就用序号兜底。
            safe = re.sub(r"[^0-9A-Za-z._-]+", "-", shown).strip("-")[:60]
            log = REPO / "out" / "regen-failures" / f"{number}-{safe or 'gate'}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(out, encoding="utf-8")
            lines.append(f"      完整输出：{log}")
        return proc.returncode == 0, "\n".join(lines)

    if parallel and cmds:
        # Each worker drains its own stdout/stderr. Only this thread prints a
        # complete result group, so concurrent failures never mix their logs.
        with ThreadPoolExecutor(max_workers=len(cmds)) as executor:
            pending = [executor.submit(run_one, number, command)
                       for number, command in enumerate(cmds, 1)]
            for future in as_completed(pending):
                success, output = future.result()
                print(output, flush=True)
                ok = success and ok
    else:
        blocked: set[str] = set()
        for number, command in enumerate(cmds, 1):
            if after is not None:
                upstream = [name for name in after[number - 1] if name in blocked]
                if upstream:
                    blocked.add(names[number - 1])
                    print(f"  ⤼ {label} {number}/{len(cmds)} {names[number - 1]}  跳过：上游 {'、'.join(upstream)} 未成功", flush=True)
                    ok = False
                    continue
            success, output = run_one(number, command)
            print(output, flush=True)
            ok = success and ok
            if not success:
                if after is not None:
                    blocked.add(names[number - 1])
                elif stop_on_failure:
                    return False
    return ok


CHECKS_DIR = "generation-checks"


def checks_dir() -> Path:
    from shiftboss import config
    from shiftboss.verify import origin
    return config.artifact_dir(origin(REPO), REPO) / CHECKS_DIR


def closure_input_identity(paths: list[Path]) -> list:
    """读取显式环境输入的实际字节与完整目录成员，不以 mtime/大小代替内容。"""
    entries = []
    def file_entry(path: Path, name: str) -> list:
        if not path.is_file():
            raise ValueError(f"闭包环境输入不是文件：{path}")
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        return ['file', name, str(path.resolve(strict=True)), digest]
    def fail(error):
        raise error
    for path in paths:
        if path.is_file():
            entries.append([str(path), file_entry(path, '.')])
        elif path.is_dir():
            members = []
            seen = set()
            for directory, directories, files in os.walk(path, followlinks=True, onerror=fail):
                current = Path(directory)
                target = current.resolve(strict=True)
                members.append(['directory', current.relative_to(path).as_posix(), str(target)])
                if target in seen:
                    directories[:] = []
                    continue
                seen.add(target)
                directories.sort()
                for name in sorted(files):
                    file = current / name
                    members.append(file_entry(file, file.relative_to(path).as_posix()))
            entries.append([str(path), members])
        else:
            raise ValueError(f"闭包环境输入不存在：{path}；缺少环境包时请用户自行安装")
    return entries


def closure_identity(stages: list[dict]) -> str | None:
    """只忽略项目已声明的非生成路径；不拿上次闭包文件表推断新输入。

    闭包分析针对仓库来源。保留全部其余跟踪路径（含文件模式和对象），
    因而新增文件、动态目录和分析器本身的变化都会失效。相关脏文件或
    非忽略的新文件不以 HEAD 冒充当前来源，也不读写持久缓存。
    """
    from shiftboss import config
    skip = config.generation_check_skip(REPO)
    def relevant(path: str) -> bool:
        return not any(matches_prefix(path, prefix) for prefix in skip)
    def git(*arguments):
        done = subprocess.run(["git", *arguments], cwd=REPO, capture_output=True)
        return done.stdout if done.returncode == 0 else None
    changed = git("diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
    added = git("ls-files", "--others", "--exclude-standard", "-z")
    tree = git("ls-tree", "-r", "-z", "HEAD")
    if any(value is None for value in (changed, added, tree)):
        return None
    if any(relevant(os.fsdecode(path)) for path in (changed + added).split(b"\0") if path):
        return None
    entries = []
    for entry in tree.split(b"\0"):
        if entry and relevant(os.fsdecode(entry.split(b"\t", 1)[1])):
            entries.append(entry.hex())
    identity = {"schema": 2, "root": str(REPO.resolve()), "stages": stages,
                "command": config.closure_command(REPO), "python": sys.executable,
                "skip": skip, "entries": entries,
                "environmentInputs": closure_input_identity(config.closure_inputs(REPO))}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def closure_stages(stages: list[dict]) -> list[dict]:
    """完整来源身份相同的并发调用只分析一次；不缩小失效范围。"""
    while True:
        identity = closure_identity(stages)
        if identity is None:
            return with_closure(stages)
        cache = checks_dir() / f"closure-v2-{identity}.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        # 锁文件不删除：删除会让后来的调用锁住另一个 inode，与已有等待者并发。
        with cache.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # 等待期间可能切换 HEAD、改输入或出现新文件，不能复用等待前的身份。
            if closure_identity(stages) != identity:
                continue
            if cache.is_file():
                return json.loads(cache.read_text(encoding="utf-8"))
            closed = with_closure(stages)
            # 分析期间有写入时只返回本次结果，不把它登记为另一个来源的缓存。
            if closure_identity(stages) == identity:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache.parent,
                                                 prefix=cache.name, suffix=".tmp", delete=False) as stream:
                    json.dump(closed, stream, ensure_ascii=False)
                os.replace(stream.name, cache)
            return closed


def generation_paths(paths: list[str], base: str, head: str | None) -> list[str]:
    """过滤工作流执行登记；生成阶段及未知计划字段的改动仍交真实生成守卫。"""
    import tomllib
    from shiftboss import config
    remaining = list(paths)
    def shown(ref: str | None, path: str) -> str | None:
        if ref is None:
            current = REPO / path
            return current.read_text(encoding="utf-8") if current.is_file() else None
        result = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=REPO, capture_output=True, text=True)
        return result.stdout if result.returncode == 0 else None
    if "shiftboss.toml" in remaining:
        before, after = shown(base, "shiftboss.toml"), shown(head, "shiftboss.toml")
        if before is not None and after is not None and (
                tomllib.loads(before).get("regen", {}) == tomllib.loads(after).get("regen", {})):
            remaining.remove("shiftboss.toml")
    plan = config.plan_file(REPO)
    if plan in remaining:
        before, after = shown(base, plan), shown(head, plan)
        if before is not None and after is not None:
            old, new = json.loads(before), json.loads(after)
            # 仅 gates/gate_layers 是检查的执行登记；不忽略 stages/steps 或未知键。
            if isinstance(old, dict) and isinstance(new, dict) and (
                    {k: v for k, v in old.items() if k not in {"gates", "gate_layers"}} ==
                    {k: v for k, v in new.items() if k not in {"gates", "gate_layers"}}):
                remaining.remove(plan)
    return remaining


def generation_check_paths(paths: list[str]) -> list[str]:
    """先按项目已声明的分支核对排除项过滤，不为全被排除的改动求代码闭包。"""
    from shiftboss import config
    skip = config.generation_check_skip(REPO)
    return [p for p in paths if not any(matches_prefix(p, prefix) for prefix in skip)]


def affected_stages(stages: list[dict], paths: list[str]) -> list[dict]:
    """改动路径命中输入（含代码闭包）的阶段及其下游；不把「从未生成过」的阶段算进来，项目登记的宽输入不计。"""
    paths = generation_check_paths(paths)
    return select_stages(stages, paths, [], {stage["name"] for stage in stages}) if paths else []


def branch_check(ref: str) -> int:
    """分支改到生成输入时，在全新检出里只跑受影响的阶段（用户定 D43：只测受影响的这一块）。

    在独立 worktree 里跑，不碰副本工作树；结果和原件按提交号放进共用 out，供合并核对。
    """
    from shiftboss import config
    def git(*args, cwd=REPO):
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    head = git("rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()
    base = git("merge-base", head, "origin/main").stdout.strip() if head else ""
    if not head or not base:
        print(f"认不出 {ref} 或它与 origin/main 的共同祖先；先 git fetch origin")
        return 1
    paths = generation_paths(sorted(filter(None, git("diff", "--name-only", "--no-renames", base, head).stdout.splitlines())), base, head)
    paths = generation_check_paths(paths)
    stages = validate_stages(load_plan())
    chosen = affected_stages(closure_stages(stages), paths) if stages and paths else []
    if not chosen:
        print(f"{head[:12]} 相对 origin/main 没有改到生成输入，不用核对。")
        return 0
    print(f"{head[:12]} 改到生成输入；受影响阶段（{len(chosen)}/{len(stages)}）：{', '.join(s['name'] for s in chosen)}", flush=True)
    started = time.time()
    checks = checks_dir()
    scratch = REPO / "out"
    scratch.mkdir(exist_ok=True)
    worktree = Path(tempfile.mkdtemp(prefix="branch-check-", dir=scratch))
    worktree.rmdir()
    try:
        added = git("worktree", "add", "--detach", "--quiet", str(worktree), head)
        if added.returncode:
            print(f"建全新检出失败：{added.stderr.strip()}")
            return 1
        name = config.local_config_file(REPO)
        if name and (REPO / name).is_file():
            (worktree / name).write_bytes((REPO / name).read_bytes())
        selected_args = [argument for stage in chosen for argument in ("--stage", stage["name"])]
        command = [sys.executable, "-B", "-m", "shiftboss.regen", "--steps", *selected_args]
        done = subprocess.run(command, cwd=worktree, capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
        output = done.stdout + done.stderr
        # 终端只预览末尾；完整回显和失败阶段日志必须先搬出即将删除的检出。
        from shiftboss.process_output import writer
        evidence_root = checks / head
        evidence_root.mkdir(parents=True, exist_ok=True)
        evidence = Path(tempfile.mkdtemp(prefix="run-", dir=evidence_root))
        diagnostics = {"directory": str(evidence), "command": command,
                       "cwd": str(worktree), "returncode": done.returncode}
        for key, content in (("stdout", done.stdout), ("stderr", done.stderr), ("output", output)):
            path = evidence / f"{key}.log"
            with writer(path, REPO) as stream:
                stream.write(content)
            diagnostics[key] = str(path)
        failures = worktree / "out" / "regen-failures"
        diagnostics["failure_logs"] = []
        if failures.is_dir():
            retained = evidence / "out" / "regen-failures"
            shutil.copytree(failures, retained)
            diagnostics["failure_logs"] = [
                {"original": str(path), "retained": str(retained / path.relative_to(failures))}
                for path in sorted(failures.rglob("*.log")) if path.is_file()]
        (evidence / "command.json").write_text(
            json.dumps({"head": head, "base": base, **diagnostics}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("\n".join(output.rstrip().splitlines()[-25:]), flush=True)
        print(f"完整回显：{diagnostics['output']}；失败日志索引：{evidence / 'command.json'}", flush=True)
    finally:
        git("worktree", "remove", "--force", str(worktree))
    ok = done.returncode == 0
    record = {"head": head, "base": base, "ok": ok, "returncode": done.returncode,
              "diagnostics": diagnostics, "stages": [s["name"] for s in chosen],
              "inputs": sorted({p for p in paths if any(matches_prefix(p, prefix) for s in chosen for prefix in s["inputs"])}),
              "seconds": round(time.time() - started, 1), "at": time.time()}
    target = checks / f"{head}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{'通过' if ok else '失败'}：{len(chosen)} 个阶段，{record['seconds']}s；已记 {target}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="只跑闸，不重新生成")
    ap.add_argument("--steps", action="store_true", help="只重新生成，不跑闸")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--layer", action="append", default=[], help="指定层，可重复；仍带依赖层")
    group.add_argument("--all", action="store_true", help="明确跑全部层")
    ap.add_argument("--base", help="与此 Git 提交比较；默认合并前 HEAD 或与 origin/main 的共同祖先")
    ap.add_argument("--list", action="store_true", help="只显示实际选层与生成计划")
    ap.add_argument("--full", action="store_true", help="完整生成：按顺序跑全部阶段")
    ap.add_argument("--stage", action="append", default=[], help="点名阶段，可重复；连同下游")
    ap.add_argument("--branch-check", nargs="?", const="HEAD", metavar="REF",
                    help="在全新检出里只跑该提交（默认 HEAD）相对 origin/main 改到的生成阶段，结果写入共用 out 供合入核对")
    args = ap.parse_args(argv)
    if args.branch_check:
        return branch_check(args.branch_check)
    if args.full and args.stage:
        ap.error("--full 与 --stage 不能一起使用")
    if args.check and args.steps:
        ap.error("--check 与 --steps 不能一起使用")
    if args.steps and (args.layer or args.all):
        ap.error("--steps 是完整生成入口，不能指定闸层")

    # **手工恢复那条路也要下锁。** `shiftboss.merge` 一进门就下锁，可
    # 「`git merge --no-commit` ＋ 这里 ＋ `git commit --no-edit`」那条路没有入口
    # 能下——而它同样是「合并没提交完」的状态：这期间任何一次无关的 `git commit`
    # 都会把整个索引连同 `MERGE_HEAD` 一起交掉，闸一步没跑。
    from shiftboss.state import acquire_merge_lock, release_merge_lock, lock_path
    holding = False
    if (REPO / ".git" / "MERGE_HEAD").exists() and not lock_path(REPO).exists():
        acquire_merge_lock(REPO, "why=手工合并恢复中(shiftboss.regen)")
        holding = True
    try:
        return _run(args)
    finally:
        if holding:
            release_merge_lock(REPO)


def _run(args) -> int:
    """
    合并后按固定顺序重新生成派生物并跑闸

    `--check` 只跑闸不生成
    """
    plan = load_plan()
    try:
        stages = validate_stages(plan)
    except ValueError as exc:
        print(f"生成计划无效：{exc}")
        return 1
    if stages is None and (args.full or args.stage):
        print("生成计划仍是 steps 格式，没有阶段可选")
        return 1
    ok = True
    selected = None
    generate = True
    if "gate_layers" in plan:
        try:
            validate_layers(plan)
            paths = [] if args.layer or args.all or args.steps else changed_paths(args.base)
            selected = select_layers(plan, paths, list(plan["gate_layers"]) if args.all else args.layer)
        except (ValueError, KeyError, subprocess.CalledProcessError) as exc:
            print(f"选层失败：{exc}")
            return 1
        generate = (args.steps or args.full or bool(args.stage)
                    or any(plan["gate_layers"][name].get("generate", False) for name in selected))
        print("只生成（--steps），不选闸" if args.steps else f"改动路径 {len(paths)} 个；选层：{', '.join(selected)}", flush=True)
        print(f"本次生成：{'是' if generate and not args.check else '否'}", flush=True)
    elif args.layer:
        print("regen.json 没有声明分层，不能指定 --layer")
        return 1
    if args.list:
        # **`--list` 要真的把要跑的东西列出来。** 只报选层不报命令，
        # 等于让人拿它当「能看到这一步」的判据时无从核对——
        # 2026-09-09 一份任务书就因为这条判据不可能满足而挂了待议。
        chosen = stage_selection(stages, args) if stages is not None else None
        if chosen is not None:
            print(f"生成阶段（{len(chosen)}/{len(stages)}）：{', '.join(s['name'] for s in chosen) or '无'}", flush=True)
        for label, commands in (("生成步骤", (plan.get("steps") or []) if chosen is None
                                 else [s["command"] for s in chosen]),
                                ("闸", [plan["gates"][i] for name in selected
                                       for i in plan["gate_layers"][name].get("gates", [])]
                                 if plan.get("gate_layers") else plan.get("gates") or [])):
            print(f"{label}（{len(commands)} 条）：", flush=True)
            for command in commands:
                print(f"  {' '.join(command)}", flush=True)
        return 0
    if not args.check and generate:
        print("重新生成派生物：")
        # **顺序要紧**，按 regen.json 里写的来，不要并发也不要跳步——
        # 后一步吃前一步的产物，跳了会得到「看起来绿、其实是旧输入」的结果。
        producers: list[dict] = []
        if stages is None:
            ok = run_all("生成", plan.get("steps") or [], stop_on_failure=True, outputs=producers)
        else:
            chosen = stage_selection(stages, args)
            print(f"生成阶段（{len(chosen)}/{len(stages)}）：{', '.join(s['name'] for s in chosen) or '无'}", flush=True)
            previous = previous_catalog()

            # 每个阶段报告后即写回产物报告：后续阶段（如运行包清单）按本轮已重跑阶段的新声明与未重跑阶段的旧声明取精确产物，
            # 新增产物当轮即可收录，退役产物当轮即被拒收，不等全部阶段结束。
            def publish_partial(done: list[dict]) -> None:
                pending = {s['name'] for s in chosen} - {p['stage'] for p in done}
                (REPO / CATALOG).write_text(json.dumps(merge_catalog(previous, stages, done, pending=pending), ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8", newline="\n")
            ok = run_all("生成", [s["command"] for s in chosen], outputs=producers, on_output=publish_partial,
                         names=[s["name"] for s in chosen], after=[s.get("after", []) for s in chosen])
        if not ok:
            print("\n生成这一步就红了，闸不跑了——上面列出了全部失败阶段（✘）与因此跳过的下游（⤼），各自修。")
            return 1
        try:
            catalog = (catalog_document(producers) if stages is None
                       else merge_catalog(previous, stages, producers))
        except ValueError as exc:
            print(f"产物报告不成立：{exc}")
            return 1
        (REPO / CATALOG).write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        count = len({name for producer in producers for name in producer["files"]})
        print(f"产物报告：{count} 个生成器产物 + 1 份报告 = {count + 1} 个精确路径。", flush=True)
    if args.steps:
        print("\n只生成，没跑闸。接着跑 `--check`。")
        return 0
    # **生成 ＋ 跑闸串起来会很久**（本项目实测两段合计超过十分钟，撞过调用方的超时）。
    # 所以留了 `--steps` / `--check` 分两段跑；一次跑完只在时间够时用。
    print("跑闸（按层，层内按配置并行）：" if selected is not None else "跑闸（并行）：", flush=True)
    gate_started = time.monotonic()
    if selected is None:
        ok = run_all("闸", plan.get("gates") or [], parallel=True) and ok
    else:
        for position, name in enumerate(selected):
            layer = plan["gate_layers"][name]
            started = time.monotonic()
            commands = [plan["gates"][index] for index in layer["gates"]]
            passed = run_all(f"闸[{name}]", commands, parallel=layer.get("parallel", False))
            print(f"层 {name} 墙钟：{time.monotonic() - started:.3f}s", flush=True)
            ok = passed and ok
            if not passed:
                skipped = selected[position + 1:]
                print(f"层 {name} 红；后续层未跑：{', '.join(skipped) or '无后续层'}。", flush=True)
                break
    print(f"闸合计墙钟：{time.monotonic() - gate_started:.3f}s", flush=True)
    print("\n全绿。" if ok else "\n**有红的，上面写着是哪一条。**")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    raise SystemExit(main())
