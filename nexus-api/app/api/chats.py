from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from ..database import get_db
from ..models import Chat, ChatParticipant, User
from ..schemas import ChatCreate, ChatResponse, UserResponse
from ..auth import get_current_user
from uuid import UUID

router = APIRouter(prefix="/chats", tags=["chats"])

@router.post("/", response_model=ChatResponse)
async def create_chat(chat_data: ChatCreate, current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # Создаём чат
    new_chat = Chat(
        type=chat_data.type,
        title=chat_data.title,
        created_by=current_user.id
    )
    db.add(new_chat)
    await db.flush()
    
    # Добавляем участников (включая текущего)
    participants = set(chat_data.participant_ids) | {current_user.id}
    for uid in participants:
        participant = ChatParticipant(chat_id=new_chat.id, user_id=uid)
        db.add(participant)
    await db.commit()
    await db.refresh(new_chat)
    
    # Загружаем участников для ответа
    result = await db.execute(
        select(User).join(ChatParticipant).where(ChatParticipant.chat_id == new_chat.id)
    )
    participants_users = result.scalars().all()
    
    # Формируем ответ, используя from_attributes=True
    response = ChatResponse(
        id=new_chat.id,
        type=new_chat.type,
        title=new_chat.title,
        avatar_url=new_chat.avatar_url,
        created_by=new_chat.created_by,
        created_at=new_chat.created_at,
        participants=[UserResponse.model_validate(u, from_attributes=True) for u in participants_users]
    )
    return response

@router.get("/", response_model=list[ChatResponse])
async def get_my_chats(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # Получаем чаты, в которых участвует пользователь
    result = await db.execute(
        select(Chat).join(ChatParticipant).where(ChatParticipant.user_id == current_user.id, Chat.deleted_at.is_(None))
    )
    chats = result.scalars().all()
    
    # Для каждого чата подгружаем участников и формируем ответ
    response_list = []
    for chat in chats:
        part_result = await db.execute(
            select(User).join(ChatParticipant).where(ChatParticipant.chat_id == chat.id)
        )
        participants = part_result.scalars().all()
        response_list.append(
            ChatResponse(
                id=chat.id,
                type=chat.type,
                title=chat.title,
                avatar_url=chat.avatar_url,
                created_by=chat.created_by,
                created_at=chat.created_at,
                participants=[UserResponse.model_validate(u, from_attributes=True) for u in participants]
            )
        )
    return response_list