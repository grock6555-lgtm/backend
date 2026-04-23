from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from uuid import UUID, uuid4
from datetime import datetime, timezone
from ..database import get_db, AsyncSessionLocal
from ..auth import get_current_user, get_current_user_ws
from ..models import User
from ..schemas import CallStartRequest

router = APIRouter(prefix="/calls", tags=["calls"])

# Активные звонки: user_id -> WebSocket
active_calls: dict[str, WebSocket] = {}


# ─────────────────────────────────────────────────────────────────
# 📡 WebSocket сигнальный сервер (WebRTC)
# ─────────────────────────────────────────────────────────────────
@router.websocket("/signal")
async def call_signal(
    websocket: WebSocket,
    token: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    await websocket.accept()
    user = await get_current_user_ws(websocket, token, db)
    if user is None:
        await websocket.send_json({"event": "error", "detail": "Unauthorized"})
        await websocket.close(code=4001, reason="Unauthorized")
        return

    user_id = str(user.id)
    active_calls[user_id] = websocket

    try:
        while True:
            data = await websocket.receive_json()
            to_user = data.get("to")
            event = data.get("event")

            if to_user and to_user in active_calls:
                try:
                    await active_calls[to_user].send_json({
                        **data,
                        "from": user_id,
                    })
                except Exception:
                    active_calls.pop(to_user, None)
            elif to_user and to_user not in active_calls:
                await websocket.send_json({
                    "event": "user_unavailable",
                    "to": to_user,
                })

    except WebSocketDisconnect:
        active_calls.pop(user_id, None)


# ─────────────────────────────────────────────────────────────────
# 📞 POST /calls/start — инициировать звонок
# ─────────────────────────────────────────────────────────────────
@router.post("/start")
async def start_call(
    req: CallStartRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Проверяем что собеседник существует
    result = await db.execute(
        select(User).where(
            User.id == req.to_user_id,
            User.deleted_at.is_(None),
        )
    )
    peer = result.scalar_one_or_none()
    if not peer:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="User not found")

    call_id = uuid4()

    # Уведомляем собеседника через сигнальный сервер
    peer_ws = active_calls.get(str(req.to_user_id))
    if peer_ws:
        try:
            await peer_ws.send_json({
                "event": "incoming_call",
                "call_id": str(call_id),
                "from": str(current_user.id),
                "from_display_name": current_user.display_name,
                "from_avatar_url": current_user.avatar_url,
                "call_type": req.call_type,
            })
        except Exception:
            active_calls.pop(str(req.to_user_id), None)

    return {
        "call_id": str(call_id),
        "to_user_id": str(req.to_user_id),
        "call_type": req.call_type,
        "status": "initiated",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }


# ─────────────────────────────────────────────────────────────────
# 📋 GET /calls/history — история звонков (заглушка)
# ─────────────────────────────────────────────────────────────────
@router.get("/history")
async def get_call_history(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return []
