"""FastAPI routes mounted inside the existing RhinoAI runtime."""
import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException
from rhino.runtime.api.dependencies import RuntimeUser

from carbonkylin.audit import audited_summary
from carbonkylin.bridge import capability_catalog
from carbonkylin.mission import Mission
from carbonkylin.workflow import create_run
from .access import authorized_workspace


router = APIRouter(prefix="/api/carbonkylin", tags=["CarbonKylin2.0"])
RUNS = "/threads/{thread_id}/runs"


@router.get("/capabilities")
async def capabilities(user: RuntimeUser):
    return {"mode": "local_simulation", "production_enabled": False,
            "design_catalog": capability_catalog()}


@router.get(RUNS)
async def list_runs(thread_id: UUID, user: RuntimeUser):
    workspace = await authorized_workspace(user["id"], thread_id)
    return {"items": await asyncio.to_thread(workspace.listing)}


@router.post(RUNS, status_code=201)
async def start_run(thread_id: UUID, payload: dict, user: RuntimeUser):
    workspace = await authorized_workspace(user["id"], thread_id)
    try:
        mission = Mission.parse(payload)
    except (ValueError, TypeError, OverflowError) as error:
        raise HTTPException(422, "模拟参数不符合约束") from error
    # This route has no software key, command, account, credential or submission flag.
    return await asyncio.to_thread(create_run, workspace, mission)


async def _read(thread_id, run_id, user, audit):
    workspace = await authorized_workspace(user["id"], thread_id)
    try:
        if audit:
            return await asyncio.to_thread(audited_summary, workspace, run_id)
        return await asyncio.to_thread(workspace.load, run_id)
    except FileNotFoundError as error:
        raise HTTPException(404, "本会话无该运行记录") from error
    except (ValueError, RuntimeError, KeyError) as error:
        raise HTTPException(409, "运行尚未完成或证据不一致，请检查运行记录") from error


@router.get(RUNS + "/{run_id}")
async def read_run(thread_id: UUID, run_id: str, user: RuntimeUser):
    return await _read(thread_id, run_id, user, False)


@router.get(RUNS + "/{run_id}/audit")
async def read_audit(thread_id: UUID, run_id: str, user: RuntimeUser):
    return await _read(thread_id, run_id, user, True)
