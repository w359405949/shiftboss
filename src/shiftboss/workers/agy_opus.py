"""独立审核员执行方（`agy_opus`）：复用本机 Antigravity CLI（`agy`），模型固定为 Claude Opus 5.5。

与 `agy` 共用同一安装、会话库与工作区信任清单；仅将模型配置项拆分为 `[workers] agy_opus_model`
（缺省 `claude-opus-5-5-medium`，取值见 `agy models`），使默认开发执行方（`agy`）与独立审核执行方
（`agy_opus`）拥有各自独立的工作副本池、配额与模型绑定。
"""

from __future__ import annotations

from shiftboss.workers import agy as _agy
from shiftboss.workers.agy import (
    CAN_QUEUE,
    HOME,
    PROCESS_NAMES,
    SESSION_WAIT,
    SKIP_PERMISSIONS,
    configured,
    database,
    last_write,
    newest_session,
    parked_at,
    prepare,
    queue_into,
    resolve_agy,
    sandbox_warning,
    step_count,
    trust,
)

DEFAULT_MODEL = "claude-opus-5-5-medium"


def model() -> str:
    """独立审核员会话使用的模型：`[workers] agy_opus_model`，缺省 `DEFAULT_MODEL`。"""
    try:
        from shiftboss.config import _get
        value = _get("workers", "agy_opus_model", DEFAULT_MODEL)
    except (OSError, ValueError, SystemExit):
        value = DEFAULT_MODEL
    return str(value or DEFAULT_MODEL)


def tui_command(copy: str, prompt: str, *, resume_id: str | None = None) -> list[str]:
    """工作目录由启动方设为副本；新开与恢复都显式带 `--model` 绑定 Opus 5.5。"""
    return _agy.tui_command(copy, prompt, resume_id=resume_id, model_name=model())


def model_of(session_id: str | None) -> str | None:
    """实际使用的模型：优先匹配本执行方 `--model` 给定的 Opus 5.5 模型名。"""
    return _agy.model_of(session_id, pinned=model())
