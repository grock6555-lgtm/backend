from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from uuid import UUID
from ..database import get_db
from ..models import Message, MessageReaction
from ..auth import get_current_user
from pydantic import BaseModel

router = APIRouter(prefix="/reactions", tags=["reactions"])

class ReactionCreate(BaseModel):
    reaction: str

@router.post("/{message_id}")
async def add_reaction(
    message_id: UUID,
    reaction_data: ReactionCreate,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    msg_result = await db.execute(select(Message).where(Message.id == message_id))
    msg = msg_result.scalar_one_or_none()
    if not msg:
        raise HTTPException(404, "Message not found")
    await db.execute(delete(MessageReaction).where(
        MessageReaction.message_id == message_id,
        MessageReaction.user_id == current_user.id
    ))
    reaction = MessageReaction(
        message_id=message_id,
        user_id=current_user.id,
        reaction=reaction_data.reaction
    )
    db.add(reaction)
    await db.commit()
    return {"status": "added"}

@router.delete("/{message_id}")
async def remove_reaction(
    message_id: UUID,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await db.execute(delete(MessageReaction).where(
        MessageReaction.message_id == message_id,
        MessageReaction.user_id == current_user.id
    ))
    await db.commit()
    return {"status": "removed"}