from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from ..database import get_db
from ..models import User, UserContact
from ..auth import get_current_user
from ..schemas import ContactSyncRequest, ContactSyncResponse
from uuid import UUID

router = APIRouter(prefix="/contacts", tags=["contacts"])

@router.post("/sync", response_model=list[ContactSyncResponse])
async def sync_contacts(sync_data: ContactSyncRequest,
                        current_user=Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)):
    users_result = await db.execute(
        select(User).where(User.id.in_(sync_data.user_ids), User.deleted_at.is_(None))
    )
    users = users_result.scalars().all()

    existing_result = await db.execute(
        select(UserContact.contact_user_id).where(
            UserContact.user_id == current_user.id,
            UserContact.contact_user_id.in_([u.id for u in users]),
        )
    )
    existing_ids = set(existing_result.scalars().all())

    for user in users:
        if user.id not in existing_ids:
            db.add(UserContact(user_id=current_user.id, contact_user_id=user.id))
    await db.commit()
    return [ContactSyncResponse(
        id=u.id,
        email=u.email,
        display_name=u.display_name,
        username=u.username
    ) for u in users]

@router.get("/", response_model=list[ContactSyncResponse])
async def get_contacts(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(User).join(UserContact, UserContact.contact_user_id == User.id)
        .where(UserContact.user_id == current_user.id)
    )
    return result.scalars().all()
