"""
Модели для admin-panel. Только то, что админу нужно читать/писать.

Полные модели (relationships, индексы, констрейнты) живут в nexus-api;
здесь — минимальный subset, чтобы admin-panel был отдельным сервисом
без shared-кода.

`admins` и `admin_audit_log` — наши, остальное только читаем/обновляем
(soft-delete через deleted_at).
"""
import uuid

from sqlalchemy import (
    Column, String, DateTime, Boolean, Text, ForeignKey, Integer, JSON,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from .db import Base


# ─────────────────────────────────────────────────────────────────
# Admin accounts — отдельная таблица, не путать с users.
# ─────────────────────────────────────────────────────────────────
class Admin(Base):
    __tablename__ = "admins"
    id                 = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username           = Column(String(50), unique=True, nullable=False)
    password_hash      = Column(String(255), nullable=False)  # bcrypt
    display_name       = Column(String(100), nullable=False)
    is_active          = Column(Boolean, nullable=False, default=True)
    # 2FA
    totp_secret        = Column(String(64), nullable=True)   # base32
    totp_confirmed     = Column(Boolean, nullable=False, default=False)
    # Брутфорс-защита
    failed_login_count = Column(Integer, nullable=False, default=0)
    locked_until       = Column(DateTime(timezone=True), nullable=True)
    last_login_ip      = Column(String(45), nullable=True)
    last_login_at      = Column(DateTime(timezone=True), nullable=True)
    created_at         = Column(DateTime(timezone=True), server_default=func.now())


# ─────────────────────────────────────────────────────────────────
# Audit log — кто из админов что сделал. Только append.
# ─────────────────────────────────────────────────────────────────
class AdminAuditLog(Base):
    __tablename__ = "admin_audit_log"
    id           = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    admin_id     = Column(UUID(as_uuid=True), ForeignKey("admins.id"), nullable=False)
    action       = Column(String(50), nullable=False)
    target_type  = Column(String(20), nullable=True)
    target_id    = Column(String(64), nullable=True)
    extra        = Column(JSON, nullable=True)
    ip_address   = Column(String(45), nullable=True)
    created_at   = Column(DateTime(timezone=True), server_default=func.now())


# ─────────────────────────────────────────────────────────────────
# Read references на существующие таблицы. Минимальный набор
# колонок, который реально используется в шаблонах/запросах.
# ─────────────────────────────────────────────────────────────────
class User(Base):
    __tablename__ = "users"
    id            = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email         = Column(String(255))
    username      = Column(String(32))
    display_name  = Column(String(100))
    avatar_url    = Column(Text)
    bio           = Column(Text)
    status        = Column(String(100))
    is_bot        = Column(Boolean)
    is_verified   = Column(Boolean)
    is_online     = Column(Boolean)
    last_seen_at  = Column(DateTime(timezone=True))
    locale        = Column(String(10))
    created_at    = Column(DateTime(timezone=True))
    deleted_at    = Column(DateTime(timezone=True))


class UserSession(Base):
    __tablename__ = "user_sessions"
    id              = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id         = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    device_name     = Column(String(100))
    device_type     = Column(String(30))
    push_token      = Column(String(512))
    ip_address      = Column(String(45))
    user_agent      = Column(Text)
    is_current      = Column(Boolean)
    last_active_at  = Column(DateTime(timezone=True))
    created_at      = Column(DateTime(timezone=True))
    revoked_at      = Column(DateTime(timezone=True))


class Chat(Base):
    __tablename__ = "chats"
    id                   = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    type                 = Column(String(20))
    title                = Column(String(255))
    description          = Column(Text)
    avatar_url           = Column(Text)
    created_by           = Column(UUID(as_uuid=True))
    members_count        = Column(Integer)
    last_message_at      = Column(DateTime(timezone=True))
    last_message_snippet = Column(Text)
    created_at           = Column(DateTime(timezone=True))
    deleted_at           = Column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    id          = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    chat_id     = Column(UUID(as_uuid=True), ForeignKey("chats.id"))
    sender_id   = Column(UUID(as_uuid=True), ForeignKey("users.id"))
    text        = Column(Text)
    attachments = Column(JSON)
    is_edited   = Column(Boolean)
    created_at  = Column(DateTime(timezone=True))
    deleted_at  = Column(DateTime(timezone=True))


class ChatParticipant(Base):
    __tablename__ = "chat_participants"
    chat_id    = Column(UUID(as_uuid=True), ForeignKey("chats.id"), primary_key=True)
    user_id    = Column(UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True)
    role       = Column(String(20))
    joined_at  = Column(DateTime(timezone=True))
