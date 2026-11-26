"""UserPromptSubmit 钩子：用户发话的会话认领派活方，规则见 `shiftboss.state.require_dispatcher`。

会话号取钩子输入的 `session_id`，没有输入时取宿主的 Claude Code 或 Codex 会话身份。
"""

from __future__ import annotations

import json
import argparse
import os
from pathlib import Path
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="Codex 工作区钩子：仅项目根与其父目录的会话可认领")
    args = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        session_id = payload.get("session_id")
    except (json.JSONDecodeError, ValueError, AttributeError):
        payload = {}
        session_id = None
    if args.repo:
        repo = args.repo.resolve()
        cwd = payload.get("cwd")
        if not cwd or Path(cwd).resolve() not in (repo, repo.parent):
            return 0
        if str(payload.get("prompt", "")).startswith("ShiftBoss 门铃"):
            return 0  # 后台投递不代表用户切换了甲方。
        os.chdir(repo)
    from shiftboss.state import claim_dispatcher, current_session_id
    session_id = session_id or current_session_id()
    if not session_id:
        return 0
    claim_dispatcher(session_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
