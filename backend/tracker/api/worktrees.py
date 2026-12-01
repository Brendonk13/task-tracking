from django.conf import settings
from ninja import Router

from tracker import schemas
from tracker.services import worktrees

router = Router(tags=["worktrees"])


@router.get("", response=schemas.Worktrees)
def list_worktrees(request):
    """The worktrees a ticket's sessions can run in, and the directory a form starts on.

    Read from disk on every call, so a worktree made a minute ago is offered and the
    branch shown is the one checked out now.
    """
    return {
        "default_directory": settings.DEFAULT_WORKING_DIRECTORY,
        "worktrees": worktrees.numbered_worktrees(),
    }
