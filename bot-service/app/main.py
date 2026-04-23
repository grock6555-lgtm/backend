from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.api import endpoints
from app.redis_listener import listen_to_redis
import asyncio

@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(listen_to_redis())
    yield
    task.cancel()

app = FastAPI(title="Nexus Chat Bot Service", lifespan=lifespan)
app.include_router(endpoints.router)
