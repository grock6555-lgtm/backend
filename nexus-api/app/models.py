import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, DateTime, Boolean, Text, ForeignKey, Integer, JSON,
    Enum, Index, UniqueConstraint, BigInteger
)
from sqlalchemy.dialects.postgresql import UUID, TSVECTOR, ARRAY
from sqlalchemy.sql import func
from .database import Base

# ==============================
# 1. Пользователи и сессии
# ==============================

class User(Base):
    __tablename__ = "users"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username = Column(String(32), unique=True, nullable=True)
    display_name = Column(String(100), nullable=False)
    avatar_url = Column(Text, nullable=True)
    bio = Column(Text, nullable=True)
    status = Column(String(50), default="online")
    is_bot = Column(Boolean, default=False)
    is_verified = Column(Boolean, default=False)
    email = Column(String(255), unique=True, nullable=True)
    totp_secret = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_users_username", "username", postgresql_where=username.isnot(None)),
        Index("idx_users_deleted_at", "deleted_at", postgresql_where=deleted_at.is_(None)),
    )

class UserSession(Base):
    __tablename__ = "user_sessions"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    device_name = Column(String(100))
    device_type = Column(String(20))
    push_token = Column(String(255))
    last_active_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("idx_sessions_user", "user_id"),
        Index("idx_sessions_revoked", "revoked_at", postgresql_where=revoked_at.is_(None)),
        UniqueConstraint("user_id", "device_name", name="uq_user_device"),
    )

# ==============================
# 2. Чаты и участники
# ==============================

class Chat(Base):
    __tablename__ = "chats"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    type = Column(Enum("personal", "group", "channel", "secret", name="chat_type"), nullable=False)
    title = Column(String(100))
    description = Column(Text, nullable=True)
    avatar_url = Column(Text)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    read_at = Column(DateTime(timezone=True), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    is_archived = Column(Boolean, default=False, nullable=False)
    # Канальный privacy: публичный канал виден в поиске, частный — только по invite/коду.
    is_public = Column(Boolean, nullable=False, server_default="false", default=False)
    # Если true — вступление по коду создаёт заявку, требующую одобрения админом.
    requires_approval = Column(Boolean, nullable=False, server_default="false", default=False)
    last_message_id = Column(UUID(as_uuid=True))
    last_message_at = Column(DateTime(timezone=True))
    last_message_snippet = Column(Text)
    last_message_sender_id = Column(UUID(as_uuid=True))
    __table_args__ = (
        Index("idx_chats_last_message_at", "last_message_at", postgresql_where=deleted_at.is_(None)),
        Index("idx_chats_created_by", "created_by"),
        Index("idx_chats_public_search", "is_public", "type", postgresql_where=deleted_at.is_(None)),
    )


class ChatJoinRequest(Base):
    """Заявка на вступление в канал, когда у канала включён requires_approval."""
    __tablename__ = "chat_join_requests"
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    invite_code = Column(String(32), nullable=True)
    status = Column(String(16), nullable=False, server_default="pending")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decided_by = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    __table_args__ = (
        Index("idx_join_requests_chat_status", "chat_id", "status"),
    )

class ChatParticipant(Base):
    __tablename__ = "chat_participants"
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role = Column(Enum("owner", "admin", "member", name="participant_role"), default="member")
    joined_at = Column(DateTime(timezone=True), server_default=func.now())
    last_read_message_id = Column(UUID(as_uuid=True))
    unread_count = Column(Integer, server_default="0", nullable=False)
    notifications_enabled = Column(Boolean, default=True)
    custom_title = Column(String(50), nullable=True)
    permissions = Column(JSON, nullable=True)
    # Soft-delete только для текущего пользователя — чат скрыт у него,
    # но остаётся у других участников (Telegram-style "удалить у меня").
    deleted_for_user_at = Column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("idx_chat_participants_chat", "chat_id"),
        Index("idx_chat_participants_user_last_read", "user_id", "last_read_message_id"),
    )

# ==============================
# 3. Сообщения
# ==============================

class Message(Base):
    __tablename__ = "messages"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False)
    sender_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    reply_to_message_id = Column(UUID(as_uuid=True))
    text = Column(Text)
    attachments = Column(JSON)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    read_at = Column(DateTime(timezone=True), nullable=True)
    ttl_seconds = Column(Integer)
    is_edited = Column(Boolean, default=False, nullable=False)
    is_pinned = Column(Boolean, default=False, nullable=False, server_default="false")
    forward_info = Column(JSON, nullable=True)
    # ✅ ARRAY из postgresql-диалекта — обязательно для .any()
    hidden_for = Column(ARRAY(Text), default=[], nullable=False, server_default="{}")
    __table_args__ = (
        Index("idx_messages_chat_id", "chat_id", "created_at"),
        Index("idx_messages_sender_id", "sender_id", "created_at"),
        Index("idx_messages_reply_to", "reply_to_message_id"),
        Index("idx_messages_deleted_at", "deleted_at", postgresql_where=deleted_at.is_(None)),
    )

# ==============================
# 3.1. Заявки на личные сообщения
# ==============================

class MessageRequest(Base):
    __tablename__ = "message_requests"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    from_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    to_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="SET NULL"), nullable=True)
    first_message_text = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, server_default="pending", default="pending")
    report_reason = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    decided_at = Column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("idx_msg_requests_to_status", "to_user_id", "status"),
        Index("idx_msg_requests_from_status", "from_user_id", "status"),
        Index(
            "uq_msg_requests_pending_pair",
            from_user_id,
            to_user_id,
            unique=True,
            postgresql_where=(status == "pending"),
        ),
    )

# ==============================
# 4. Файлы
# ==============================

class File(Base):
    __tablename__ = "files"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id = Column(UUID(as_uuid=True))
    file_url = Column(Text, nullable=False)
    cdn_url = Column(Text)
    file_type = Column(String(50))
    mime_type = Column(String(100))
    file_size = Column(BigInteger)
    width = Column(Integer)
    height = Column(Integer)
    duration_sec = Column(Integer)
    preview_url = Column(Text)
    is_voice = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index("idx_files_message", "message_id"),
        Index("idx_files_cdn", "cdn_url"),
    )

# ==============================
# 5. Стикеры
# ==============================

class StickerPack(Base):
    __tablename__ = "sticker_packs"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    title = Column(String(100), nullable=False)
    author_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    is_official = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("idx_sticker_packs_author", "author_id"),)

class Sticker(Base):
    __tablename__ = "stickers"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    pack_id = Column(UUID(as_uuid=True), ForeignKey("sticker_packs.id", ondelete="CASCADE"), nullable=False)
    emoji = Column(String(10))
    image_url = Column(Text, nullable=False)
    file_id = Column(UUID(as_uuid=True), ForeignKey("files.id", ondelete="CASCADE"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("idx_stickers_pack", "pack_id"),)

# ==============================
# 6. Реакции
# ==============================

class MessageReaction(Base):
    __tablename__ = "message_reactions"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    message_id = Column(UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    reaction = Column(String(50), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="unique_user_message_reaction"),
        Index("idx_reactions_message", "message_id"),
        Index("idx_reactions_user", "user_id"),
    )

# ==============================
# 7. Приглашения
# ==============================

class ChatInvite(Base):
    __tablename__ = "chat_invites"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    token = Column(String(255), unique=True, nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    max_uses = Column(Integer, default=1)
    uses = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    __table_args__ = (
        Index("idx_invites_token", "token"),
        Index("idx_invites_chat", "chat_id"),
    )

# ==============================
# 8. Контакты
# ==============================

class UserContact(Base):
    __tablename__ = "user_contacts"
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    contact_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    local_name = Column(String(100))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index("idx_contacts_user", "user_id"),
        Index("idx_contacts_contact", "contact_user_id"),
    )

# ==============================
# 9. Блокировки
# ==============================

class UserBlocked(Base):
    __tablename__ = "user_blocked"
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    blocked_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

# ==============================
# 10. Настройки приватности
# ==============================

class UserPrivacySettings(Base):
    __tablename__ = "user_privacy_settings"
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_seen_privacy = Column(String(20), default="everyone")
    profile_photo_privacy = Column(String(20), default="everyone")
    bio_privacy = Column(String(20), default="everyone")
    group_invite_privacy = Column(String(20), default="everyone")
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

# ==============================
# 11. E2EE
# ==============================

class E2EESession(Base):
    __tablename__ = "e2ee_sessions"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    chat_id = Column(UUID(as_uuid=True), ForeignKey("chats.id", ondelete="CASCADE"), nullable=False)
    user_a_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    user_b_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    session_key = Column(Text)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        UniqueConstraint("chat_id", "user_a_id", "user_b_id", name="uq_e2ee_session"),
        Index("idx_e2ee_users", "user_a_id", "user_b_id"),
    )

class E2EEPrekey(Base):
    __tablename__ = "e2ee_prekeys"
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    prekey_id = Column(Integer, primary_key=True)
    prekey_data = Column(Text, nullable=False)
    signature = Column(Text, nullable=True)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

# ==============================
# 12. Боты
# ==============================

class Bot(Base):
    __tablename__ = "bots"
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    token_hash = Column(Text, nullable=False)
    webhook_url = Column(Text)
    # ✅ ARRAY из postgresql-диалекта
    webhook_events = Column(ARRAY(Text))
    commands = Column(JSON)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

class BotMessageQueue(Base):
    __tablename__ = "bot_message_queue"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    bot_id = Column(UUID(as_uuid=True), ForeignKey("bots.user_id", ondelete="CASCADE"), nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String(20), default="pending")
    retry_count = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    processed_at = Column(DateTime(timezone=True))
    __table_args__ = (
        Index("idx_bot_queue_status", "status", "created_at",
              postgresql_where=status == "pending"),
    )

# ==============================
# 13. Аналитика
# ==============================

class UserActivity(Base):
    __tablename__ = "user_activity"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    activity_type = Column(String(50))
    extra_data = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (
        Index("idx_activity_user", "user_id"),
        Index("idx_activity_type", "activity_type"),
    )
