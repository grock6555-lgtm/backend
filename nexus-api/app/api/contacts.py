from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select
from ..database import get_db
from ..models import User, UserContact
from ..auth import get_current_user
from ..schemas import ContactAddRequest, ContactSyncRequest, ContactSyncResponse
from uuid import UUID

router = APIRouter(prefix="/contacts", tags=["contacts"])


def _contact_response(user: User) -> ContactSyncResponse:
    return ContactSyncResponse(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        username=user.username,
        avatar_url=user.avatar_url,
    )


@router.post("/sync", response_model=list[ContactSyncResponse])
async def sync_contacts(sync_data: ContactSyncRequest,
                        current_user=Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)):
    users_result = await db.execute(
        select(User).where(
            User.id.in_(sync_data.user_ids),
            User.id != current_user.id,
            User.deleted_at.is_(None),
        )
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
    return [_contact_response(u) for u in users]


@router.post("/", response_model=ContactSyncResponse, status_code=201)
async def add_contact(
    contact: ContactAddRequest,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if contact.user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot add yourself")

    user_result = await db.execute(
        select(User).where(User.id == contact.user_id, User.deleted_at.is_(None))
    )
    user = user_result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    existing_result = await db.execute(
        select(UserContact).where(
            UserContact.user_id == current_user.id,
            UserContact.contact_user_id == contact.user_id,
        )
    )
    if existing_result.scalar_one_or_none() is None:
        db.add(UserContact(user_id=current_user.id, contact_user_id=contact.user_id))
        await db.commit()

    return _contact_response(user)

@router.get("/", response_model=list[ContactSyncResponse])
async def get_contacts(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(User).join(UserContact, UserContact.contact_user_id == User.id)
        .where(UserContact.user_id == current_user.id, User.deleted_at.is_(None))
        .order_by(User.display_name.asc(), User.username.asc())
    )
    return [_contact_response(user) for user in result.scalars().all()]


@router.delete("/{contact_user_id}", status_code=204)
async def delete_contact(
    contact_user_id: UUID,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await db.execute(
        delete(UserContact).where(
            UserContact.user_id == current_user.id,
            UserContact.contact_user_id == contact_user_id,
        )
    )
    await db.commit()
    return None
