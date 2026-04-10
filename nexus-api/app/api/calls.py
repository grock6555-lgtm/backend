from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID
import json
from ..database import get_db
from ..auth import get_current_user
from ..models import User
from ..schemas import CallStartRequest, CallResponse
from datetime import datetime

router = APIRouter(prefix="/calls", tags=["calls"])

active_calls = {}

@router.websocket("/signal")
async def call_signal(websocket: WebSocket, token: str = Query(...)):
    await websocket.accept()
    user_id = token  # временно
    active_calls[user_id] = websocket
    try:
        while True:
            data = await websocket.receive_json()
            to_user = data.get("to")
            if to_user and to_user in active_calls:
                await active_calls[to_user].send_json(data)
    except WebSocketDisconnect:
        active_calls.pop(user_id, None)

@router.post("/start")
async def start_call(
    req: CallStartRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return {"call_id": str(UUID(int=1)), "status": "initiated"}

@router.get("/history")
async def get_call_history(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    return []