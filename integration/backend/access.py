"""Re-use Runtime V2 authentication and thread ACLs on API and graph paths."""
import os
from pathlib import Path
from uuid import UUID

from carbonkylin.ledger import Workspace
from rhino.config import BACKEND_ROOT
from rhino.runtime.persistence.thread_store import ThreadStore


async def authorized_workspace(owner, thread_id):
    if not owner or not thread_id:
        raise PermissionError("missing runtime identity")
    thread = UUID(str(thread_id))
    owner = str(owner)
    # Refuses deleted, non-existent and foreign threads in the host database.
    await ThreadStore().get(owner_id=owner, thread_id=thread)
    base = Path(os.getenv("CK2_DATA_ROOT") or BACKEND_ROOT / "data" / "carbonkylin")
    return Workspace(base, owner, str(thread))


async def for_runtime(runtime):
    cfg = runtime.config.get("configurable", {})
    return await authorized_workspace(cfg.get("langgraph_auth_user_id"), cfg.get("thread_id"))
