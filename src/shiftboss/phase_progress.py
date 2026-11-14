"""Optional parent-owned progress command for the current phase.

control/phase-progress.json selects a phase title, command argv and optional cwd.
The command prints JSON with progress and updatedAt; it owns incremental caching.
No project command runs unless that private configuration matches the active phase.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import re
import subprocess

from shiftboss.phase import Phase


def refresh(current: Phase) -> Phase:
    if current.status != "active":
        return current
    path = current.path.parent / "phase-progress.json"
    if not path.exists():
        return current
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(settings, dict):
            raise ValueError("progress settings must be an object")
        title = next(line.strip().lstrip("# ") for line in current.text.splitlines() if line.strip())
        if settings.get("phase") != title:
            return current
        command = settings["command"]
        if not isinstance(command, list) or not command or any(not isinstance(arg, str) or not arg for arg in command):
            raise ValueError("progress command must be a nonempty argv list")
        result = subprocess.run(command, cwd=settings.get("cwd"), capture_output=True,
                                text=True, encoding="utf-8", timeout=30, check=True)
        payload = json.loads(result.stdout)
        progress, updated = payload["progress"], payload["updatedAt"]
        if not all(isinstance(value, str) and value.strip() and "\n" not in value and "\r" not in value
                   for value in (progress, updated)):
            raise ValueError("progress and updatedAt must be nonempty single lines")
    except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError) as error:
        progress = "自动统计暂不可用（" + type(error).__name__ + "），不以旧数代替当前结果"
        updated = "统计未完成"
    text = current.text
    for name, value in (("进度", progress), ("更新时间", updated)):
        pattern = rf"^{name}[：:].*$"
        line = f"{name}：{value}"
        if re.search(pattern, text, flags=re.MULTILINE):
            text = re.sub(pattern, lambda _: line, text, count=1, flags=re.MULTILINE)
        else:
            text += "\n" + line + "\n"
    return replace(current, text=text)
