"""练习回放接口。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from ..services.follow_score import score_session
from ..services.media_tools import safe_id
from ..services.session_store import session_store

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


@router.get("")
async def list_sessions():
    return {"items": session_store.list()}


@router.get("/{session_id}")
async def get_session(session_id: str):
    if not safe_id(session_id):
        raise HTTPException(400, "非法回放 ID")
    session = session_store.get(session_id)
    if not session:
        raise HTTPException(404, "回放不存在")
    return session


@router.get("/{session_id}/follow")
async def get_follow(session_id: str, refresh: bool = False):
    """跟随度：每条回放 60 格的平均分，结果缓存进 meta.json。

    回放页的分段条和 History 的「学习进度」都读这个接口，保证两处口径一致。
    """
    if not safe_id(session_id):
        raise HTTPException(400, "非法回放 ID")
    if not (session_store.root / session_id).exists():
        raise HTTPException(404, "回放不存在")
    result = await asyncio.to_thread(score_session, session_id, refresh)
    if not result:
        raise HTTPException(409, "这条回放还没有骨架数据，无法计算跟随度")
    return result


@router.delete("/{session_id}")
async def delete_session(session_id: str):
    if not safe_id(session_id):
        raise HTTPException(400, "非法回放 ID")
    if not (session_store.root / session_id).exists():
        raise HTTPException(404, "回放不存在")
    session_store.delete(session_id)
    return {"deleted": session_id}
