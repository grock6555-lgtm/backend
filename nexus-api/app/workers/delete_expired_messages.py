import asyncio
from sqlalchemy import delete, text
from app.database import AsyncSessionLocal
from app.models import Message

async def delete_expired_messages():
    while True:
        async with AsyncSessionLocal() as db:
            stmt = delete(Message).where(
                Message.ttl_seconds.is_not(None),
                text("created_at + (ttl_seconds || ' seconds')::interval < now()")
            )
            result = await db.execute(stmt)
            await db.commit()
            if result.rowcount:
                print(f"Deleted {result.rowcount} expired messages")
        await asyncio.sleep(60)

if __name__ == "__main__":
    asyncio.run(delete_expired_messages())