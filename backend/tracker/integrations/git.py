"""The few ``git`` questions and chores this app asks itself, outside a session.

Whether a pull request needs rebasing at all is a fact ``git`` can answer for nothing,
so it is asked here rather than of a paid session: fetch ``main`` and the PR's branch,
and ask whether ``main`` is already an ancestor of the branch. Only a branch that is
behind gets a session, and it gets one in a worktree of its own, made and removed here,
so the checkout a person is standing in is never moved. A comment fix asks one thing of
a checkout before a session may commit in it: which branch it is on
(``current_branch``).

Every call goes through ``processes.run`` (PLAN crons §3, S3), so a test sees the real
argv while no ``git`` is started, and every call has a timeout: the cron is unattended,
and a fetch hung on a dead network must not hold the run for ever.
"""

import shutil
import subprocess
from pathlib import Path

from tracker.integrations import processes

MAIN_BRANCH = "main"

FETCH_TIMEOUT_SECONDS = 300
"""A fetch of a busy repository after a night of merges can take a while."""

LOCAL_TIMEOUT_SECONDS = 60
"""Everything else here only reads or writes the local repository."""


class GitError(RuntimeError):
    """``git`` could not do what it was asked, with its own words in the message."""


def remote_ref(branch: str) -> str:
    """Where a fetch of ``branch`` from ``origin`` is kept: its remote-tracking ref."""
    return f"refs/remotes/origin/{branch}"


def _git(repo_dir: str, *arguments: str, timeout: float = LOCAL_TIMEOUT_SECONDS):
    """Run one ``git -C <repo_dir> ...`` and hand back the completed process.

    A non-zero exit is the caller's to read — ``merge-base --is-ancestor`` answers "no"
    that way — but a timeout or a missing ``git`` is never an answer, so both become a
    ``GitError`` naming what was being done.
    """
    argv = ["git", "-C", repo_dir, *arguments]
    try:
        return processes.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise GitError(f"git {arguments[0]} timed out after {timeout:.0f}s") from error
    except OSError as error:
        raise GitError(f"git {arguments[0]} could not be started: {error}") from error


def _checked(repo_dir: str, *arguments: str, timeout: float = LOCAL_TIMEOUT_SECONDS) -> str:
    """``_git``, where anything but exit 0 is a failure; returns what it printed."""
    completed = _git(repo_dir, *arguments, timeout=timeout)
    if completed.returncode != 0:
        said = (completed.stderr or completed.stdout or "").strip()
        raise GitError(f"git {arguments[0]} exited {completed.returncode}: {said}")
    return (completed.stdout or "").strip()


def fetch(repo_dir: str, branch: str) -> tuple[str, str]:
    """Fetch ``main`` and ``branch`` from ``origin``; their commits, ``(main, branch)``.

    The refspecs are spelled out, with a ``+``, so the remote-tracking refs follow the
    remote even after a force-push — which is exactly what a rebased branch is — and
    nothing local (a branch, a worktree, the index) is touched.
    """
    _checked(
        repo_dir,
        "fetch",
        "origin",
        f"+refs/heads/{MAIN_BRANCH}:{remote_ref(MAIN_BRANCH)}",
        f"+refs/heads/{branch}:{remote_ref(branch)}",
        timeout=FETCH_TIMEOUT_SECONDS,
    )
    main = _checked(repo_dir, "rev-parse", remote_ref(MAIN_BRANCH))
    head = _checked(repo_dir, "rev-parse", remote_ref(branch))
    return main, head


def is_ancestor(repo_dir: str, ancestor: str, descendant: str) -> bool:
    """Whether ``ancestor`` is in the history of ``descendant``.

    ``git merge-base --is-ancestor`` says yes with exit 0 and no with exit 1; anything
    else is git failing to answer, not a "no".
    """
    completed = _git(repo_dir, "merge-base", "--is-ancestor", ancestor, descendant)
    if completed.returncode in (0, 1):
        return completed.returncode == 0
    said = (completed.stderr or completed.stdout or "").strip()
    raise GitError(f"git merge-base exited {completed.returncode}: {said}")


def add_worktree(repo_dir: str, path: Path, commit: str) -> None:
    """Check ``commit`` out, detached, in a new worktree at ``path``.

    Detached, so no local branch is created or moved: the PR's branch exists here only
    as the commit that was fetched. ``--force`` only overrides git's refusal to reuse a
    path that is still registered but whose directory is gone (a crash after the
    directory was cleared); the directory itself is cleared first by
    ``remove_worktree``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    _checked(repo_dir, "worktree", "add", "--force", "--detach", str(path), commit)


def remove_worktree(repo_dir: str, path: Path) -> None:
    """Remove the worktree at ``path``, whatever state it was left in, and its directory.

    ``--force`` twice, because a worktree a session left mid-rebase, with conflicts or
    untracked files in it, is refused by a single one. When git does not know the path
    as a worktree at all, what is there is debris of ours under ``CRON_WORK_DIR`` and is
    deleted. Only ``path`` is ever named: ``git worktree prune`` would also forget a
    person's own worktree whose directory is only missing for now.

    Its exit is not read: this is cleanup, called before a worktree is made and again
    in a ``finally``, and a "not a working tree" from git means there was nothing to do.
    """
    try:
        _git(repo_dir, "worktree", "remove", "--force", "--force", str(path))
    except GitError:
        pass
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def current_branch(repo_dir: str) -> str:
    """The branch checked out in ``repo_dir``, or ``HEAD`` when it is detached.

    Asked before a session is let commit and push in a person's checkout: a fix made
    on whatever branch the checkout happens to be standing on would be pushed to the
    wrong pull request, or to none. Anything but a clean answer — not a repository, no
    ``git`` — is a ``GitError`` in git's own words.
    """
    return _checked(repo_dir, "rev-parse", "--abbrev-ref", "HEAD")
