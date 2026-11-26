"""Distinguish retired failures from new results against the repaired source."""

from pathlib import Path

from shiftboss import config
from shiftboss.state import read_state
from shiftboss.verify import git


def reported_after_repair(remote: Path, owner: dict, source: str, observed: float, read) -> bool:
    """Use the archived delivery and the actual result, without consulting publication."""
    # The cutover retires the existing backlog once. Subsequent archives use
    # their own time, including results recorded between merge and archive.
    cutover = read("retired-before", lambda: read_state(
        config.control_dir(remote) / "retired-failures.json").get("before", 0))
    if not source or observed <= cutover:
        return False
    path = owner["archive_path"]
    archived = read(("archived-at", path), lambda: git(
        remote, "log", "-1", "--no-renames", "--diff-filter=A", "--format=%ct",
        "refs/heads/main", "--", path, check=False).stdout.strip())
    if not archived or observed <= int(archived):
        return False

    def ancestor(older, newer):
        return read(("ancestor", older, newer), lambda: git(
            remote, "merge-base", "--is-ancestor", older, newer, check=False).returncode == 0)

    merge = owner["merge"]
    if ancestor(merge, source):
        return True
    # A manual archive may record main's tip long after it took the repair.
    # A repair branch still contained in that tip identifies the earlier fix.
    branch = owner.get("branch")
    if not branch:
        return False
    branch_tip = read(("repair-tip", branch), lambda: git(
        remote, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}", check=False).stdout.strip())
    return bool(branch_tip and ancestor(branch_tip, merge) and ancestor(branch_tip, source))
