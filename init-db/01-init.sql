-- =====================================================
-- Nexus Chat Database Schema v3.1
-- Авторизация: только Email + OTP код
-- PostgreSQL 15+
-- =====================================================

-- 1. Расширения
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";
CREATE EXTENSION IF NOT EXISTS "btree_gin";

-- 2. Пользовательские типы
CREATE TYPE chat_type AS ENUM ('personal', 'group', 'channel', 'secret');
CREATE TYPE participant_role AS ENUM ('owner', 'admin', 'member');
CREATE TYPE message_status AS ENUM ('sent', 'delivered', 'read', 'failed');
CREATE TYPE file_status AS ENUM ('pending', 'uploaded', 'failed');
CREATE TYPE bot_queue_status AS ENUM ('pending', 'processing', 'done', 'failed');
CREATE TYPE privacy_level AS ENUM ('everyone', 'contacts', 'nobody');

-- =====================================================
-- 3. Таблицы
-- =====================================================

-- 3.1 Пользователи (только email, без телефона и пароля)
CREATE TABLE users (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           VARCHAR(255) NOT NULL UNIQUE,
    username        VARCHAR(32) UNIQUE,
    display_name    VARCHAR(100) NOT NULL DEFAULT 'User',
    avatar_url      TEXT,
    bio             TEXT,
    status          VARCHAR(100) DEFAULT 'Hey, I am using Nexus!',
    is_bot          BOOLEAN NOT NULL DEFAULT FALSE,
    is_verified     BOOLEAN NOT NULL DEFAULT FALSE,
    is_online       BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen_at    TIMESTAMPTZ,
    totp_secret     VARCHAR(255),
    locale          VARCHAR(10) NOT NULL DEFAULT 'ru',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at      TIMESTAMPTZ
);

-- 3.2 OTP коды (вход по email)
CREATE TABLE otp_codes (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email           VARCHAR(255) NOT NULL,
    code_hash       VARCHAR(255) NOT NULL,
    purpose         VARCHAR(30) NOT NULL DEFAULT 'login',
    attempts        SMALLINT NOT NULL DEFAULT 0,
    max_attempts    SMALLINT NOT NULL DEFAULT 5,
    is_used         BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at      TIMESTAMPTZ NOT NULL DEFAULT (now() + INTERVAL '10 minutes'),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    used_at         TIMESTAMPTZ
);

-- 3.3 Сессии / устройства
CREATE TABLE user_sessions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_name     VARCHAR(100),
    device_type     VARCHAR(30),
    push_token      VARCHAR(512),
    ip_address      INET,
    user_agent      TEXT,
    is_current      BOOLEAN NOT NULL DEFAULT FALSE,
    last_active_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at      TIMESTAMPTZ
);

-- 3.4 Чаты
CREATE TABLE chats (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type                    chat_type NOT NULL,
    title                   VARCHAR(255),
    description             TEXT,
    avatar_url              TEXT,
    created_by              UUID NOT NULL REFERENCES users(id),
    is_public               BOOLEAN NOT NULL DEFAULT FALSE,
    is_archived             BOOLEAN NOT NULL DEFAULT FALSE,
    invite_link             VARCHAR(100) UNIQUE,
    members_count           INT NOT NULL DEFAULT 0,
    messages_count          INT NOT NULL DEFAULT 0,
    last_message_id         UUID,
    last_message_at         TIMESTAMPTZ,
    last_message_snippet    TEXT,
    last_message_sender_id  UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at              TIMESTAMPTZ
);

-- 3.5 Участники чатов
CREATE TABLE chat_participants (
    chat_id                 UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id                 UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role                    participant_role NOT NULL DEFAULT 'member',
    joined_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    left_at                 TIMESTAMPTZ,
    last_read_message_id    UUID,
    last_read_at            TIMESTAMPTZ,
    notifications_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    muted_until             TIMESTAMPTZ,
    custom_title            VARCHAR(100),
    unread_count            INT NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

-- 3.6 Сообщения
CREATE TABLE messages (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id                 UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    sender_id               UUID NOT NULL REFERENCES users(id),
    reply_to_message_id     UUID REFERENCES messages(id) ON DELETE SET NULL,
    forward_from_id         UUID REFERENCES messages(id) ON DELETE SET NULL,
    forward_from_chat_id    UUID REFERENCES chats(id) ON DELETE SET NULL,
    text                    TEXT,
    attachments             JSONB NOT NULL DEFAULT '[]',
    status                  message_status NOT NULL DEFAULT 'sent',
    is_pinned               BOOLEAN NOT NULL DEFAULT FALSE,
    is_edited               BOOLEAN NOT NULL DEFAULT FALSE,
    edit_count              SMALLINT NOT NULL DEFAULT 0,
    ttl_seconds             INTEGER,
    expires_at              TIMESTAMPTZ,
    hidden_for              TEXT[] NOT NULL DEFAULT '{}',
    search_vector           tsvector,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at              TIMESTAMPTZ
);

-- 3.7 Прочитанность сообщений
CREATE TABLE message_reads (
    message_id  UUID NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    read_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (message_id, user_id)
);

-- 3.8 Реакции на сообщения
CREATE TABLE message_reactions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id  UUID NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reaction    VARCHAR(50) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT unique_user_message_reaction UNIQUE (message_id, user_id)
);

-- 3.9 Файлы
CREATE TABLE files (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id      UUID REFERENCES messages(id) ON DELETE SET NULL,
    uploaded_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    file_url        TEXT NOT NULL,
    cdn_url         TEXT,
    file_hash       VARCHAR(64),
    file_type       VARCHAR(50),
    mime_type       VARCHAR(100),
    file_size       BIGINT,
    width           INT,
    height          INT,
    duration_sec    INT,
    preview_url     TEXT,
    is_voice        BOOLEAN NOT NULL DEFAULT FALSE,
    status          file_status NOT NULL DEFAULT 'uploaded',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.10 Закреплённые сообщения
CREATE TABLE pinned_messages (
    chat_id     UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id  UUID NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    pinned_by   UUID NOT NULL REFERENCES users(id),
    pinned_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, message_id)
);

-- 3.11 Стикерпаки
CREATE TABLE sticker_packs (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title           VARCHAR(100) NOT NULL,
    author_id       UUID REFERENCES users(id) ON DELETE SET NULL,
    is_official     BOOLEAN NOT NULL DEFAULT FALSE,
    thumbnail_url   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.12 Стикеры
CREATE TABLE stickers (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pack_id     UUID NOT NULL REFERENCES sticker_packs(id) ON DELETE CASCADE,
    emoji       VARCHAR(10),
    image_url   TEXT NOT NULL,
    file_id     UUID REFERENCES files(id) ON DELETE SET NULL,
    sort_order  SMALLINT NOT NULL DEFAULT 0,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.13 Установленные стикерпаки у пользователей
CREATE TABLE user_sticker_packs (
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    pack_id     UUID NOT NULL REFERENCES sticker_packs(id) ON DELETE CASCADE,
    sort_order  SMALLINT NOT NULL DEFAULT 0,
    added_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, pack_id)
);

-- 3.14 Контакты
CREATE TABLE user_contacts (
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    contact_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    local_name      VARCHAR(100),
    is_favourite    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, contact_user_id),
    CONSTRAINT chk_no_self_contact CHECK (user_id != contact_user_id)
);

-- 3.15 Блокировки
CREATE TABLE user_blocked (
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    blocked_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, blocked_user_id),
    CONSTRAINT chk_no_self_block CHECK (user_id != blocked_user_id)
);

-- 3.16 Настройки приватности
CREATE TABLE user_privacy_settings (
    user_id                 UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    last_seen_privacy       privacy_level NOT NULL DEFAULT 'everyone',
    profile_photo_privacy   privacy_level NOT NULL DEFAULT 'everyone',
    bio_privacy             privacy_level NOT NULL DEFAULT 'everyone',
    group_invite_privacy    privacy_level NOT NULL DEFAULT 'everyone',
    read_receipts_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.17 Приглашения в чат
CREATE TABLE chat_invites (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id     UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    created_by  UUID NOT NULL REFERENCES users(id),
    token       VARCHAR(255) NOT NULL UNIQUE,
    expires_at  TIMESTAMPTZ NOT NULL,
    max_uses    INT,
    uses        INT NOT NULL DEFAULT 0,
    is_revoked  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.18 E2EE сессии
CREATE TABLE e2ee_sessions (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id     UUID NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_a_id   UUID NOT NULL REFERENCES users(id),
    user_b_id   UUID NOT NULL REFERENCES users(id),
    session_key TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_e2ee_session UNIQUE (chat_id, user_a_id, user_b_id),
    CONSTRAINT chk_e2ee_different_users CHECK (user_a_id != user_b_id)
);

-- 3.19 Prekeys для E2EE
CREATE TABLE e2ee_prekeys (
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    prekey_id   INT NOT NULL,
    prekey_data TEXT NOT NULL,
    signature   TEXT,
    used        BOOLEAN NOT NULL DEFAULT FALSE,
    used_at     TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, prekey_id)
);

-- 3.20 Боты
CREATE TABLE bots (
    user_id         UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    token_hash      TEXT NOT NULL UNIQUE,
    webhook_url     TEXT,
    webhook_events  TEXT[] NOT NULL DEFAULT '{}',
    commands        JSONB NOT NULL DEFAULT '[]',
    description     TEXT,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3.21 Очередь сообщений для ботов
CREATE TABLE bot_message_queue (
    id              BIGSERIAL PRIMARY KEY,
    bot_id          UUID NOT NULL REFERENCES bots(user_id) ON DELETE CASCADE,
    payload         JSONB NOT NULL,
    status          bot_queue_status NOT NULL DEFAULT 'pending',
    retry_count     SMALLINT NOT NULL DEFAULT 0,
    max_retries     SMALLINT NOT NULL DEFAULT 3,
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at    TIMESTAMPTZ
);

-- 3.22 Аналитика активности
CREATE TABLE user_activity (
    id              BIGSERIAL PRIMARY KEY,
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    activity_type   VARCHAR(50) NOT NULL,
    ip_address      INET,
    extra_data      JSONB NOT NULL DEFAULT '{}',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =====================================================
-- 4. Индексы
-- =====================================================

-- Users
CREATE INDEX idx_users_email         ON users(email);
CREATE INDEX idx_users_username      ON users(username) WHERE username IS NOT NULL;
CREATE INDEX idx_users_active        ON users(id) WHERE deleted_at IS NULL;
CREATE INDEX idx_users_online        ON users(is_online) WHERE is_online = TRUE;
CREATE INDEX idx_users_display_name  ON users USING GIN (display_name gin_trgm_ops);

-- OTP
CREATE INDEX idx_otp_email           ON otp_codes(email, created_at DESC);
CREATE INDEX idx_otp_active          ON otp_codes(email, expires_at) WHERE is_used = FALSE;

-- Sessions
CREATE INDEX idx_sessions_user       ON user_sessions(user_id);
CREATE INDEX idx_sessions_active     ON user_sessions(user_id) WHERE revoked_at IS NULL;
CREATE INDEX idx_sessions_push       ON user_sessions(push_token) WHERE push_token IS NOT NULL;

-- Chats
CREATE INDEX idx_chats_last_msg      ON chats(last_message_at DESC NULLS LAST) WHERE deleted_at IS NULL;
CREATE INDEX idx_chats_created_by    ON chats(created_by);
CREATE INDEX idx_chats_type          ON chats(type);
CREATE INDEX idx_chats_public        ON chats(is_public) WHERE is_public = TRUE;

-- Chat participants
CREATE INDEX idx_participants_user   ON chat_participants(user_id);
CREATE INDEX idx_participants_chat   ON chat_participants(chat_id);
CREATE INDEX idx_participants_active ON chat_participants(user_id, chat_id) WHERE left_at IS NULL;
CREATE INDEX idx_participants_unread ON chat_participants(user_id, unread_count) WHERE unread_count > 0;

-- Messages
CREATE INDEX idx_messages_chat       ON messages(chat_id, created_at DESC) WHERE deleted_at IS NULL;
CREATE INDEX idx_messages_sender     ON messages(sender_id, created_at DESC);
CREATE INDEX idx_messages_reply      ON messages(reply_to_message_id) WHERE reply_to_message_id IS NOT NULL;
CREATE INDEX idx_messages_pinned     ON messages(chat_id) WHERE is_pinned = TRUE;
CREATE INDEX idx_messages_expires    ON messages(expires_at) WHERE expires_at IS NOT NULL;
CREATE INDEX idx_messages_search     ON messages USING GIN (search_vector) WHERE search_vector IS NOT NULL;

-- Message reads & reactions
CREATE INDEX idx_reads_user          ON message_reads(user_id);
CREATE INDEX idx_reads_message       ON message_reads(message_id);
CREATE INDEX idx_reactions_message   ON message_reactions(message_id);
CREATE INDEX idx_reactions_user      ON message_reactions(user_id);

-- Files
CREATE INDEX idx_files_message       ON files(message_id) WHERE message_id IS NOT NULL;
CREATE INDEX idx_files_hash          ON files(file_hash) WHERE file_hash IS NOT NULL;

-- Stickers
CREATE INDEX idx_stickers_pack       ON stickers(pack_id, sort_order);

-- Contacts & Blocked
CREATE INDEX idx_contacts_user       ON user_contacts(user_id);
CREATE INDEX idx_contacts_favourite  ON user_contacts(user_id) WHERE is_favourite = TRUE;
CREATE INDEX idx_blocked_user        ON user_blocked(user_id);

-- Invites
CREATE INDEX idx_invites_chat        ON chat_invites(chat_id);
CREATE INDEX idx_invites_token       ON chat_invites(token);
CREATE INDEX idx_invites_active      ON chat_invites(chat_id) WHERE is_revoked = FALSE;

-- E2EE
CREATE INDEX idx_e2ee_users          ON e2ee_sessions(user_a_id, user_b_id);
CREATE INDEX idx_prekeys_unused      ON e2ee_prekeys(user_id) WHERE used = FALSE;

-- Bots & Queue
CREATE INDEX idx_bots_token          ON bots(token_hash);
CREATE INDEX idx_bot_queue_pending   ON bot_message_queue(bot_id, created_at) WHERE status = 'pending';
CREATE INDEX idx_bot_queue_failed    ON bot_message_queue(status, retry_count) WHERE status = 'failed';

-- Activity
CREATE INDEX idx_activity_user       ON user_activity(user_id, created_at DESC);
CREATE INDEX idx_activity_type       ON user_activity(activity_type, created_at DESC);

-- =====================================================
-- 5. Функции и триггеры
-- =====================================================

-- 5.1 Автообновление updated_at
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_users_updated_at
    BEFORE UPDATE ON users
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER trg_chats_updated_at
    BEFORE UPDATE ON chats
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER trg_messages_updated_at
    BEFORE UPDATE ON messages
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER trg_bots_updated_at
    BEFORE UPDATE ON bots
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER trg_privacy_updated_at
    BEFORE UPDATE ON user_privacy_settings
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- 5.2 Автосоздание настроек приватности при регистрации
CREATE OR REPLACE FUNCTION create_default_privacy_settings()
RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO user_privacy_settings (user_id)
    VALUES (NEW.id)
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_users_create_privacy
    AFTER INSERT ON users
    FOR EACH ROW EXECUTE FUNCTION create_default_privacy_settings();

-- 5.3 Счётчик участников чата
CREATE OR REPLACE FUNCTION update_chat_members_count()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        UPDATE chats SET members_count = members_count + 1 WHERE id = NEW.chat_id;
    ELSIF TG_OP = 'DELETE' THEN
        UPDATE chats SET members_count = GREATEST(members_count - 1, 0) WHERE id = OLD.chat_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_chat_members_count
    AFTER INSERT OR DELETE ON chat_participants
    FOR EACH ROW EXECUTE FUNCTION update_chat_members_count();

-- 5.4 Обновление last_message и счётчика сообщений в чате
CREATE OR REPLACE FUNCTION update_chat_last_message()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.deleted_at IS NULL THEN
        UPDATE chats SET
            messages_count          = messages_count + 1,
            last_message_id         = NEW.id,
            last_message_at         = NEW.created_at,
            last_message_snippet    = LEFT(COALESCE(NEW.text, '[файл]'), 100),
            last_message_sender_id  = NEW.sender_id,
            updated_at              = now()
        WHERE id = NEW.chat_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_chat_last_message
    AFTER INSERT ON messages
    FOR EACH ROW EXECUTE FUNCTION update_chat_last_message();

-- 5.5 Увеличение unread_count у участников
CREATE OR REPLACE FUNCTION increment_unread_count()
RETURNS TRIGGER AS $$
BEGIN
    UPDATE chat_participants
    SET unread_count = unread_count + 1
    WHERE chat_id = NEW.chat_id
      AND user_id != NEW.sender_id
      AND left_at IS NULL;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_increment_unread
    AFTER INSERT ON messages
    FOR EACH ROW EXECUTE FUNCTION increment_unread_count();

-- 5.6 Автозаполнение expires_at при вставке сообщения с TTL
CREATE OR REPLACE FUNCTION set_message_expires_at()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.ttl_seconds IS NOT NULL THEN
        NEW.expires_at = NEW.created_at + (NEW.ttl_seconds || ' seconds')::interval;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_message_expires_at
    BEFORE INSERT ON messages
    FOR EACH ROW EXECUTE FUNCTION set_message_expires_at();

-- 5.7 Автозаполнение search_vector при вставке/обновлении сообщения
CREATE OR REPLACE FUNCTION set_message_search_vector()
RETURNS TRIGGER AS $$
BEGIN
    NEW.search_vector = to_tsvector('russian', COALESCE(NEW.text, ''));
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_message_search_vector
    BEFORE INSERT OR UPDATE OF text ON messages
    FOR EACH ROW EXECUTE FUNCTION set_message_search_vector();

-- 5.8 Очистка старых OTP кодов
CREATE OR REPLACE FUNCTION cleanup_expired_otp()
RETURNS void AS $$
BEGIN
    DELETE FROM otp_codes
    WHERE expires_at < now() - INTERVAL '1 hour'
       OR (is_used = TRUE AND used_at < now() - INTERVAL '1 hour');
END;
$$ LANGUAGE plpgsql;
