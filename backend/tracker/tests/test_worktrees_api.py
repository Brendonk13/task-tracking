"""``GET /worktrees``: the checkouts a ticket's sessions can be pointed at.

The worktrees are real directories under ``tmp_path``, laid out the way ``git worktree``
leaves them, so the listing and the branch reading run for real against files.
"""

from pathlib import Path

import pytest

from tracker import models
from tracker.services import sessions

pytestmark = pytest.mark.django_db


def main_checkout(root: Path, name: str, head: str) -> Path:
    """A plain clone: ``.git`` is a directory with ``HEAD`` inside it."""
    directory = root / name
    (directory / ".git").mkdir(parents=True)
    (directory / ".git" / "HEAD").write_text(f"{head}\n")
    return directory


def linked_worktree(root: Path, name: str, head: str, *, relative: bool = False) -> Path:
    """A ``git worktree add`` checkout: ``.git`` is a file pointing at its real git dir."""
    directory = root / name
    directory.mkdir(parents=True)
    gitdir = root / ".bare" / "worktrees" / name
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text(f"{head}\n")
    pointer = Path("..") / ".bare" / "worktrees" / name if relative else gitdir
    (directory / ".git").write_text(f"gitdir: {pointer}\n")
    return directory


@pytest.fixture
def worktrees_dir(settings, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    root.mkdir()
    settings.WORKTREES_DIR = str(root)
    settings.DEFAULT_WORKING_DIRECTORY = str(root / "0_main")
    return root


def test_numbered_subdirectories_are_listed_by_number_with_their_branch(
    client, worktrees_dir
):
    """Only numbered directories are worktrees, and each says what it has checked out.

    The order is by the number, not the text — "2_x" before "11_y" — because that is
    the order they were made in and the order a person looks for them in. A branch name
    with a slash in it is one name, not a path.
    """
    main_checkout(worktrees_dir, "0_main", "ref: refs/heads/main")
    linked_worktree(worktrees_dir, "11_worktree_config", "ref: refs/heads/feat/con-11-config")
    linked_worktree(worktrees_dir, "2_datadog", "ref: refs/heads/con-2-datadog", relative=True)
    (worktrees_dir / "handoffs").mkdir()
    (worktrees_dir / "current.txt").write_text("1_lint")
    (worktrees_dir / "9_notes.txt").write_text("a file, not a worktree")

    response = client.get("/worktrees")

    assert response.status_code == 200, response.content
    assert response.json() == {
        "default_directory": str(worktrees_dir / "0_main"),
        "worktrees": [
            {"name": "0_main", "path": str(worktrees_dir / "0_main"), "branch": "main"},
            {
                "name": "2_datadog",
                "path": str(worktrees_dir / "2_datadog"),
                "branch": "con-2-datadog",
            },
            {
                "name": "11_worktree_config",
                "path": str(worktrees_dir / "11_worktree_config"),
                "branch": "feat/con-11-config",
            },
        ],
    }


def test_a_worktree_with_no_branch_to_show_is_still_listed(client, worktrees_dir):
    """A detached HEAD, a broken pointer and a plain directory all have no branch.

    None of them is a reason to hide the directory: a person may still want a session
    to run there, and the missing branch is itself worth seeing.
    """
    main_checkout(worktrees_dir, "1_detached", "0123456789abcdef0123456789abcdef01234567")
    (worktrees_dir / "2_plain").mkdir()
    (worktrees_dir / "3_broken").mkdir()
    (worktrees_dir / "3_broken" / ".git").write_text("gitdir: /nowhere/at/all\n")

    listed = client.get("/worktrees").json()["worktrees"]

    assert [(w["name"], w["branch"]) for w in listed] == [
        ("1_detached", None),
        ("2_plain", None),
        ("3_broken", None),
    ]


@pytest.mark.parametrize("configured", ["", "missing"], ids=["blank", "not-there"])
def test_a_worktrees_dir_that_is_not_there_offers_nothing(
    client, settings, tmp_path, configured
):
    """Nothing to list is an empty list, not an error: the form still takes a typed path."""
    settings.WORKTREES_DIR = str(tmp_path / configured) if configured else ""
    settings.DEFAULT_WORKING_DIRECTORY = "/somewhere/else"

    response = client.get("/worktrees")

    assert response.status_code == 200, response.content
    assert response.json() == {"default_directory": "/somewhere/else", "worktrees": []}


def test_a_session_runs_in_its_tickets_directory_only_while_that_directory_is_there(
    tmp_path,
):
    """The rule every cron step shares for where a ticket's session runs.

    A ticket nobody pointed anywhere, and a session about no ticket at all (a pull
    request not linked to one), run in the default. A chosen worktree that has since
    been removed is the ordinary end of a piece of work, so it falls back too instead
    of failing the session.
    """
    chosen = tmp_path / "1_lint"
    chosen.mkdir()
    default = str(tmp_path / "0_main")
    pointed = models.Ticket.objects.create(title="t", working_directory=str(chosen))
    unpointed = models.Ticket.objects.create(title="u")

    assert sessions.directory_for(pointed, default) == str(chosen)
    assert sessions.directory_for(unpointed, default) == default
    assert sessions.directory_for(None, default) == default

    chosen.rmdir()

    assert sessions.directory_for(pointed, default) == default
