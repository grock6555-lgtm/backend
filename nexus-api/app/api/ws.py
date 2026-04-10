from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Query
import json

router = APIRouter(prefix="/ws", tags=["websocket"])

class ConnectionManager:
    def __init__(self):
        self.active_connections = {}

    async def connect(self, user_id: str, websocket: WebSocket):
        await websocket.accept()
        self.active_connections[user_id] = websocket

    def disconnect(self, user_id: str):
        self.active_connections.pop(user_id, None)

    async def send_personal(self, user_id: str, message: dict):
        if user_id in self.active_connections:
            await self.active_connections[user_id].send_json(message)

manager = ConnectionManager()

@router.websocket("/")
async def websocket_endpoint(websocket: WebSocket, token: str = Query(...)):
    user_id = token  # временно, позже из токена
    await manager.connect(user_id, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            to_user = data.get("to")
            if to_user:
                await manager.send_personal(to_user, data)
    except WebSocketDisconnect:
        manager.disconnect(user_id)