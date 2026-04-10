from fastapi import FastAPI
from .api import auth, users, chats, messages, files, calls, ws, prekeys, stickers, reactions, contacts, invites
from .database import engine, Base
from .config import settings

app = FastAPI(title="Nexus Chat API")

@app.on_event("startup")
async def init_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

app.include_router(auth.router, tags=["auth"])
app.include_router(users.router, prefix="/users", tags=["users"])
app.include_router(chats.router, prefix="/chats", tags=["chats"])
app.include_router(messages.router, prefix="/messages", tags=["messages"])
app.include_router(files.router, prefix="/files", tags=["files"])
app.include_router(calls.router, prefix="/calls", tags=["calls"])
app.include_router(ws.router, prefix="/ws", tags=["websocket"])
app.include_router(prekeys.router, prefix="/prekeys", tags=["prekeys"])
app.include_router(stickers.router, prefix="/stickers", tags=["stickers"])
app.include_router(reactions.router, prefix="/reactions", tags=["reactions"])
app.include_router(contacts.router, prefix="/contacts", tags=["contacts"])
app.include_router(invites.router, prefix="/invites", tags=["invites"])

@app.get("/health")
async def health():
    return {"status": "ok"}