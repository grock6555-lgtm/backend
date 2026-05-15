from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from uuid import UUID
from datetime import datetime

# ========== User ==========
class UserResponse(BaseModel):
    id: UUID
    email: Optional[str] = None
    username: Optional[str] = None
    display_name: str
    avatar_url: Optional[str] = None
    bio: Optional[str] = None
    status: str = "Hey, I'm using Nexus"
    created_at: Optional[datetime] = None
    is_online: Optional[bool] = False

    class Config:
        from_attributes = True

class UserUpdate(BaseModel):
    display_name: Optional[str] = Field(None, max_length=100)
    username: Optional[str] = Field(None, min_length=4, max_length=20, pattern=r'^[a-zA-Z0-9_]+$')
    bio: Optional[str] = Field(None, max_length=500)
    avatar_url: Optional[str] = None
    status: Optional[str] = Field(None, max_length=50)

class TOTPEnableRequest(BaseModel):
    user_id: UUID
    secret: str
    code: str

class TOTPGenerateResponse(BaseModel):
    secret: str
    provisioning_uri: str

# ========== Chat ==========
class ChatCreate(BaseModel):
    type: str
    title: Optional[str] = None
    description: Optional[str] = None
    participant_ids: List[UUID] = []
    is_public: bool = False
    requires_approval: bool = False

class ChatResponse(BaseModel):
    id: UUID
    type: str
    title: Optional[str] = None
    avatar_url: Optional[str] = None
    created_by: UUID
    created_at: datetime
    participants: List[UserResponse]

# ========== Message ==========
class MessageSend(BaseModel):
    chat_id: UUID
    text: Optional[str] = None
    attachments: Optional[List[Dict]] = None
    reply_to: Optional[UUID] = None
    ttl_seconds: Optional[int] = None
    is_voice: bool = False

class SenderInfo(BaseModel):
    id: UUID
    username: Optional[str] = None
    display_name: str
    avatar_url: Optional[str] = None

    class Config:
        from_attributes = True

class ReplyInfo(BaseModel):
    id: str
    text: Optional[str] = None
    sender_display_name: Optional[str] = None

class MessageResponse(BaseModel):
    id: str
    chat_id: str
    sender_id: str
    sender: Optional[SenderInfo] = None
    is_mine: bool = False
    text: Optional[str] = None
    attachments: Optional[List[Dict]] = []
    reply_to_message_id: Optional[str] = None
    reply_to: Optional[ReplyInfo] = None
    created_at: str
    updated_at: Optional[str] = None
    is_edited: bool = False
    is_pinned: bool = False
    is_forwarded: bool = False
    forward: Optional[Dict[str, Any]] = None
    ttl_seconds: Optional[int] = None

    class Config:
        from_attributes = True

# ========== File ==========
class FileUploadResponse(BaseModel):
    file_id: UUID
    upload_url: str
    file_url: str

# ========== Prekey ==========
class PrekeyPublish(BaseModel):
    prekey_id: int
    prekey_data: str
    signature: Optional[str] = None

class PrekeyResponse(BaseModel):
    user_id: UUID
    prekey_id: int
    prekey_data: str
    signature: Optional[str] = None

    class Config:
        from_attributes = True

# ========== Contact ==========
class ContactSyncRequest(BaseModel):
    user_ids: List[UUID]

class ContactAddRequest(BaseModel):
    user_id: UUID

class ContactSyncResponse(BaseModel):
    id: UUID
    email: Optional[str] = None
    display_name: Optional[str] = None
    username: Optional[str] = None
    avatar_url: Optional[str] = None

# ========== Invite ==========
class InviteCreateResponse(BaseModel):
    token: str
    link: str
    expires_at: datetime

# ========== Reaction ==========
class ReactionCreate(BaseModel):
    reaction: str

# ========== Sticker ==========
class StickerPackResponse(BaseModel):
    id: UUID
    title: str
    author_id: Optional[UUID] = None
    is_official: bool

class StickerResponse(BaseModel):
    id: UUID
    pack_id: UUID
    emoji: Optional[str] = None
    image_url: str

# ========== Call ==========
class CallStartRequest(BaseModel):
    to_user_id: UUID
    call_type: str = "video"

class CallResponse(BaseModel):
    call_id: UUID
    from_user: UUID
    to_user: UUID
    status: str
    started_at: datetime

class JoinLinkRequest(BaseModel):
    token: str
