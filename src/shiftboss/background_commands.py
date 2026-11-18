"""Existing slow source rules registered in resident verification, without a new runner."""
from pathlib import Path
from shiftboss import config


def checks(root: Path | None = None) -> list[dict]:
    """常驻执行完整 argv，不按本次改动路径跳过。"""
    checks = []
    for item in config.fast_commands(root):
        flag = item.get('background', False)
        if not isinstance(flag, bool):
            raise ValueError('merge.fast_commands.background 必须是布尔值')
        if flag:
            run = item['run']
            if not isinstance(run, list) or not run or not all(isinstance(x, str) for x in run):
                raise ValueError('后台结构检查必须登记完整 argv')
            idle = item.get('idle_timeout_seconds', 0)
            if type(idle) is not int or idle < 0:
                raise ValueError('merge.fast_commands.idle_timeout_seconds 必须是非负整数')
            checks.append(item)
    return checks


def commands(root: Path | None = None) -> list[list[str]]:
    return [list(item['run']) for item in checks(root)]

