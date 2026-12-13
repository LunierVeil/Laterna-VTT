from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .config import DEFAULT_GRID_SIZE
from .db import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200), default="Новая кампания")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Сцена, которую видят игроки. Остальные - заготовки ГМ, игрокам их
    # сервер не отдаёт вовсе. Без FK: сцена и кампания ссылались бы друг
    # на друга, а удаление активной сцены всё равно запрещено в хендлере.
    active_scene_id: Mapped[str | None] = mapped_column(String(36), nullable=True)

    scenes: Mapped[list["Scene"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )
    # Чат общий на кампанию: ГМ в заготовке видит, что пишут игроки, а
    # переключение сцены не стирает историю бросков.
    messages: Mapped[list["Message"]] = relationship(
        back_populates="campaign", cascade="all, delete-orphan"
    )


class InstanceState(Base):
    __tablename__ = "instance_state"
    __table_args__ = (CheckConstraint("id = 1"), CheckConstraint("generation >= 0"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    active_campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="RESTRICT"))
    generation: Mapped[int] = mapped_column(Integer, default=0)


class OwnerSession(Base):
    __tablename__ = "owner_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    csrf_nonce: Mapped[str] = mapped_column(String(64))


class User(Base):
    """Аккаунт внутри кампании. Публичной регистрации нет: игроков
    создаёт ГМ, как в Foundry. Самого ГМ создаёт вход по ключу."""

    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("campaign_id", "name"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # Только argon2-хеш. Открытый пароль не хранится и не логируется.
    password_hash: Mapped[str] = mapped_column(String(200))
    is_gm: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict:
        # Без хеша: этот словарь уходит клиентам.
        return {"id": self.id, "name": self.name, "is_gm": self.is_gm}


class AuthSession(Base):
    """Сессия входа. В cookie лежит случайный токен, здесь - только его
    sha256: утёкшая база не даёт войти чужими сессиями."""

    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    generation: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Invite(Base):
    """Одноразовая ссылка от мастера: завести аккаунт или сменить пароль.

    Пароль придумывает сам игрок - мастер его не знает. Как и у сессий,
    в базе только sha256 кода из ссылки.
    """

    __tablename__ = "invites"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    # null - новый игрок; id - сброс пароля этого игрока.
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Additive compatibility: NULL means the previous one-use invitation.
    reusable: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    paused: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Recoverable player-only bearer link, returned exclusively to authenticated GMs.
    # Login sessions and password-reset tokens remain hash-only.
    token_value: Mapped[str | None] = mapped_column(String(128), nullable=True)

    def to_dict(self) -> dict:
        # Уходит только ГМ. Хеш - просто идентификатор для "отозвать",
        # войти по нему нельзя.
        return {
            "id": self.token_hash,
            "user_id": self.user_id,
            "expires_at": self.expires_at.isoformat(),
            **({"reusable": True, "paused": bool(self.paused), "token": self.token_value} if self.reusable else {}),
        }


class SceneFolder(Base):
    __tablename__ = "scene_folders"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name}


class Scene(Base):
    __tablename__ = "scenes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200), default="Новая сцена")
    # NULL keeps existing scenes in the root; ordering falls back to creation time.
    folder_id: Mapped[str | None] = mapped_column(
        ForeignKey("scene_folders.id", ondelete="SET NULL"), nullable=True
    )
    sort_order: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Для порядка в списке сцен: id случайные, по ним не отсортируешь.
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    width: Mapped[int] = mapped_column(Integer, default=4000)
    height: Mapped[int] = mapped_column(Integer, default=3000)
    grid_size: Mapped[int] = mapped_column(Integer, default=DEFAULT_GRID_SIZE)
    grid_type: Mapped[str] = mapped_column(String(20), default="square")  # square | hex_v | hex_h
    background_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Бой (трекер инициативы): {"round", "current", "entries": [...]}.
    # null - боя нет. Меняется только командами combat.* в handlers.py.
    combat_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Ручной туман: [{id, x, y, w, h}] в пикселях сцены, меняет только ГМ.
    # null - тумана нет. Под туманом игроку не уходят токены и стены.
    fog_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    lighting_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Монотонный счётчик событий сцены. Основа дедупликации на клиенте.
    seq: Mapped[int] = mapped_column(Integer, default=0)

    campaign: Mapped[Campaign] = relationship(back_populates="scenes")
    tokens: Mapped[list["Token"]] = relationship(
        back_populates="scene", cascade="all, delete-orphan"
    )
    walls: Mapped[list["Wall"]] = relationship(
        back_populates="scene", cascade="all, delete-orphan"
    )


class Token(Base):
    __tablename__ = "tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id", ondelete="CASCADE"), index=True)

    name: Mapped[str] = mapped_column(String(200), default="Токен")
    # Координаты - в пикселях сцены, не в клетках. См. docs/ARCHITECTURE.md.
    x: Mapped[float] = mapped_column(Float, default=0.0)
    y: Mapped[float] = mapped_column(Float, default=0.0)
    # Размер в клетках: 1 = обычный, 2 = large и т.д.
    size: Mapped[float] = mapped_column(Float, default=1.0)

    color: Mapped[str] = mapped_column(String(20), default="#c75c5c")
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    layer: Mapped[str] = mapped_column(String(20), default="tokens")  # tokens | gm

    # id пользователя, а не имя: имя можно сменить, и совпадения имён
    # больше ничего не значат. null - общий токен.
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Лист персонажа, которого изображает токен: хиты и КД на токене - из
    # него. Видят их только те, кому виден лист (владелец и ГМ).
    character_id: Mapped[str | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL"), nullable=True
    )
    # Свои хиты экземпляра моба: лист моба - шаблон, пять гоблинов с одного
    # листа ранены по-разному. null - хиты берутся из листа (персонаж игрока).
    # Игрокам не уходят, кроме владельца токена (main.token_for).
    hp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Состояние экземпляра моба (temp_hp, resources, slots) в формате JSON v1.
    # null для PC/непривязанных токенов и существующих записей до первой мутации.
    state_json: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Пока не используется. Понадобится на этапе освещения.
    vision_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    vision_range: Mapped[float] = mapped_column(Float, default=0.0)
    emits_light: Mapped[float] = mapped_column(Float, default=0.0)

    scene: Mapped[Scene] = relationship(back_populates="tokens")

    def to_dict(self) -> dict:
        from .token_state import parse_stored_state

        return {
            "id": self.id,
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "size": self.size,
            "color": self.color,
            "image_url": self.image_url,
            "layer": self.layer,
            "owner_id": self.owner_id,
            "character_id": self.character_id,
            "hp": self.hp,
            "instance_state": parse_stored_state(self.state_json),
            "vision_range": self.vision_range,
            "emits_light": self.emits_light,
        }


class Wall(Base):
    """Стена существует с первого дня, даже пока свет не реализован.

    W3: blocks_movement и blocks_sight независимы у стен и окон.
    У обычных дверей состояние приоритетнее сохранённых флагов.
    Существующие колонки и defaults не меняются; blocks_sound — резерв.
    """

    __tablename__ = "walls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id", ondelete="CASCADE"), index=True)

    x1: Mapped[float] = mapped_column(Float)
    y1: Mapped[float] = mapped_column(Float)
    x2: Mapped[float] = mapped_column(Float)
    y2: Mapped[float] = mapped_column(Float)

    kind: Mapped[str] = mapped_column(String(20), default="wall")
    # wall | door | secret_door | window | invisible
    door_state: Mapped[str] = mapped_column(String(20), default="closed")
    # closed | open | locked

    blocks_movement: Mapped[bool] = mapped_column(Boolean, default=True)
    blocks_sight: Mapped[bool] = mapped_column(Boolean, default=True)
    blocks_sound: Mapped[bool] = mapped_column(Boolean, default=False)

    # Кто поставил (id пользователя). Удалить может он или ГМ; null - общая.
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    scene: Mapped[Scene] = relationship(back_populates="walls")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "x1": self.x1,
            "y1": self.y1,
            "x2": self.x2,
            "y2": self.y2,
            "kind": self.kind,
            "door_state": self.door_state,
            "blocks_movement": self.blocks_movement,
            "blocks_sight": self.blocks_sight,
            "blocks_sound": self.blocks_sound,
            "owner_id": self.owner_id,
        }


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )

    # Имя на момент сообщения - чтобы история читалась и после удаления
    # игрока; author_id - чтобы отличать свои сообщения.
    author: Mapped[str] = mapped_column(String(100))
    author_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    text: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(20), default="text")  # text | roll
    roll_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    campaign: Mapped[Campaign] = relationship(back_populates="messages")

    def to_dict(self) -> dict:
        import json

        return {
            "id": self.id,
            "author": self.author,
            "author_id": self.author_id,
            "text": self.text,
            "kind": self.kind,
            "roll": json.loads(self.roll_json) if self.roll_json else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class Character(Base):
    """Лист персонажа. Сервер не знает правил: data - JSON по схеме листа
    (web/src/sheets), а сервер проверяет только форму данных (sheet_data.py).

    Видят и правят лист владелец и ГМ - больше никто, даже на чтение.
    """

    __tablename__ = "characters"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), default="Персонаж")
    # Какой схемой рисовать data: dnd5e - персонаж, mob - шаблон моба/NPC.
    system: Mapped[str] = mapped_column(String(40), default="dnd5e")
    data_json: Mapped[str] = mapped_column(Text, default="{}")
    # Исходный файл импорта целиком - чтобы переимпортировать, когда адаптер
    # поменяется. null - лист заполняли руками.
    source_format: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict:
        import json

        return {
            "id": self.id,
            "owner_id": self.owner_id,
            "name": self.name,
            "system": self.system,
            "data": json.loads(self.data_json or "{}"),
            "source_format": self.source_format,
        }


def _ts_check(column: str) -> str:
    """Strict SQLite storage check for canonical DATETIME text (mirrors 0004 DDL)."""
    return (
        f"(typeof({column}) = 'text'"
        f" AND strftime('%Y-%m-%d %H:%M:%S', substr({column}, 1, 19), '+0 days') IS NOT NULL"
        f" AND strftime('%Y-%m-%d %H:%M:%S', substr({column}, 1, 19), '+0 days') = substr({column}, 1, 19)"
        f" AND (length({column}) = 19 OR (length({column}) BETWEEN 21 AND 26"
        f" AND substr({column}, 20, 1) = '.' AND substr({column}, 21) NOT GLOB '*[^0-9]*')))"
    )


def _id_check(column: str) -> str:
    return f"(typeof({column}) = 'text' AND length({column}) BETWEEN 1 AND 36)"


class ObjectAcl(Base):
    """Explicit Object ACL (gm_only | all | selected) for protected resources."""

    __tablename__ = "object_acls"
    __table_args__ = (
        UniqueConstraint("campaign_id", "object_kind", "object_id"),
        CheckConstraint("object_kind IN ('character', 'material', 'handout', 'media_asset')"),
        CheckConstraint(f"{_id_check('id')} AND {_id_check('campaign_id')} AND {_id_check('object_id')}"),
        CheckConstraint("mode IN ('gm_only', 'all', 'selected')"),
        CheckConstraint("typeof(revision) = 'integer' AND revision >= 1"),
        CheckConstraint(_ts_check("updated_at")),
        Index("ix_object_acls_campaign_kind_mode", "campaign_id", "object_kind", "mode"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    object_kind: Mapped[str] = mapped_column(String(32))
    object_id: Mapped[str] = mapped_column(String(36))
    mode: Mapped[str] = mapped_column(String(16), default="gm_only")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ObjectAclTarget(Base):
    """Selected recipients for an ObjectAcl with mode='selected'."""

    __tablename__ = "object_acl_targets"
    __table_args__ = (
        CheckConstraint(f"{_id_check('acl_id')} AND {_id_check('campaign_id')} AND {_id_check('user_id')}"),
        Index("ix_object_acl_targets_campaign_user", "campaign_id", "user_id"),
    )

    acl_id: Mapped[str] = mapped_column(ForeignKey("object_acls.id", ondelete="CASCADE"), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class CampaignPermission(Base):
    """Campaign-wide toggles for GM-controllable gameplay permissions (PB-12B2 API)."""

    __tablename__ = "campaign_permissions"
    __table_args__ = (
        CheckConstraint("permission_key IN ('companion.create', 'map.draw', 'map.ping')"),
        CheckConstraint(_id_check("campaign_id")),
        CheckConstraint("typeof(enabled) = 'integer' AND enabled IN (0, 1)"),
        CheckConstraint(_ts_check("updated_at")),
    )

    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), primary_key=True)
    permission_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class UserPermissionOverride(Base):
    """Per-user allow/deny override for GM-controllable gameplay permissions."""

    __tablename__ = "user_permission_overrides"
    __table_args__ = (
        CheckConstraint("permission_key IN ('companion.create', 'map.draw', 'map.ping')"),
        CheckConstraint(f"{_id_check('campaign_id')} AND {_id_check('user_id')}"),
        CheckConstraint("effect IN ('allow', 'deny')"),
        CheckConstraint(_ts_check("updated_at")),
        Index("ix_user_perm_overrides_user", "user_id"),
    )

    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    permission_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    effect: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AccessGrant(Base):
    """Temporary object access, consumable companion grants and trusted entitlements."""

    __tablename__ = "access_grants"
    __table_args__ = (
        UniqueConstraint("campaign_id", "user_id", "consumed_request_key"),
        CheckConstraint("grant_kind IN ('companion_once', 'object_temp', 'class_entitlement')"),
        CheckConstraint("source_type IN ('gm_assigned', 'server_ruleset')"),
        CheckConstraint(
            f"{_id_check('id')} AND {_id_check('campaign_id')} AND {_id_check('user_id')}"
            f" AND (created_by IS NULL OR {_id_check('created_by')})"
        ),
        CheckConstraint("source_ref IS NULL OR (typeof(source_ref) = 'text' AND length(source_ref) BETWEEN 1 AND 120)"),
        CheckConstraint("typeof(can_transfer) = 'integer' AND can_transfer IN (0, 1)"),
        CheckConstraint(
            f"{_ts_check('created_at')}"
            f" AND (expires_at IS NULL OR {_ts_check('expires_at')})"
            f" AND (consumed_at IS NULL OR {_ts_check('consumed_at')})"
            f" AND (revoked_at IS NULL OR {_ts_check('revoked_at')})"
        ),
        CheckConstraint("expires_at IS NULL OR julianday(expires_at) > julianday(created_at)"),
        CheckConstraint("revoked_at IS NULL OR julianday(revoked_at) >= julianday(created_at)"),
        CheckConstraint(
            "(consumed_at IS NULL AND consumed_by_object_id IS NULL AND consumed_request_key IS NULL)"
            " OR ("
            "grant_kind = 'companion_once'"
            " AND consumed_at IS NOT NULL"
            " AND julianday(consumed_at) >= julianday(created_at)"
            " AND consumed_by_object_id IS NOT NULL"
            " AND typeof(consumed_by_object_id) = 'text'"
            " AND length(trim(consumed_by_object_id)) > 0"
            " AND consumed_request_key IS NOT NULL"
            " AND typeof(consumed_request_key) = 'text'"
            " AND length(trim(consumed_request_key)) > 0"
            ")"
        ),
        CheckConstraint(
            "(grant_kind = 'object_temp'"
            " AND target_kind IS NOT NULL"
            " AND target_kind IN ('character', 'material', 'handout', 'media_asset')"
            " AND target_id IS NOT NULL"
            " AND typeof(target_id) = 'text'"
            " AND length(trim(target_id)) > 0"
            " AND expires_at IS NOT NULL"
            " AND can_transfer = 0)"
            " OR (grant_kind = 'companion_once'"
            " AND target_kind IS NULL"
            " AND target_id IS NULL"
            " AND can_transfer = 0)"
            " OR (grant_kind = 'class_entitlement'"
            " AND target_kind IS NULL"
            " AND target_id IS NULL"
            " AND can_transfer = 0"
            " AND source_ref IS NOT NULL"
            " AND length(trim(source_ref)) > 0)"
        ),
        Index("ix_access_grants_campaign_user_kind", "campaign_id", "user_id", "grant_kind"),
        Index("ix_access_grants_campaign_target", "campaign_id", "target_kind", "target_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    campaign_id: Mapped[str] = mapped_column(ForeignKey("campaigns.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    grant_kind: Mapped[str] = mapped_column(String(32))
    target_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    source_type: Mapped[str] = mapped_column(String(32), default="gm_assigned")
    source_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    can_transfer: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_by_object_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    consumed_request_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LightSourceRecord(Base):
    __tablename__ = "light_sources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    scene_id: Mapped[str] = mapped_column(ForeignKey("scenes.id", ondelete="CASCADE"))
    anchor_kind: Mapped[str] = mapped_column(String(10))
    token_id: Mapped[str | None] = mapped_column(ForeignKey("tokens.id", ondelete="CASCADE"), nullable=True)
    x: Mapped[float | None] = mapped_column(Float, nullable=True)
    y: Mapped[float | None] = mapped_column(Float, nullable=True)
    bright_radius: Mapped[float] = mapped_column(Float)
    dim_radius: Mapped[float] = mapped_column(Float)
    enabled: Mapped[bool] = mapped_column(Boolean)
    visibility: Mapped[str] = mapped_column(String(10))
