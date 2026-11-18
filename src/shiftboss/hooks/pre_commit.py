"""提交守卫：防止提交未完成合并，检查暂存语法并运行任务快检。

提交的是整个索引，不是你 `git add` 的那几个路径，而 `MERGE_HEAD` 还在，
于是那次提交直接变成合并提交——闸一步没跑完，回显却一切正常。

这是唯一能拦住它的地方。装它的代码在 `shiftboss.bootstrap`（hook 不进 git），
装的时候配一个 sh 外壳，由它以绝对路径起当前解释器。

语法检查读取 Git 索引中的内容。任务快检按暂存路径选择。
"""

import json
import os
from pathlib import Path
import subprocess
import sys


def staged_checks() -> int:
    try:
        from shiftboss import config
        from shiftboss.merge import check_js_modules, run_fast_commands
        from shiftboss.typescript_modules import MODULE_SUFFIXES

        changed = os.fsdecode(subprocess.check_output([
            "git", "diff", "--cached", "--raw", "--no-renames", "-z",
        ])).split("\0")
        modules: dict[str, bytes] = {}
        filenames = changed[1::2]
        prefixes = ()
        if any(name.endswith(MODULE_SUFFIXES) for name in filenames):
            prefixes = tuple(config.js_module_prefixes())
        for header, name in zip(changed[::2], filenames):
            if header.endswith(" D"):
                continue
            suffix = Path(name).suffix
            is_module = suffix in MODULE_SUFFIXES and name.startswith(prefixes)
            if suffix not in (".py", ".json") and not is_module:
                continue
            if header.split()[1] not in ("100644", "100755"):
                raise ValueError(f"暂存源码不是普通文件：{name}")
            source = subprocess.check_output(["git", "show", f":0:{name}"])
            if is_module:
                modules[name] = source
                continue
            try:
                if suffix == ".py":
                    compile(source, name, "exec")
                else:
                    json.loads(source)
            except (SyntaxError, ValueError) as error:
                raise ValueError(f"{name}: {error}") from error
        check_js_modules(list(modules), staged_sources=modules)
        if filenames:
            run_fast_commands(filenames)
    except (Exception, KeyboardInterrupt) as error:
        print(f"[拒绝提交] 暂存快速检查未通过：{error}", file=sys.stderr)
        return 1
    return 0


def git_dir() -> str | None:
    """hook 的 cwd 是仓库顶层，但 `GIT_DIR` 不一定有；子模块与 worktree 下
    `.git` 是文件不是目录，所以问 git 而不是自己拼路径。"""
    env = os.environ.get("GIT_DIR")
    if env:
        return env
    try:
        done = subprocess.run(["git", "rev-parse", "--git-dir"],
                              capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def main() -> int:
    if os.environ.get("MM_WORKFLOW_MERGE"):
        return 0
    root = git_dir()
    if not root:
        return 0
    failed = os.path.join(root, "shiftboss-merge-failed")
    if os.path.isfile(failed) and os.path.isfile(os.path.join(root, "MERGE_HEAD")):
        print("[拒绝提交] 这里是 shiftboss merge 失败后留下的合并现场；普通提交会把整份合并交掉、绕过快速检查。",
              file=sys.stderr)
        print("修好后用 shiftboss merge --finish <合并前HEAD> 提交，或 git merge --abort 撤回。", file=sys.stderr)
        return 1
    lock = os.path.join(root, "shiftboss-merge-in-flight")
    if not os.path.isfile(lock):
        return staged_checks()
    with open(lock, encoding="utf-8", errors="replace") as handle:
        body = handle.read()
    print("[拒绝提交] 这个工作副本里有一次 shiftboss.merge 在飞：", file=sys.stderr)
    for line in body.splitlines():
        print(f"  {line}", file=sys.stderr)
    print("现在提交会把那次合并一起交掉，而闸还没跑完。", file=sys.stderr)
    print(f"等它结束；确认那个进程已经死了，删掉 {lock} 再提交。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as err:            # 守卫自己出意外时放行，不挡住所有提交
        print(f"[提交守卫异常，放行] {type(err).__name__}: {err}", file=sys.stderr)
        raise SystemExit(0)
