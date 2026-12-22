"""项目配置 `shiftboss.toml`：项目专有的名字与路径只从这里进包。缺项时取中性缺省值；缺文件时 `dispatch` 拒派。

各项的含义见下方各读取函数；派活方生成这份文件时以它们为清单。
"""
from __future__ import annotations

import tomllib
import json
from functools import lru_cache
from pathlib import Path

from shiftboss.paths import project_root

CONFIG_NAME = "shiftboss.toml"


def missing(root: Path | None = None) -> Path | None:
    """缺配置文件时返回它应在的路径，否则 None。"""
    path = (root or project_root()) / CONFIG_NAME
    return None if path.exists() else path


def load(root: Path | None = None) -> dict:
    """每次读取当前文件；只复用相同路径及相同内容的 TOML 解析。"""
    path = ((root or project_root()) / CONFIG_NAME).resolve()
    try:
        contents = path.read_bytes()
    except FileNotFoundError:
        return {}
    return _parse_config(path, contents)


@lru_cache(maxsize=32)
def _parse_config(path: Path, contents: bytes) -> dict:
    return tomllib.loads(contents.decode("utf-8"))


load.cache_clear = _parse_config.cache_clear


def _get(section: str, key: str, default, root: Path | None = None):
    value = load(root).get(section, {}).get(key, default)
    return value


# 自动任务开关：每项自动行为在触发前读 `[automation]`；没写的按开。键、名称、触发者与用途。
AUTOMATION = (
    ("delivery_progress", "交付推进提醒", "brief", "按Git统计连续仅报告合入，达到阈值在简报警告"),
    ("verify", "常驻验证", "verify start", "工具闸支线：按提交生成、发布、跑闸"),
    ("patrol", "巡检", "verify start／patrol start", "页面支线：逐页核对已发布的提交"),
    ("periodic", "定时", "verify start／patrol start", "定时支线：演示构建、ROM 冒烟等定时重活"),
    ("automerge", "自动合入", "定时支线", "满足条件的交回由巡检合并、推送、归档"),
    ("todo_bell", "待办提醒", "门铃", "待办条件满足时敲门铃"),
    ("idle_audit", "空闲审查", "门铃", "连续两次门铃无事可做且 main 前进时提议全项目审查"),
    ("session_recover", "会话恢复", "SessionStart／Interrupt／UserPromptSubmit 钩子", "按收件箱状态接回意外退出的原会话；主动取消和停机不恢复"),
)


def automation(key: str, root: Path | None = None) -> bool:
    if key not in {item[0] for item in AUTOMATION}:
        raise KeyError(f"未登记的自动任务：{key}")
    return bool(_get("automation", key, True, root))


def report_only_warning_after(root: Path | None = None) -> int:
    """简报连续仅报告合入的告警阈值；只提醒，不阻塞提交或重跑检查。"""
    value = _get("brief", "report_only_warning_after", 5, root)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("brief.report_only_warning_after 必须为正整数")
    return value


def plan_file(root: Path | None = None) -> str:
    """生成计划（步骤、闸、分层、后台验证策略）所在文件，相对项目根。"""
    return _get("regen", "plan", "regen.json", root)


def closure_command(root: Path | None = None) -> list[str]:
    """项目算各阶段代码读取闭包的命令；标准输出为 `{阶段名: [路径, …]}` 的 JSON。不配则只用声明的输入。"""
    return list(_get("regen", "closure_command", [], root))


def output_adapter(root: Path | None = None) -> str | None:
    """可选日志存储协议文件，API 为 shiftboss.output-adapter.v1。

    独立验证副本可切换源码；每次读取实际配置，不缓存 checkout 前的声明。
    未声明保持原始日志，声明后的版本/文件/读取错误不能降级为原始读取。
    """
    path = (root or project_root()) / CONFIG_NAME
    declaration = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return declaration.get("verify", {}).get("output_adapter")


def catalog_file(root: Path | None = None) -> str:
    """生产端产物清单，相对项目根。"""
    return _get("regen", "catalog", "derived-artifacts.json", root)


def local_config_file(root: Path | None = None) -> str | None:
    """不进 git 的本机配置文件名；项目没有这种文件时为 None。"""
    return _get("project", "local_config", None, root)


def fast_commands(root: Path | None = None) -> list[dict]:
    """推送前自查与合并时额外运行的项目秒级结构检查：`[{name, run, when}]`。

    `run` 为命令参数列表，或字符串 `"regen.closure_command"` 引用生成计划的闭包命令；
    `when` 为路径前缀列表，本次改动命中其一才运行，省略即每次运行。
    已实测慢项可标 `background = true`：相同 argv 登记进现有常驻闸，前台不重复执行。

    登记规则：每项经用户审查同意后才加入，派活方不自动加；每项须能单独运行，
    不依赖其他项的结果或执行顺序，以便并行。
    """
    return list(_get("merge", "fast_commands", [], root))


def js_module_prefixes(root: Path | None = None) -> list[str]:
    """合并时按 ES 模块检查语法的路径前缀。"""
    return list(_get("merge", "js_module_prefixes", [], root))


def producer_paths(root: Path | None = None) -> list[str]:
    """生成器代码的路径前缀：改了它又改了读取方的线须两段合入（见 `merge.producer_first_reason`）。"""
    return list(_get("merge", "producer_paths", [], root))


def generation_check_skip(root: Path | None = None) -> list[str]:
    """不触发分支生成核对的生成输入：几乎所有阶段都读、核对即等于全量生成的宽输入，由项目登记并写明原因。"""
    return list(_get("merge", "generation_check_skip", [], root))


def baseline_recompute(root: Path | None = None) -> dict:
    """合并时只在这些基线路径上冲突即自动重算：`{paths: [前缀], run: [命令]}`；命令按合入后源码只减不增地写回基线。"""
    return dict(_get("merge", "baseline_recompute", {}, root))


def consumer_paths(root: Path | None = None) -> list[str]:
    """读取派生物的代码路径前缀。"""
    return list(_get("merge", "consumer_paths", [], root))


def js_parser(root: Path | None = None) -> str | None:
    """合并时的 Acorn 路径；声明格式见 parser_path，不配则保持原跳过行为。"""
    path = parser_path("js_parser", root)
    return str(path) if path is not None else None


def parser_path(name: str, root: Path | None = None) -> Path | None:
    """解析 merge.js_parser/typescript_parser 的实际文件路径。

    字符串路径相对项目根（绝对路径保持）；项目外环境使用
    `{local = "本机配置键", path = "环境内相对文件"}`，从 project.local_config
    指定的 JSON 读取绝对环境根。缺文件、缺键和坏声明均报错，不回退或安装包。
    """
    if name not in ("js_parser", "typescript_parser"):
        raise ValueError(f"未登记的解析器：{name}")
    repo = (root or project_root()).resolve()
    value = _get("merge", name, None, repo)
    if value is None:
        return None
    return configured_path(value, repo, f"merge.{name}")


def configured_path(value, root: Path, label: str) -> Path:
    """显式路径或 {local, path} 本机配置声明；只解析，不安装或推断环境。"""
    repo = root.resolve()
    if isinstance(value, str) and value.strip():
        return (repo / value).resolve()
    if not isinstance(value, dict) or set(value) != {"local", "path"}:
        raise ValueError(f"{label} 须为路径或 {{local, path}} 声明")
    key, suffix = value["local"], value["path"]
    if not isinstance(key, str) or not key.strip() or not isinstance(suffix, str) or not suffix.strip():
        raise ValueError(f"{label} 的 local/path 须为非空字符串")
    relative = Path(suffix)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"{label}.path 须为环境根内的相对路径")
    local_file = local_config_file(repo)
    if not isinstance(local_file, str) or not local_file.strip():
        raise ValueError(f"{label} 须先登记 project.local_config")
    local_path = (repo / local_file).resolve()
    try:
        local = json.loads(local_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取本机配置 {local_path}：{exc}") from exc
    environment = local.get(key) if isinstance(local, dict) else None
    if not isinstance(environment, str) or not environment.strip() or not Path(environment).is_absolute():
        raise ValueError(f"{local_path} 的 {key} 须为绝对环境目录；缺少环境包时请用户自行安装")
    base = Path(environment).resolve()
    path = (base / relative).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"{label}.path 实际解析到了环境根之外")
    return path


def closure_inputs(root: Path | None = None) -> list[Path]:
    """regen.closure_inputs：Git 之外实际影响闭包的文件或目录。

    列表项沿 configured_path 的显式路径/{local,path} 协议；内容、路径及目录
    增删进入既有闭包缓存身份。需包含本机配置时显式列出该 JSON；不自动读环境目录。
    """
    repo = (root or project_root()).resolve()
    items = _get("regen", "closure_inputs", [], repo)
    if not isinstance(items, list):
        raise ValueError("regen.closure_inputs 须为显式路径声明列表")
    return [configured_path(value, repo, "regen.closure_inputs") for value in items]


def assertion_dirs(root: Path | None = None) -> list[str]:
    """合并时列出断言增删的测试目录。"""
    return list(_get("merge", "assertion_dirs", [], root))


def ratchet_dirs(root: Path | None = None) -> list[str]:
    """`[brief] ratchets`：按领域分文件的棘轮基线目录，简报逐目录列余量。"""
    return list(_get("brief", "ratchets", [], root))


def check_paths(root: Path | None = None) -> list[str]:
    """非独立运行的检查辅助脚本：只归检查写权，不登记或新增执行项。"""
    return list(_get("verify", "check_paths", [], root))


def approved_tests(root: Path | None = None) -> list[str]:
    """经用户同意新增的测试项：测试文件路径、`路径::用例名`，或闸命令里新出现的参数。"""
    return list(_get("verify", "approved_tests", [], root))


def verify_budget_minutes(root: Path | None = None) -> float | None:
    """常驻验证一轮（生成＋全部闸）的时间预算；超出即报红。不配则不查。

    按被验提交的检出现读，不走 `load` 的缓存：常驻验证是长驻进程，缓存会一直停在启动时那份预算。
    """
    path = (root or project_root()) / CONFIG_NAME
    if not path.exists():
        return None
    with path.open("rb") as handle:
        return tomllib.load(handle).get("verify", {}).get("budget_minutes")


def default_worker(root: Path | None = None) -> str:
    """任务书没写执行方时派给谁。"""
    return _get("workers", "default", "codex", root)


def reviewer_worker(root: Path | None = None) -> str | None:
    """独立审核执行方：`[workers] reviewer`，未配时返回 None（沿用 default_worker）。"""
    value = _get("workers", "reviewer", None, root)
    return str(value).strip() if isinstance(value, str) and value.strip() else None


HUB_NAME = "hub.git"
VERIFICATION_NAME = "verification"  # 控制目录下常驻验证的状态目录


def copies_dir(bare: Path, root: Path | None = None) -> Path:
    """shiftboss 的家目录 `<项目名>.shiftboss/`：bare（`hub.git`）、控制目录、执行方副本与验证工作区都在这里。

    缺省从 bare 的位置认：bare 叫 `hub.git` 时就是它所在的目录；否则是 bare 旁的 `<名>.shiftboss/`。
    """
    value = _get("project", "copies_dir", None, root)
    if value:
        return ((root or project_root()) / value).resolve()
    return default_control_dir(bare).parent


def default_control_dir(bare: Path) -> Path:
    """未配置 `copies_dir`、`control_dir` 时的控制目录；只凭 bare 的位置认，hub 钩子里没有项目根也能用。"""
    bare = Path(bare)
    home = bare.parent if bare.name == HUB_NAME else bare.parent / (bare.name.removesuffix(".git") + ".shiftboss")
    return home / "control"


def control_dir(bare: Path, root: Path | None = None) -> Path:
    """控制目录（私有文档、台账、门铃、报告及乙方共用的 codex-home/）；缺省为副本目录下的 `control/`。"""
    value = _get("project", "control_dir", None, root)
    if value:
        path = (root or project_root()) / value
    elif _get("project", "copies_dir", None, root):
        path = copies_dir(bare, root) / "control"
    else:
        path = default_control_dir(bare)
    path.mkdir(parents=True, exist_ok=True)
    return path


def artifact_dir(bare: Path, root: Path | None = None) -> Path:
    """共享的可重建输出。控制台账和仓库数据不放在这里。"""
    return copies_dir(bare, root) / "out"
