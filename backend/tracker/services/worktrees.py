"""The git worktrees a ticket's sessions can be pointed at.

Work on a ticket happens in its own worktree, kept beside the others under
``WORKTREES_DIR`` and named with a number first ("0_main", "1_lint"). A person importing
a ticket by hand picks one of them, so this lists what is there and which branch each has
checked out — the branch is what tells two worktrees apart when the names do not.

Everything here is read from the filesystem on request. Worktrees come and go and switch
branch many times a day, so nothing about them is stored.
"""

import re
from pathlib import Path

from django.conf import settings

NUMBERED = re.compile(r"^(\d+)")
"""A worktree's name starts with a number; anything else in the directory is not one."""

BRANCH_REF = "ref: refs/heads/"
GITDIR = "gitdir:"


def branch_of(directory: Path) -> str | None:
    """The branch checked out in ``directory``, or ``None`` when there is not one.

    Read from ``HEAD`` rather than by asking ``git``: listing twenty worktrees would
    otherwise start twenty processes for a value that sits in a one-line file. A linked
    worktree's ``.git`` is a file pointing at where its ``HEAD`` really lives, so that
    pointer is followed first. ``None`` covers both a detached ``HEAD`` and a directory
    that is not a checkout at all — either way there is no branch to show.
    """
    git = directory / ".git"
    try:
        if git.is_file():
            pointer = git.read_text().strip()
            if not pointer.startswith(GITDIR):
                return None
            # A relative pointer is relative to the worktree; an absolute one wins.
            git = directory / pointer.removeprefix(GITDIR).strip()
        head = (git / "HEAD").read_text().strip()
    except OSError:
        return None
    if not head.startswith(BRANCH_REF):
        return None
    return head.removeprefix(BRANCH_REF)


def numbered_worktrees() -> list[dict]:
    """The numbered subdirectories of ``WORKTREES_DIR``, in the order of their numbers.

    Ordered by the number rather than the text, so "2_x" comes before "11_y". A
    ``WORKTREES_DIR`` that is blank or not there is simply nothing to offer: the form
    still takes a path typed by hand.
    """
    if not settings.WORKTREES_DIR:
        return []
    root = Path(settings.WORKTREES_DIR)
    if not root.is_dir():
        return []
    found = []
    for entry in root.iterdir():
        match = NUMBERED.match(entry.name)
        if match and entry.is_dir():
            found.append((int(match.group(1)), entry.name, entry))
    return [
        {"name": name, "path": str(path), "branch": branch_of(path)}
        for _number, name, path in sorted(found)
    ]
