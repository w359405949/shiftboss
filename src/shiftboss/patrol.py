"""常驻巡检：常驻验证的两条浏览器支线（用户定 D53：验证与巡检是一个调度下并行的三条支线）。

- 工具闸支线（A）：`shiftboss.verify`，按提交生成、发布、跑测试与闸，不开浏览器；
- 页面支线（B，本模块 `watch`）：按项目登记的页面清单挨个核对最近一次发布的提交（页面读已发布的派生物），
  发布前进时先核本批改到的页面与红页，其余按最久未核排；逐页串行，一次只占一个浏览器；
- 定时支线（C，本模块 `periodic`）：定时重活（如构建与 ROM 冒烟）与自动合入，独立进程、独立副本。

三条各自推进、各自记红，互不让路。查到一页红就敲一次门铃。

项目在生成计划（`regen.json`）的 `verification.patrol` 登记两条命令：

    "patrol": {"list": [...], "check": [..., "{route}", ...]}

- `list` 在工作区运行，标准输出某一行是 JSON 对象，其 `pages` 为 `[{"route": ...}, ...]`；
- `check` 对一页运行，`{route}` 换成该页路由、`{index}` 换成序号；退出码非 0 即该页红，输出记进日志。
  输出里带 `route` 与 `seconds` 的 JSON 行是该页的耗时，可另带 `metrics` 对象（如首次可见、交互反应）；
  巡检把它们连同提交与负载记进性能记录，性能线据此挑对象，不另开测量（README 3.2 第 9 条）。

可选 `periodic` 登记定时检查（如构建）：

    "periodic": [{"name": "演示项目构建", "run": [...], "every_minutes": 10, "timeout_minutes": 30}]

    定时项可声明 skip_exit_code。该非零退出码表示本次未执行，简报保留上一次红，
    等真正通过后才消红。未声明的定时项仍以退出码 0 为通过。

- 不设总时长，连续 `IDLE_KILL` 秒没有输出才判卡死（用户定 D54：以输出是否持续区分慢与卡死）；
- 定时支线读取 main 的计划，到点就在独立副本里检出 main 最新提交运行；
- main 自上次运行未前进则跳过；失败转红时敲门铃。

用法：
    shiftboss patrol start      # 起页面与定时两条支线（`shiftboss verify start` 会一并拉起）
    shiftboss patrol status     # 当前进度与红页
    shiftboss patrol stop       # 当前页核完后停
    shiftboss patrol claim <路由> <任务书名>   # 红页关联负责修它的线（在办或已归档）
    shiftboss patrol claim --reason <原因> <任务书名>   # 失败原因只有一种种类且种类或原文含该词的红页都归该线，直到它归档
    shiftboss patrol perf       # 各页最近耗时与历次中位数，最慢的在前
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from threading import Event, Thread

from shiftboss import config, process_output
from shiftboss.doorbell import ring
from shiftboss.paths import project_root
from shiftboss.state import read_state, write_state
from shiftboss.verify import git, origin
from shiftboss import verify

NAME = "patrol"
IDLE_KILL = 10 * 60   # 单页或定时项连续无输出多久判卡死；不设总时长（D54）
AUTOMERGE_INTERVAL = 120   # 自动合入至多每两分钟查一次
YIELD_POLL = 30   # 发布落后时每隔多少秒再看一次；定时支线的轮询间隔
# 用户定 D68：页面核对优先级低于开发线；1 分钟负载达到此值时巡检逐页暂停、定时项本轮跳过。
HIGH_LOAD = 20
# 宿主机自动降频（纯 CPU 基准慢于常速基准此倍数）：巡检与定时项暂停，中途触发的样本丢弃不入报告。
CPU_THROTTLE_RATIO = 1.8
CPU_PROBE_ITERATIONS = 80_000
PUBLISH_LAG = 3600   # main 上未发布的产品改动最早一条超过此秒数即算发布落后，巡检暂停
MIN_FREE_BYTES = 5 * 2**30   # 磁盘剩余低于此值即停：逐页证据会累积，写满会拖垮全部执行方与常驻验证


def cpu_probe_ms() -> float:
    """双样本取最小值的纯 CPU 基准计时（毫秒），在无 cpufreq 的 WSL2 下识别宿主机降频。"""
    samples = []
    for _ in range(2):
        started = time.perf_counter()
        hashlib.pbkdf2_hmac("sha256", b"shiftboss", b"probe", CPU_PROBE_ITERATIONS)
        samples.append((time.perf_counter() - started) * 1000)
    return min(samples)


def cpu_throttle_ratio(directory: Path) -> float | None:
    """返回当前相对常速基准的降频倍数；未降频返回 None。"""
    probe = cpu_probe_ms()
    if probe <= 0:
        return None
    path = directory / "cpu-baseline.json"
    data = read_state(path) or {}
    baseline = data.get("baseline_ms")
    if not isinstance(baseline, (int, float)) or baseline <= 0 or probe < baseline:
        write_state(path, {"baseline_ms": round(probe, 3), "updated": now()})
        return None
    ratio = probe / baseline
    return ratio if ratio >= CPU_THROTTLE_RATIO else None


def discard_log(log: Path) -> None:
    """降频期间产出的无效日志直接清理，不写入状态、性能记录或报告。"""
    log.unlink(missing_ok=True)
    log.with_name(log.name + ".progress").unlink(missing_ok=True)
    parts = log.with_name(log.name + ".parts")
    if parts.is_dir():
        shutil.rmtree(parts, ignore_errors=True)


def interpreter(command: list[str]) -> list[str]:
    """项目命令开头的 `python` 换成本进程的解释器（项目虚拟环境），与常驻验证、生成一致；系统 python 缺项目依赖。"""
    return [sys.executable, *command[1:]] if command and command[0] == "python" else list(command)


def route_order(routes: list[str], affected: list[str], reds: list[str],
                checked: dict[str, str]) -> list[str]:
    """各优先组内先核最久未核的页，发布前进后仍能继续覆盖同组尾部。"""
    registered = set(routes)
    def oldest(group):
        return sorted((route for route in group if route in registered),
                      key=lambda route: checked.get(route, ""))
    return list(dict.fromkeys([*oldest(affected), *oldest(reds), *oldest(routes)]))


def state_dir(remote: Path) -> Path:
    return config.control_dir(remote) / NAME


def now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def run_until_idle(argv: list[str], cwd: Path, handle, env: dict) -> int:
    """跑到结束，输出写进 `handle`；连续 IDLE_KILL 秒没有新输出才结束整个进程组并返回 124。"""
    return process_output.run(argv, cwd, handle, env, idle_limit=IDLE_KILL, poll_interval=15,
                              idle_message=f"\n连续 {IDLE_KILL // 60} 分钟没有新输出，判为卡死\n")


class Patrol:
    def __init__(self, repo: Path, workspace: Path, state_file: str = "state.json"):
        self.repo = repo.resolve()
        self.remote = origin(self.repo)
        self.workspace = workspace.resolve()
        self.pass_release = None
        if self.workspace in (self.repo, self.remote):
            raise ValueError("巡检副本必须独立")
        self.directory = state_dir(self.remote)
        self.logs = config.artifact_dir(self.remote, self.repo) / NAME / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        # 页面支线与定时支线是两个进程，各写各的状态文件，免得整份覆盖吃掉对方的字段。
        self.state_file = self.directory / state_file
        self.state = read_state(self.state_file) or {"pass": 0, "red": {}}

    def save(self) -> None:
        write_state(self.state_file, self.state)

    def prepare(self) -> None:
        marker = self.workspace / ".git/shiftboss-patrol-owned"
        if self.workspace.exists():
            if not marker.is_file() or marker.read_text(encoding="utf-8") != str(self.remote):
                raise ValueError("拒绝接管不是巡检创建的工作副本")
        else:
            git(self.repo, "clone", "--no-checkout", str(self.remote), str(self.workspace))
            marker.write_text(str(self.remote), encoding="utf-8")

    def policy(self, workspace: Path | None = None) -> dict:
        plan = json.loads(((workspace or self.workspace) / config.plan_file(self.repo)).read_text(encoding="utf-8"))
        patrol = (plan.get("verification") or {}).get("patrol")
        if not patrol or not patrol.get("list") or not patrol.get("check"):
            raise ValueError(f"{config.plan_file(self.repo)} 的 verification.patrol 缺 list 或 check")
        return patrol

    def checkout_tip(self, workspace: Path | None = None, published: bool = False) -> str:
        """检出 main 最新提交；`published` 时检出最近一次发布：页面读已发布的派生物，
        代码比发布新时新代码要的发布文件不存在，整批页面假红。"""
        workspace = workspace or self.workspace
        git(workspace, "fetch", "--quiet", "origin", "main")
        sha = git(workspace, "rev-parse", "FETCH_HEAD").stdout.strip()
        release = (verify.index_of(self.remote) or {}).get("last_consistent") if published else None
        if release and git(workspace, "merge-base", "--is-ancestor", release, sha, check=False).returncode == 0:
            sha = release
        if published:
            self.pass_release = sha if sha == release else None
        git(workspace, "checkout", "--quiet", "--force", "--detach", sha)
        git(workspace, "clean", "-fdq", "-e", "out/")
        # 本机路径配置不进 git，clean 会删掉它；每遍检出后从项目根重拷。
        name = config.local_config_file(self.repo)
        local = self.repo / name if name else None
        if local and local.is_file():
            shutil.copyfile(local, workspace / local.name)
        return sha

    @property
    def periodic_workspace(self) -> Path:
        return self.workspace.with_name(self.workspace.name + "-periodic")

    def run_automerge(self) -> None:
        """满足条件的交回自动合入（`shiftboss.automerge`），在独立副本里做，每两分钟至多一次。"""
        from shiftboss import automerge
        if time.time() - self.state.get("automerge_tried", 0) < AUTOMERGE_INTERVAL:
            return
        self.state["automerge_tried"] = time.time(); self.save()
        workspace = self.workspace.with_name(self.workspace.name + "-automerge")
        marker = workspace / ".git/shiftboss-patrol-owned"
        if not workspace.exists():
            git(self.repo, "clone", "--quiet", str(self.remote), str(workspace))
            marker.write_text(str(self.remote), encoding="utf-8")
        elif not marker.is_file() or marker.read_text(encoding="utf-8") != str(self.remote):
            raise ValueError("拒绝接管不是巡检创建的自动合入副本")
        name = config.local_config_file(self.repo)
        if name and (self.repo / name).is_file():
            shutil.copyfile(self.repo / name, workspace / name)
        automerge.run(self.remote, workspace, ring)

    def run_periodic(self) -> None:
        """到点的定时检查在独立副本里跑 main 最新提交：巡检一遍要几小时，构建错误不能等到下一遍才发现。"""
        # 页面工作区跟着发布走；定时项的登记与撤销跟着 main 走。
        plan_file = config.plan_file(self.repo)
        plan = git(self.remote, "show", f"main:{plan_file}", check=False)
        if plan.returncode:
            return
        try:
            checks = ((json.loads(plan.stdout).get("verification") or {}).get("patrol") or {}).get("periodic") or []
        except ValueError:
            return
        results = self.state.setdefault("periodic", {})

        def due(item):
            tried = (results.get(item["name"]) or {}).get("tried", 0)
            return time.time() - tried >= int(item.get("every_minutes", 10)) * 60

        if not any(due(item) for item in checks):
            return
        if (load := os.getloadavg()[0]) >= HIGH_LOAD:
            self.state["periodic_yield"] = f"{now()} 负载 {load:.0f} ≥ {HIGH_LOAD}，本轮跳过"; self.save()
            return
        if (ratio := self.cpu_throttle_ratio()) is not None:
            self.state["periodic_yield"] = f"{now()} CPU 降频（{ratio:.1f}× 基准），本轮跳过"; self.save()
            return
        self.state.pop("periodic_yield", None)
        workspace = self.periodic_workspace
        marker = workspace / ".git/shiftboss-patrol-owned"
        if not workspace.exists():
            git(self.repo, "clone", "--no-checkout", str(self.remote), str(workspace))
            marker.write_text(str(self.remote), encoding="utf-8")
        elif not marker.is_file() or marker.read_text(encoding="utf-8") != str(self.remote):
            raise ValueError("拒绝接管不是巡检创建的定时检查副本")
        sha = self.checkout_tip(workspace)
        # main 可能在检出前前进；以实际检出的任务登记和间隔为准。
        current = self.policy(workspace).get("periodic") or []
        for item in filter(due, current):
            name, previous = item["name"], results.get(item["name"]) or {}
            if previous.get("commit") == sha and previous.get("log") and Path(previous["log"]).is_file():
                results[name] = {**previous, "tried": time.time()}; self.save()
                continue
            log = self.logs / f"periodic-{re.sub(r'[\s/\\:]+', '_', name)}.log"
            env = os.environ.copy(); env["PYTHONIOENCODING"] = "utf-8"
            started = time.time()
            with process_output.writer(log, self.repo) as handle:
                handle.write(f"{now()} {name} @ {sha}\n$ {subprocess.list2cmdline(item['run'])}\n")
                handle.flush()
                code = run_until_idle(interpreter(item["run"]), workspace, handle, env)
            if (ratio := self.cpu_throttle_ratio()) is not None:
                discard_log(log)
                self.state["periodic_yield"] = f"{now()} CPU 降频（{ratio:.1f}× 基准），丢弃本轮样本"; self.save()
                return
            skipped = code != 0 and code == item.get("skip_exit_code")
            red = code != 0 and not skipped
            previous_first = previous.get("first")
            first = (previous_first or now()) if red else previous_first if skipped else None
            results[name] = {"commit": sha, "at": now(), "tried": time.time(), "code": code,
                             "seconds": round(time.time() - started), "log": str(log), "first": first,
                             "skipped": skipped}
            self.save()
            if red and not previous_first:
                ring(self.remote, f"patrol periodic red {name} @ {sha[:12]}")

    def routes(self, command: list[str], base: str | None = None, head: str | None = None) -> list[str]:
        """全部页面；给出 `base`／`head` 时去掉 `--all`，按本批范围只列改到的页面（项目的清单命令据环境变量选页）。"""
        env = os.environ.copy()
        if base:
            command = [part for part in command if part != "--all"]
            env.update(SHIFTBOSS_VERIFY_BASE=base, SHIFTBOSS_VERIFY_HEAD=head or "HEAD")
        p = subprocess.run(interpreter(command), cwd=self.workspace, capture_output=True, text=True, encoding="utf-8",
                           env=env)
        for line in process_output.expand(p.stdout, self.repo).splitlines():
            line = line.strip()
            if line.startswith("{"):
                data = json.loads(line)
                if isinstance(data.get("pages"), list):
                    return [page["route"] for page in data["pages"]]
        raise ValueError(f"巡检清单命令没有输出 pages：{p.stderr.strip()[-500:]}")

    def check(self, command: list[str], route: str, index: int) -> tuple[int, Path]:
        log = self.logs / f"{self.state['pass']:04d}-{index:03d}.log"
        argv = interpreter([part.replace("{route}", route).replace("{index}", str(index)) for part in command])
        env = os.environ.copy(); env["PYTHONIOENCODING"] = "utf-8"
        # 工具日志由派活仓库统一定义存储协议，跨历史检出保持可读。
        with process_output.writer(log, self.repo) as handle:
            handle.write(f"{now()} {route}\n$ {subprocess.list2cmdline(argv)}\n")
            handle.flush()
            code = run_until_idle(argv, self.workspace, handle, env)
        return code, log

    def record_perf(self, route: str, log: Path, sha: str, *, path_map: dict | None = None) -> None:
        """从该页日志取耗时与指标，追加进性能记录；页面没给出耗时就不记。"""
        result = None
        for line in process_output.read_log(log, self.repo, path_map=path_map).splitlines():
            line = line.strip()
            if line.startswith("{") and '"route"' in line and '"seconds"' in line:
                result = json.loads(line)
        if not result:
            return
        entry = {"at": now(), "pass": self.state["pass"], "route": route, "commit": sha,
                 "load": round(os.getloadavg()[0], 1), "seconds": result.get("seconds"),
                 "ok": not result.get("returncode")}
        if isinstance(result.get("metrics"), dict):
            entry["metrics"] = result["metrics"]
        with perf_path(self.remote).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def last_checked(self) -> dict[str, str]:
        """每页最近一次核对的时间；状态里没有时从性能记录补齐。"""
        checked = self.state.get("checked")
        if checked is None:
            checked = {}
            path = perf_path(self.remote)
            if path.exists():
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    checked[entry["route"]] = max(checked.get(entry["route"], ""), entry["at"])
            self.state["checked"] = checked
        return checked

    def record(self, route: str, code: int, log: Path, sha: str) -> None:
        self.record_perf(route, log, sha)
        self.last_checked()[route] = now()
        red = self.state["red"]
        if code == 0:
            red.pop(route, None)
            self.save()
            return
        known = red.get(route)
        reasons = reason_lines(log, self.repo)
        red[route] = {"first": known["first"] if known else now(), "last": now(), "commit": sha,
                      "log": str(log), "code": code, "reasons": reasons}
        self.save()
        # 按原因认领规则命中的新红已有负责线，不敲门铃。
        if not known and not rule_taskbook(self.remote, reasons):
            ring(self.remote, f"patrol red {route}")

    def publication_lag(self) -> bool:
        """发布落后：已合入 main 的产品改动迟迟未发布。页面读已发布的派生物，此时整遍只会重报已修的红，
        巡检暂停到发布追上；合入照常（用户裁定 D28）。"""
        published = (verify.index_of(self.remote) or {}).get("last_consistent")
        if not published:
            return False
        times = git(self.remote, "log", "--first-parent", "--format=%ct", f"{published}..main", "--", "engine/",
                    check=False).stdout.split()
        return bool(times) and time.time() - int(times[-1]) > PUBLISH_LAG

    def cpu_throttle_ratio(self) -> float | None:
        return cpu_throttle_ratio(self.directory)

    def wait_reason(self) -> str | None:
        if self.publication_lag():
            return "发布落后"
        load = os.getloadavg()[0]
        if load >= HIGH_LOAD:
            return f"负载 {load:.0f} ≥ {HIGH_LOAD}，让开发线"
        if (ratio := self.cpu_throttle_ratio()) is not None:
            return f"CPU 降频（{ratio:.1f}× 基准），暂停巡检"
        return None

    def yield_to_verify(self, stop: Path) -> None:
        if not self.wait_reason():
            return
        self.state["yielding"] = now(); self.save()
        while (reason := self.wait_reason()) and not stop.exists():
            self.state["yield_reason"] = reason; self.save()
            time.sleep(YIELD_POLL)
        self.state.pop("yielding", None); self.state.pop("yield_reason", None); self.save()

    def watch(self) -> None:
        lock = self.directory / "worker.lock"
        try:
            handle = lock.open("x", encoding="utf-8")
        except FileExistsError:
            raise ValueError(f"已有巡检进程锁 {lock}；确认其 PID 已结束后才能删除")
        with handle:
            handle.write(str(os.getpid()))
        stop = self.directory / "stop"
        stop.unlink(missing_ok=True)
        try:
            self.prepare()
            while not stop.exists():
                previous = self.state.get("swept_release")
                sha = self.checkout_tip(published=True)
                policy = self.policy()
                routes = self.routes(policy["list"])
                # 发布前进：本批改到的页面排在最前，改动的牵连最先报出。
                affected = []
                if previous and self.pass_release and previous != self.pass_release:
                    affected = self.routes(policy["list"], previous, self.pass_release)
                # 红页紧随其后：修复合入或偶发故障后尽早复扫消红。
                reds = [r for r in self.state.get("red", {}) if r in routes]
                # 发布前进会打断整遍，各优先组都须按最久未核排。
                checked = self.last_checked()
                routes = route_order(routes, affected, reds, checked)
                if self.pass_release:
                    self.state["swept_release"] = self.pass_release
                self.state["pass"] += 1
                self.state.update(commit=sha, total=len(routes), position=0, started=now(), error=None)
                self.save()
                for index, route in enumerate(routes):
                    if stop.exists():
                        break
                    free = shutil.disk_usage(self.workspace).free
                    if free < MIN_FREE_BYTES:
                        raise RuntimeError(f"磁盘剩余 {free / 2**30:.1f} GiB，低于 {MIN_FREE_BYTES / 2**30:.0f} GiB，巡检停下")
                    release_changed = False
                    while True:
                        self.yield_to_verify(stop)
                        if stop.exists():
                            break
                        if self.pass_release and (verify.index_of(self.remote) or {}).get("last_consistent") != self.pass_release:
                            release_changed = True
                            break   # 发布已前进：换新发布另排一遍，未核的页仍按最久未核排在前面
                        self.state.update(position=index + 1, route=route); self.save()
                        code, log = self.check(policy["check"], route, index)
                        # 运行中途宿主机降频：样本无效，丢弃日志且不写入红单/性能记录，恢复常速后重核本页。
                        if self.cpu_throttle_ratio() is not None:
                            discard_log(log)
                            continue
                        # 读不出任何页面失败原因的失败（浏览器连接断开等）按偶发故障当场重试一次。
                        if code and not reason_kinds(log):
                            code, log = self.check(policy["check"], route, index)
                            if self.cpu_throttle_ratio() is not None:
                                discard_log(log)
                                continue
                        self.record(route, code, log, sha)
                        break
                    if stop.exists() or release_changed:
                        break
                else:
                    self.state["finished"] = now(); self.save()
        except Exception as exc:
            self.state["error"] = str(exc); self.save()
            ring(self.remote, "patrol failed")
            raise
        finally:
            lock.unlink(missing_ok=True)


def automerge_loop(patrol: Patrol, stop: Path, stopped: Event) -> None:
    """在定时检查执行期间继续处理自动合入。"""
    while not stopped.is_set() and not stop.exists():
        try:
            if config.automation("automerge", patrol.repo):
                patrol.run_automerge()
        except Exception as exc:
            patrol.state["automerge_error"] = str(exc)[:300]
            patrol.save()
            ring(patrol.remote, f"automerge failed: {str(exc)[:120]}")
        stopped.wait(YIELD_POLL)


def periodic_loop(patrol: Patrol) -> None:
    """定时重检查与自动合入各自轮询和写状态，共用定时支线的进程锁与停止信号。"""
    lock = patrol.directory / "periodic.lock"
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError:
        raise ValueError(f"已有定时支线进程锁 {lock}；确认其 PID 已结束后才能删除")
    with handle:
        handle.write(str(os.getpid()))
    stop = patrol.directory / "periodic-stop"
    stop.unlink(missing_ok=True)
    try:
        merge_worker = Patrol(patrol.repo, patrol.workspace, "automerge-schedule.json")
        stopped = Event()
        merge_thread = Thread(target=automerge_loop, args=(merge_worker, stop, stopped), name="automerge")
        merge_thread.start()
        try:
            while not stop.exists():
                patrol.run_periodic()
                if not stop.exists():
                    time.sleep(YIELD_POLL)
        finally:
            stopped.set()
            merge_thread.join()
    finally:
        lock.unlink(missing_ok=True)


def perf_path(remote: Path) -> Path:
    return state_dir(remote) / "perf.jsonl"


PERF_HISTORY = 5   # 每页取最近几次通过的耗时算中位数


def perf_rows(remote: Path) -> list[dict]:
    """每页最近一次耗时、最近 PERF_HISTORY 次通过的中位数与当时负载，按中位数从慢到快。"""
    import statistics
    path = perf_path(remote)
    if not path.exists():
        return []
    history: dict[str, list[dict]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entry = json.loads(line)
            history.setdefault(entry["route"], []).append(entry)
    rows = []
    for route, entries in history.items():
        passed = [e for e in entries if e.get("ok") and isinstance(e.get("seconds"), (int, float))][-PERF_HISTORY:]
        if not passed:
            continue
        last = entries[-1]
        rows.append({"route": route, "median": statistics.median(e["seconds"] for e in passed), "samples": len(passed),
                     "last": last.get("seconds"), "load": last.get("load"), "commit": last.get("commit", "")[:12],
                     "metrics": last.get("metrics") or {}})
    return sorted(rows, key=lambda row: -row["median"])


def perf_lines(remote: Path, limit: int | None = None) -> list[str]:
    rows = perf_rows(remote)[:limit]
    return [f"- {row['route'].removeprefix('/?view=')}｜中位 {row['median']:.1f} 秒（{row['samples']} 次）｜最近 {row['last']} 秒"
            f"｜负载 {row['load'] if row['load'] is not None else '—'}" + "".join(f"｜{key} {round(value) if isinstance(value, float) else value}" for key, value in row["metrics"].items())
            for row in rows]


def owner(remote: Path, taskbook: str) -> dict | None:
    """main 上该任务书的归属状态：在办，或已归档及其合并提交；main 上没有返回 None。"""
    from shiftboss.taskbook import META, PLANS_DIR, from_ref
    path = ""

    def _read(rel):
        nonlocal path
        out = git(remote, "show", f"refs/heads/main:{rel}", check=False)
        if out.returncode == 0 and rel in (f"{PLANS_DIR}/archive/{taskbook}/{META}",
                                          f"{PLANS_DIR}/archive/{taskbook}.md"):
            path = rel
        return "" if out.returncode else out.stdout

    meta, _body = from_ref(_read, taskbook)
    if meta is None:
        return None
    status = str(meta.get("调度状态") or "")
    merged = re.search(r"合并 ([0-9a-f]{7,40})", status) if status.startswith("已归档") else None
    scopes = meta.get("写入范围") or []
    readonly_sweep = (meta.get("子类型") == "sweep" and meta.get("类别") == "核对"
                      and isinstance(scopes, list) and bool(scopes)
                      and all(isinstance(scope, str) and ".." not in scope.split("/")
                              and scope.startswith(f"{PLANS_DIR}/{taskbook}/") for scope in scopes))
    return {"archived": status.startswith("已归档"), "merge": merged.group(1) if merged else None,
            "archive_path": path, "branch": meta.get("分支"),
            "diagnostic": meta.get("子类型") == "triage" or readonly_sweep}


def claim(remote: Path, route: str, taskbook: str) -> None:
    if Path(taskbook).name != taskbook:
        raise ValueError("任务书给文件名，不带目录或扩展名")
    red = (read_state(state_dir(remote) / "state.json") or {}).get("red", {})
    if route not in red:
        raise ValueError("这一页当前不红；认领 `patrol status` 列出的红页")
    if owner(remote, taskbook) is None:
        raise ValueError("认领拒绝：main 上没有这份任务书")
    # 认领绑定这一段红（首见时刻）：消红后再红是新的一段，旧认领不再显示；巡检进程因此不必写认领文件。
    path = state_dir(remote) / "claims.json"
    claims = {key: item for key, item in (read_state(path) or {}).items()
              if key in red and item.get("first") == red[key]["first"]}
    claims[route] = {"taskbook": taskbook, "first": red[route]["first"], "claimed": now()}
    write_state(path, claims)
    print(f"已认领 {route} → {taskbook}")


def reason_lines(log: Path, root: Path | None = None, *, path_map: dict | None = None) -> list[str]:
    """本页原始原因；无日志返回空表，显式存储/引用损坏必须报错。"""
    if not Path(log).exists():
        return []
    lines = process_output.read_log(Path(log), root, path_map=path_map).splitlines()
    found: list[str] = []
    for line in lines:
        if '"reasons"' not in line:
            continue
        try:
            result = json.loads(line)
        except json.JSONDecodeError:
            continue
        # 带 attempts 的是逐次尝试的详细记录，其 reasons 混入启动日志；只认页面结论行。
        if not isinstance(result, dict) or "attempts" in result:
            continue
        found.extend(str(reason) for reason in result.get("reasons") or [])
    return found


def reason_kinds(log: Path) -> list[str]:
    """页面闸日志里本页失败原因的种类（「模板几何」「布局指纹」等冒号前的名字）；读不出返回空表。"""
    return sorted({reason.split(":", 1)[0].strip() for reason in reason_lines(log)})


def claim_rules(remote: Path) -> dict[str, dict]:
    return read_state(state_dir(remote) / "claim-rules.json") or {}


def rule_taskbook(remote: Path, reasons: list[str], first: str | None = None, *, _reads=None) -> str:
    """失败原因只有一种种类、且规则键等于该种类或出现在某条原因原文里时返回负责线。
    优先取在办线。没有在办线时，归档线在首见之后合并的仍用于识别旧红；同类内按键长从长到短。
    不给 `first` 即只问规则是否仍在生效。"""
    kinds = {reason.split(":", 1)[0].strip() for reason in reasons}
    if len(kinds) != 1:
        return ""
    read = _reads or (lambda _key, load: load())
    rules = read('rules', lambda: claim_rules(remote))
    keys = sorted((key for key in rules if key in kinds or any(key in reason for reason in reasons)), key=len, reverse=True)
    candidates = [rule["taskbook"] for key in keys for rule in [rules[key], *rules[key].get("previous", [])]]
    infos = {taskbook: read(('owner', taskbook), lambda name=taskbook: owner(remote, name))
             for taskbook in candidates}
    active = next((taskbook for taskbook in candidates
                   if infos[taskbook] and not infos[taskbook]["archived"]), "")
    if active:
        return active
    if first is not None:
        for taskbook in candidates:
            info = infos[taskbook]
            if not info or not info["archived"] or not info["merge"]:
                continue
            merged_at = read(('merge-date', info['merge']),
                             lambda: git(remote, "show", "-s", "--format=%cI", info["merge"], check=False).stdout.strip())
            if merged_at and first < merged_at[:19]:
                return taskbook
    return ""


def claim_reason(remote: Path, reason: str, taskbook: str) -> None:
    """按原因认领：此后失败原因只有一种种类、且该种类或某条原因原文含 `reason` 的红页都归 `taskbook`，直到它归档。"""
    if Path(taskbook).name != taskbook:
        raise ValueError("任务书给文件名，不带目录或扩展名")
    info = owner(remote, taskbook)
    if info is None or info["archived"]:
        raise ValueError("认领拒绝：main 上没有这份在办任务书")
    # 已归档线的规则保留：它仍管归档前认领的红，直到这些红消掉或换线认领。
    rules = claim_rules(remote)
    previous = rules.get(reason)
    kept = []
    if previous:
        kept = [rule for rule in [{"taskbook": previous["taskbook"], "claimed": previous["claimed"]}, *previous.get("previous", [])]
                if (owner(remote, rule["taskbook"]) or {}).get("archived")]
    rules[reason] = {"taskbook": taskbook, "claimed": now(), **({"previous": kept} if kept else {})}
    write_state(state_dir(remote) / "claim-rules.json", rules)
    print(f"已按原因认领「{reason}」→ {taskbook}（该线归档后失效）")


def red_state(remote: Path, item: dict, claimed: dict | None, *, route: str | None = None, _reads=None) -> tuple[str, str]:
    """→ (状态词, 负责线)。修复归档后只在原始记录保留旧红。"""
    read = _reads or (lambda _key, load: load())
    if not claimed or claimed.get("first") != item["first"]:
        taskbook = rule_taskbook(remote, item.get("reasons") or reason_lines(item["log"]), item["first"], _reads=read)
        if not taskbook:
            return "无人负责", ""
        claimed = {"taskbook": taskbook, "first": item["first"]}
    taskbook = claimed["taskbook"]
    info = read(('owner', taskbook), lambda: owner(remote, taskbook))
    archived_repair = (info and info["archived"] and info["merge"]
                       and info.get("archive_path") and not info.get("diagnostic"))
    if archived_repair:
        from shiftboss.failure_queue import reported_after_repair
        stamp = item.get("last")
        observed = datetime.fromisoformat(stamp).timestamp() if stamp else 0
        if not reported_after_repair(remote, info, item["commit"], observed, read):
            return "修复已归档", taskbook
    from shiftboss import page_followups
    reviewed = read('reviewed', lambda: read_state(page_followups.store(remote)) or {})
    if route is not None and page_followups.matches(reviewed.get(route), item):
        return "已审，待新证据", taskbook
    if archived_repair:
        next_owner = rule_taskbook(remote, item.get("reasons") or reason_lines(item["log"]), _reads=read)
        return ("已认领", next_owner) if next_owner else ("无人负责", "")
    if info is None:
        return "任务书缺失", taskbook
    if not info["archived"]:
        return "已认领", taskbook
    return ("已分诊，未修复", taskbook) if info.get("diagnostic") else ("无人负责", "")


def page_lines(remote: Path, detail: bool = False) -> list[str]:
    """页面支线：进度一行；红页按（状态，负责线）合并成行。`detail` 再逐页列首见与日志（`status` 用）。"""
    directory = state_dir(remote)
    state = read_state(directory / "state.json")
    alive = lane_pid(remote, "worker.lock")
    if not state:
        return [f"- 页面｜{'在跑' if alive else '没在跑'}｜尚无记录"]
    running = (f"暂停（{state.get('yield_reason') or '发布落后'}）" if state.get("yielding") else "在跑") if alive else "没在跑"
    lines = [f"- 页面｜{running}｜第 {state.get('pass', 0)} 遍 "
             f"{state.get('position', 0)}/{state.get('total', '?')}｜main@{(state.get('commit') or '')[:12]}"]
    if state.get("error"):
        lines.append(f"- 页面出错｜{state['error']}")
    claims = read_state(directory / "claims.json") or {}
    groups: dict[tuple[str, str], list[str]] = {}
    reds = sorted(state.get("red", {}).items(), key=lambda pair: pair[1]["first"])
    # Cache only within this render. Detail still includes original results.
    reads = {}
    def read(key, load):
        if key not in reads:
            reads[key] = load()
        return reads[key]
    verdicts = {}
    for route, item in reds:
        word, taskbook = red_state(remote, item, claims.get(route), route=route, _reads=read)
        verdicts[route] = word
        if word != "修复已归档":
            groups.setdefault((word, taskbook), []).append(route)
    for (word, taskbook), routes in groups.items():
        names = [route.removeprefix("/?view=") for route in routes]
        lines.append(f"- 页面红 {len(routes)}｜{word}" + (f"｜{taskbook}" if taskbook else "") + "｜" + "、".join(names))
    if detail:
        for route, item in reds:
            lines.append(f"  {route}｜{verdicts[route]}｜首见 {item['first'][5:16].replace('T', ' ')}｜{item['log']}")
    return lines


def periodic_lines(remote: Path) -> list[str]:
    """定时支线：进程是否在跑，各定时项最近一次的结果。"""
    periodic = read_state(state_dir(remote) / "periodic.json") or {}
    running = lane_pid(remote, 'periodic.lock')
    lines = [f"- 定时｜{('暂停（' + periodic['periodic_yield'] + '）') if running and periodic.get('periodic_yield') else '在跑' if running else '没在跑'}"]
    for name, item in (periodic.get("periodic") or {}).items():
        if "code" not in item:
            continue
        if item.get("skipped"):
            word = "未执行（前次红）" if item.get("first") else "未执行"
        else:
            word = f"红（首见 {item['first'][5:16].replace('T', ' ')}）" if item["code"] else "绿"
        lines.append(f"- {name}｜{word}｜main@{item['commit'][:12]}｜{item['at'][11:16]}｜{item.get('seconds', '?')} 秒"
                     + (f"｜{item['log']}" if item["code"] else ""))
    return lines


def slowest_lines(remote: Path) -> list[str]:
    slowest = perf_lines(remote, 3)
    return [f"- 最慢 {len(slowest)} 页（按中位耗时降序）", *("  " + line.removeprefix("- ") for line in slowest)] if slowest else []


def status_lines(remote: Path, detail: bool = False) -> list[str]:
    return [*page_lines(remote, detail), *periodic_lines(remote), *slowest_lines(remote)]


LANES = (("worker.lock", "页面支线", "watch"), ("periodic.lock", "定时支线", "periodic"))


def lane_pid(remote: Path, lock_name: str) -> int | None:
    import psutil
    lock = state_dir(remote) / lock_name
    pid = lock.read_text(encoding="utf-8").strip() if lock.exists() else ""
    return int(pid) if pid.isdigit() and psutil.pid_exists(int(pid)) else None


def stop_now(remote: Path, workspace: Path) -> int:
    import psutil
    for lock_name, label, _ in LANES:
        if pid := lane_pid(remote, lock_name):
            root = psutil.Process(pid)
            tree = root.children(recursive=True) + [root]
            for proc in tree:
                try:
                    proc.kill()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(tree, timeout=10)
            print(f"已结束{label} PID {pid} 及其 {len(tree) - 1} 个子进程")
        else:
            print(f"{label}没在跑")
        (state_dir(remote) / lock_name).unlink(missing_ok=True)
    # 进程树已杀尽，副本里残留的 git 锁必是被打断的检出留下的；不清掉下次拉起即报错退出。
    for copy in (workspace, *(workspace.with_name(workspace.name + suffix) for suffix in ("-periodic", "-automerge"))):
        (copy / ".git" / "index.lock").unlink(missing_ok=True)
    return 0


def start(repo: Path, workspace: Path) -> int:
    """拉起页面与定时两条支线；已在跑的照旧，只起没在跑的。"""
    from shiftboss import native
    remote = origin(repo)
    for lock_name, label, command in LANES:
        if pid := lane_pid(remote, lock_name):
            print(f"{label}已在跑：PID {pid}")
            continue
        key = "patrol" if command == "watch" else "periodic"
        if not config.automation(key, repo):
            print(f"自动任务「{label}」已关（shiftboss.toml [automation] {key}），不起")
            continue
        (state_dir(remote) / lock_name).unlink(missing_ok=True)
        argv = [sys.executable, "-B", "-m", "shiftboss.patrol", command, "--repo", str(repo),
                "--workspace", str(workspace.resolve())]
        print(f"{label}已起：PID {native.spawn(argv, str(repo))}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["watch", "periodic", "start", "status", "stop", "claim", "perf"])
    parser.add_argument("route", nargs="?", help="claim：红页路由，照 `status` 所列")
    parser.add_argument("taskbook", nargs="?", help="claim：负责修它的任务书名")
    parser.add_argument("--repo", type=Path, default=None)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--now", action="store_true", help="stop：不等当前页核完，立即结束整棵进程树")
    parser.add_argument("--reason", help="claim：按失败原因认领（种类如「模板几何」，或原因原文里的词如选择器），此时只给任务书名")
    args = parser.parse_args(argv)
    repo = (args.repo or project_root()).resolve()
    remote = origin(repo)
    workspace = args.workspace or config.copies_dir(remote) / NAME
    if args.command == "perf":
        print("\n".join(perf_lines(remote)) or "尚无性能记录"); return 0
    if args.command == "status":
        print("\n".join(status_lines(remote, detail=True))); return 0
    if args.command == "claim" and args.reason:
        if not args.route or args.taskbook:
            parser.error("claim --reason 原因 只需要 任务书名")
        claim_reason(remote, args.reason, args.route); return 0
    if args.command == "claim":
        if not args.route or not args.taskbook:
            parser.error("claim 需要 路由 任务书名")
        claim(remote, args.route, args.taskbook); return 0
    if args.command == "stop":
        if args.now:
            return stop_now(remote, workspace)
        state_dir(remote).mkdir(parents=True, exist_ok=True)
        (state_dir(remote) / "stop").touch(); (state_dir(remote) / "periodic-stop").touch()
        print("已请求页面支线在当前页核完后停、定时支线在当前项跑完后停"); return 0
    if args.command == "start":
        return start(repo, workspace)
    if args.command == "periodic":
        periodic_loop(Patrol(repo, workspace, "periodic.json"))
        return 0
    Patrol(repo, workspace).watch()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
