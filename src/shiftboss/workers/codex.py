"""Codex 执行方插件：定位 CLI、起 TUI、读 rollout、往活会话投消息。**Codex 的会话细节只有这一份。**

非 Windows（含 WSL）下 `codex` 在 `PATH` 上，直接用。Windows 下 `codex.exe` 不在 `PATH` 上，安装路径里夹着一段随版本变的哈希：

    %LOCALAPPDATA%\\OpenAI\\Codex\\bin\\<hash>\\codex.exe

前缀是稳定的，所以只解析最后那一段——在那一个目录里列一层，按修改时间取最新的。
不扫全盘：全盘搜索要几秒，这里是一次目录列举。找不到再依次退回 VS Code 扩展
自带的那份和 `PATH`。三处都没有就报错退 127，不猜。

用法：

    python -B -m shiftboss.workers.codex --resolve-only
    python -B -m shiftboss.workers.codex exec -C <副本> "提示词"

其余参数原样透传，退出码一并传回。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from pathlib import Path

from shiftboss.paths import same_dir

MISSING = """找不到 codex.exe。依次查过：
  %LOCALAPPDATA%/OpenAI/Codex/bin/<hash>/codex.exe
  %USERPROFILE%/.vscode/extensions/openai.chatgpt-*/bin/windows-x86_64/codex.exe
  PATH
装了却没找到，说明安装布局变了，改本文件的 resolve_codex，不要在调用处写死路径。"""


def resolve_codex() -> Path:
    """找到 `codex.exe`；非 Windows（含 WSL）只认 `PATH` 上的 `codex`。

    **调用方不要经过 bash 去找它**——`bash` 在 `PATH` 上可能是 WSL 的那个，
    WSL 坏掉时它会失败，而 `Popen` 依然成功返回，于是「已派出」是假的：
    派活台账记下了会话，实际什么都没起来。
    """
    if os.name != "nt":
        found = shutil.which("codex")
        if found:
            return Path(found)
        raise SystemExit("找不到 codex：非 Windows 只查 PATH。")
    localapp = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    hits = sorted((localapp / "OpenAI/Codex/bin").glob("*/codex.exe"),
                  key=lambda q: q.stat().st_mtime, reverse=True)
    if hits:
        return hits[0]
    ext = sorted(Path.home().glob(
        ".vscode/extensions/openai.chatgpt-*/bin/windows-x86_64/codex.exe"))
    if ext:
        return ext[-1]
    found = shutil.which("codex")
    if found:
        return Path(found)
    raise SystemExit(MISSING)


PROCESS_NAMES = ("codex.exe", "codex")
CAN_QUEUE = True
SESSION_WAIT = 30

def worker_home(root: Path | None = None) -> Path:
    """同一项目的乙方共用状态与记忆；不使用甲方的 CODEX_HOME。"""
    from shiftboss.config import control_dir
    from shiftboss.inbox import origin_git_dir
    from shiftboss.paths import project_root
    root = root or project_root()
    return (control_dir(origin_git_dir(root), root) / "codex-home").resolve()


def user_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").resolve()


def _toml_value(value) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k)} = {_toml_value(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml_value, value)) + "]"
    return json.dumps(value, ensure_ascii=False)


def prepare_home(home: Path, check: bool = False) -> bool:
    """只初始化登录与模型配置，不复制甲方的历史、记忆、指令或钩子。"""
    source = user_home()
    if home.resolve() == source:
        raise ValueError("乙方 CODEX_HOME 不得与甲方共用")
    wanted = ["config.toml"] + (["auth.json"] if (source / "auth.json").is_file() else [])
    missing = [name for name in wanted if not (home / name).is_file()]
    if check:
        for name in missing:
            print(f"缺乙方 Codex 配置：{home / name}")
        return not missing
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if "config.toml" in missing:
        path = source / "config.toml"
        config = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        keys = ("model", "model_provider", "model_providers", "model_reasoning_effort",
                "model_reasoning_summary", "service_tier", "cli_auth_credentials_store")
        text = "\n".join(f"{key} = {_toml_value(config[key])}" for key in keys if key in config)
        text += "\n\n[features]\nmemories = true\nexternal_agent_memory_import = false\n"
        text += "\n[memories]\nuse_memories = true\ngenerate_memories = true\n"
        (home / "config.toml").write_text(text, encoding="utf-8")
    if "auth.json" in missing:
        descriptor = os.open(home / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write((source / "auth.json").read_bytes())
    return True


def configured(argv: list[str]) -> bool:
    """按派活方式起的：`-C` 指副本、权限全开、逐次传入副本信任。"""
    return (any(arg in ("-C", "--cd") for arg in argv)
            and "danger-full-access" in argv and "never" in argv
            and any("trust_level" in arg and "trusted" in arg for arg in argv))


def step_count(session_id: str | None) -> int | None:
    """Codex 的恢复靠 `queue`，不需要按步数判接上与否。"""
    return None


# 推理强度由派活方按任务表现调整（用户授权）：max、ultra 会触发 codex 自身的 plan 模式，不在可选范围。
EFFORTS = ("low", "medium", "high", "xhigh")

# 执行方只用 exec_command、write_stdin、apply_patch、view_image（实测 70 个会话、9330 次调用，
# 网页搜索 0 次）；不用的内置工具关掉，省下每次请求的工具定义，也免得浏览器类工具往会话里塞截图。
UNUSED_FEATURES = ("image_generation", "browser_use", "browser_use_external", "in_app_browser",
                   "computer_use", "apps", "hooks", "external_agent_memory_import")


def tui_command(copy_win: str, prompt: str, *, resume_id: str | None = None, effort: str | None = None) -> list[str]:
    """新派、续开与恢复都使用乙方 CODEX_HOME；信任只传给这一次 TUI。"""
    # 路径是 TOML 表的带引号键，整个表是一个配置值，避免路径里的点被当成层级。
    project = json.dumps(str(Path(copy_win).resolve()), ensure_ascii=False)
    trust = "projects={" + project + '={trust_level="trusted"}}'
    if effort is not None and effort not in EFFORTS:
        raise ValueError(f"推理强度只能是 {'、'.join(EFFORTS)}：{effort}")
    disabled = [arg for feature in UNUSED_FEATURES for arg in ("--disable", feature)]
    home = worker_home(Path(copy_win))
    prepare_home(home)
    if resume_id and not any((home / "sessions").rglob(f"rollout-*{resume_id}.jsonl")):
        raise SystemExit(f"会话 {resume_id} 不在乙方 CODEX_HOME（{home}）；请以 --fresh 派新会话，不回退到甲方目录。")
    return ([sys.executable, "-B", "-c", "from shiftboss.workers.codex import main; raise SystemExit(main())",
             "--home", str(home),
             "-C", copy_win, "-c", trust, *disabled, "--enable", "memories",
             "-c", "memories.use_memories=true", "-c", "memories.generate_memories=true",
             "-s", "danger-full-access", "-a", "never"]
            + (["-c", f'model_reasoning_effort="{effort}"'] if effort else [])
            + (["resume", resume_id] if resume_id else []) + [prompt])


def rollout_of(session_id: str) -> Path | None:
    hits = list((worker_home() / "sessions").rglob(f"rollout-*{session_id}.jsonl"))
    return hits[0] if hits else None


def session_has_images(session_id: str | None) -> bool:
    """会话历史里有图片（view_image 等）。codex 有图片时 resume 不按增量发，每次请求重传全部图片。"""
    path = rollout_of(session_id) if session_id else None
    if not path:
        return False
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return any('"input_image"' in line for line in handle)
    except OSError:
        return False


def newest_session(copy_win: str, since: float, previous: str | None = None,
                   previous_steps: int | None = None) -> str | None:
    """`since` 之后在这个副本里**新建**的 TUI 会话号。派完立刻记下来，好让下一轮投得进去。

    **判据是会话的创建时刻，不是 rollout 的 mtime。** 同一个副本上如果还有一个
    仍在干活的旧会话，它的 rollout 一直在被写，mtime 永远是新的——按 mtime 找
    就会把那个旧会话当成刚起的这个记进台账。2026-09-09 重启分析线时就这么错过一次：
    新任务书的台账里记下的是上一条线的会话号。
    """
    newest = None
    # 共享会话目录按派活方项目定位；执行副本可能正在解决配置合并冲突。
    for path in (worker_home() / "sessions").rglob("rollout-*.jsonl"):
        try:
            if path.stat().st_mtime < since - 2:
                continue
            meta = json.loads(path.open(encoding="utf-8").readline()).get("payload", {})
        except (OSError, ValueError):
            continue
        if not ((str(meta.get("originator", "")).startswith("codex-tui")
                 or meta.get("originator") == "codex_vscode")
                and same_dir(meta.get("cwd"), copy_win)):
            continue
        created = session_started(meta)
        if created is None or created < since - 2:
            continue  # 旧会话被写热了而已，不是这一次起的
        if newest is None or created > newest[0]:
            newest = (created, str(meta.get("session_id", "")) or None)
    return newest[1] if newest else None


def session_started(meta: dict) -> float | None:
    """rollout 头一行记的会话创建时刻（epoch 秒）；读不出来就返回 None。"""
    stamp = meta.get("timestamp")
    if not isinstance(stamp, str):
        return None
    import datetime
    try:
        text = stamp.replace("Z", "+00:00")
        return datetime.datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def model_of(session_id: str | None) -> str | None:
    """实际使用的模型，带推理档位；读不到返回 None。"""
    roll = rollout_of(session_id) if session_id else None
    model = None
    try:
        for line in (roll.read_text(encoding="utf-8", errors="replace").splitlines() if roll else []):
            if '"turn_context"' not in line:
                continue
            payload = json.loads(line).get("payload", {})
            effort = (payload.get("collaboration_mode") or {}).get("settings", {}).get("reasoning_effort")
            model = payload.get("model") and "/".join(filter(None, (payload["model"], effort)))
    except (OSError, ValueError):
        return None
    return model


def terminal_event(session_id: str | None) -> tuple[str, object] | None:
    """只按执行生命周期判断；完成后的 token/item 记账不重开任务。"""
    roll = rollout_of(session_id) if session_id else None
    if roll is None:
        return None
    terminal = None
    current_turn = None
    trusted = True
    try:
        with roll.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    # 历史坏行不能永久遮掉后续完整的新轮；坏行之后须重新看到开始事件。
                    current_turn, terminal, trusted = None, None, False
                    continue
                if row.get("type") != "event_msg":
                    continue
                payload = row.get("payload") or {}
                kind = payload.get("type")
                turn = payload.get("turn_id") or payload.get("root_turn_id")
                if kind in ("task_started", "turn_started"):
                    current_turn, terminal, trusted = turn, None, True
                elif trusted and kind in ("task_complete", "turn_aborted"):
                    if current_turn and turn and current_turn != turn:
                        continue  # 旧轮延迟终态不能结束正在执行的新轮。
                    stamp = row.get("timestamp")
                    terminal = (stamp, payload.get("error") if kind == "task_complete" else None) if isinstance(stamp, str) else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None  # 包括并发追加的半行：未知不当作可安全恢复。
    return terminal


def parked_at(session_id: str | None) -> str | None:
    """正常完成或取消后的停靠时刻；错误由 failed_at 另行分类。"""
    terminal = terminal_event(session_id)
    return terminal[0] if terminal else None


def failed_at(session_id: str | None) -> str | None:
    """最新执行以结构化错误结束；新执行开始后即清除，不匹配正文里的错误文字。"""
    terminal = terminal_event(session_id)
    return terminal[0] if terminal and isinstance(terminal[1], (dict, str)) and terminal[1] else None


def sandbox_warning(sid: str | None) -> str | None:
    """最后一轮 `turn_context` 记的沙箱不是全开时返回告警。"""
    roll = rollout_of(sid) if sid else None
    sandbox = None
    try:
        if roll:
            with roll.open(encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue  # A concurrently appended last line may be incomplete.
                    if record.get("type") == "turn_context":
                        sandbox = record.get("payload", {}).get("sandbox_policy", "未确认")
    except OSError as exc:
        sandbox = f"未确认：{exc}"
    mode = sandbox.get("type") if isinstance(sandbox, dict) else sandbox
    if mode == "danger-full-access":
        return None
    return f"最后一轮沙箱 {sandbox or '未确认（没有 turn_context）'}"


def texts_of(content) -> str:
    """把一条消息的 content 摊平成纯文本。

    **不要拿 `json.dumps` 的结果去比对**：投进去的消息里有真换行，
    而 rollout 与 queue 存的是转义后的 `\n`，字面比对必然落空。
    2026-09-02 我因此第二次误报「没投进去」——第一次是会话忙，这次是换行。
    """
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return "".join(texts_of(v) for k, v in content.items()
                       if k in ("text", "content", "input_text"))
    if isinstance(content, list):
        return "".join(texts_of(x) for x in content)
    return ""


def parked_in_queue(session_id: str, message: str) -> bool:
    """这条消息还躺在乙方 CODEX_HOME 的队列里等这个会话消费。"""
    db = worker_home() / "queue_1.sqlite"
    if not db.exists():
        return False
    head = message[:40]
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = con.execute("select payload_json from queued_items where thread_id = ?",
                           (session_id,)).fetchall()
        con.close()
    except sqlite3.Error:
        return False
    for (payload,) in rows:
        try:
            body = json.loads(payload or "{}")
        except ValueError:
            continue
        if head in texts_of(body.get("UserInput", {}).get("content")):
            return True
    return False


def _queue_command_output(result) -> None:
    for value in (result.stdout, result.stderr):
        if isinstance(value, bytes):
            value = value.decode('utf-8', errors='replace')
        if value:
            print(value, end='' if value.endswith('\n') else '\n')


def queue_into(session_id: str, message: str, alive=None) -> bool:
    """往活着的会话里投一条（只供 `--recover` 接回意外中断的本轮），**返回是否真的投进去了**。

    **`codex queue` 的退出码不是判据**：会话已经死了它照样退 0、照样打印
    「Queued message」，那条消息进 `~/.codex/queue_1.sqlite` 躺着，永远不执行。
    2026-09-01 实测。

    **但「rollout 没长出来」也不等于没投进去。** 会话正忙时 `queue` 就是先把消息
    停在那张表里，等它空闲再消费——2026-09-02 我据此误报了一次「没投进去」，
    而调用方看见 False 会去 `resume`，**在同一个副本上开出第二个会话**。
    所以判据分三档：rollout 里真的多了一条 → 已消费；还停在队列里、且这个副本上
    TUI 还活着 → **也算投进去了**，只是等它忙完；两样都不是 → 才是丢了。
    `alive`（判这个副本上 TUI 还活着的函数）空着时退化成只认第一档（宁可误报丢了，也不要凭空当成活的）。
    """
    roll = rollout_of(session_id)
    if roll is None:
        return False

    def hits() -> int:
        """rollout 里有几条**用户消息**装着这段文本。

        判据是这个数**变多**，不是「有没有」，也不是「rollout 长没长大」：

        - 「rollout 长大了」对**在干活的会话永远为真**（它自己一直在写事件）。
          2026-09-01 我就是这么连着两次上报「投递成功」，而消息其实一直躺在
          `~/.codex/queue_1.sqlite` 里没被消费——**忙碌的会话收不下 queue**。
        - 「有没有这段文本」也不行：投进去的是**固定不变的提示词**，
          上一轮那条一直在 rollout 里，一查就命中，同样永远为真。
        """
        head = message[:40]
        n = 0
        for line in roll.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                pl = json.loads(line).get("payload", {})
            except ValueError:
                continue
            if (pl.get("type") == "message" and pl.get("role") == "user"
                    and head in texts_of(pl.get("content"))):
                n += 1
        return n

    before = hits()
    # **`queue` 要给超时。** 会话已经关掉时它会卡住不返回，而这一刻任务书的交代
    # 已经提交推送了——外面看见的是「派活命令没反应」，台账却还没更新，
    # 掐掉重来就会把交代写第二遍。卡住等同于投不进去，交给下面 resume 那一档。
    try:
        result = subprocess.run([str(resolve_codex()), "queue", "--thread", session_id,
                        "--message", message], capture_output=True, text=True,
                       timeout=30, env={**os.environ, "CODEX_HOME": str(worker_home())})
    except subprocess.TimeoutExpired as exc:
        print('codex queue 未在命令时限内结束；投递未确认。')
        _queue_command_output(exc)
        return False
    if result.returncode:
        print(f'codex queue 退出 {result.returncode}；投递未确认。')
        _queue_command_output(result)
        return False
    for _ in range(30):
        time.sleep(1)
        if hits() > before:
            return True
    if alive and parked_in_queue(session_id, message) and alive():
        print("  （会话正忙，消息停在 codex 队列里等它空闲——这也算投进去了）")
        return True
    return False


def prepare(copies: list[Path], check: bool) -> bool:
    """同一项目的副本共用乙方 CODEX_HOME，信任仍随启动传入。"""
    return all(prepare_home(home, check) for home in {worker_home(copy) for copy in copies})


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ.copy()
    if args[:1] == ["--home"]:
        from shiftboss.state import SESSION_ID_ENV_KEYS
        env["CODEX_HOME"] = args[1]
        args = args[2:]
        for key in (
            *SESSION_ID_ENV_KEYS,
            "ANTIGRAVITY_AGENT",
            "ANTIGRAVITY_TRAJECTORY_ID",
            "ANTIGRAVITY_SOURCE_METADATA",
            "ANTIGRAVITY_CSRF_TOKEN",
        ):
            env.pop(key, None)
    try:
        exe = resolve_codex()
    except SystemExit as err:
        print(err, file=sys.stderr)
        return 127
    if args[:1] == ["--resolve-only"]:
        print(exe)
        return 0
    return subprocess.run([str(exe), *args], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
