from datetime import datetime, timezone

from sqlalchemy import case, exists, insert, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession

from backend.chat_schema import raise_chat_id_high_water
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.schemas.utc_datetime import serialize_utc_datetime


class ConversationUnavailable(Exception):
    """The conversation is missing, not owned, or no longer the one this save targeted."""


class SendView:
    """Plain send-path fields. Not an ORM instance, so it cannot refresh by id."""

    def __init__(
        self,
        document_scope: str | None,
        persona_id: int | None,
        messages: list[Message],
    ):
        self.document_scope = document_scope
        self.persona_id = persona_id
        self.messages = messages


class ChatService:
    def __init__(self, db: DBSession):
        self.db = db

    def create_conversation(self, user_id: int, title: str = "New Thread") -> Conversation:
        from backend.services.preference_service import PreferenceService

        default = PreferenceService(self.db).resolve_starting_persona(user_id)
        conversation = Conversation(
            user_id=user_id,
            title=title,
            persona_id=default.id if default is not None else None,
        )
        self.db.add(conversation)
        self.db.flush()
        conv_id = int(conversation.id)
        raise_chat_id_high_water(self.db, "conversations", conv_id)
        self.db.commit()
        owned = self.get_conversation(conv_id, user_id)
        if owned is None:
            raise ConversationUnavailable()
        return owned

    def get_conversations(self, user_id: int) -> list[Conversation]:
        return (
            self.db.query(Conversation)
            .filter(Conversation.user_id == user_id)
            .order_by(Conversation.pinned.desc(), Conversation.updated_at.desc())
            .all()
        )

    def get_conversation(self, conversation_id: int, user_id: int) -> Conversation | None:
        return (
            self.db.query(Conversation)
            .filter(Conversation.id == conversation_id, Conversation.user_id == user_id)
            .first()
        )

    def get_owned_conversation(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> Conversation | None:
        """Return the conversation only when id, owner, and created_at all match."""
        return (
            self.db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                Conversation.created_at == created_at,
            )
            .first()
        )

    def get_owned_messages(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> list[Message] | None:
        """History for that exact conversation, or None if it is gone or reused."""
        view = self.get_send_view(conversation_id, user_id, created_at)
        if view is None:
            return None
        return view.messages

    def get_send_view(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> SendView | None:
        """Scope, persona, and history for that exact conversation.

        Both statements filter id, owner, and created_at. They do not refresh a
        cached conversation by primary key, so a reused id cannot leak another
        user's row.
        """
        owned = _owned_filters(conversation_id, user_id, created_at)
        row = self.db.execute(
            select(Conversation.document_scope, Conversation.persona_id).where(*owned)
        ).one_or_none()
        if row is None:
            return None
        messages = list(
            self.db.scalars(
                select(Message)
                .join(Conversation, Message.conversation_id == Conversation.id)
                .where(*owned)
                .order_by(Message.created_at.asc())
            ).all()
        )
        return SendView(row.document_scope, row.persona_id, messages)

    def owned_conversation_exists(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> bool:
        """True when that id, owner, and created_at still match. Does not load history."""
        row = self.db.execute(
            select(Conversation.id)
            .where(*_owned_filters(conversation_id, user_id, created_at))
            .limit(1)
        ).first()
        return row is not None

    def delete_conversation(self, conversation_id: int, user_id: int) -> bool:
        conversation = self.get_conversation(conversation_id, user_id)
        if not conversation:
            return False
        created_at = conversation.created_at
        owned = _owned_conversation(conversation_id, user_id, created_at)
        self.db.query(Message).filter(
            Message.conversation_id == conversation_id,
            owned,
        ).delete(synchronize_session=False)
        deleted = (
            self.db.query(Conversation)
            .filter(*_owned_filters(conversation_id, user_id, created_at))
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return deleted == 1

    def delete_conversation_if_empty(
        self,
        conversation_id: int,
        user_id: int,
        *,
        title: str,
        pinned: bool,
        persona_id: int | None,
        document_scope: str | None,
        updated_at: datetime,
    ) -> bool:
        """Delete one owned conversation only if it is still empty and untouched.

        The emptiness check and delete run in the same transaction. A conversation
        is untouched when its title, pin, persona, document scope, and updated_at
        still match the snapshot from the attempt that created it.
        """
        conversation = self.get_conversation(conversation_id, user_id)
        if conversation is None or not _snapshot_matches(
            conversation,
            title=title,
            pinned=pinned,
            persona_id=persona_id,
            document_scope=document_scope,
            updated_at=updated_at,
        ):
            return False
        created_at = conversation.created_at
        self._lock_owned_conversation(conversation_id, user_id, created_at)
        has_messages = exists().where(Message.conversation_id == conversation_id)
        deleted = (
            self.db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                Conversation.created_at == created_at,
                Conversation.updated_at == conversation.updated_at,
                Conversation.title == title,
                Conversation.pinned == pinned,
                Conversation.persona_id == persona_id,
                Conversation.document_scope == document_scope,
                ~has_messages,
            )
            .delete(synchronize_session=False)
        )
        if deleted == 1:
            still_live = (
                self.db.query(Conversation.id)
                .filter(Conversation.id == conversation_id)
                .first()
            )
            if still_live is None:
                self.db.query(Message).filter(
                    Message.conversation_id == conversation_id
                ).delete(synchronize_session=False)
        self.db.commit()
        return deleted == 1

    def add_message(
        self,
        conversation_id: int,
        role: str,
        content: str,
        *,
        user_id: int,
        created_at: datetime,
    ) -> Message:
        """Insert a message only if that owned conversation still exists.

        Ownership and created_at are checked in the INSERT itself, at save
        time. A conversation deleted and recreated with the same id does not
        receive the message.
        """
        message_created_at = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            self._lock_owned_conversation(conversation_id, user_id, created_at)
            new_id = self._insert_message_row(
                conversation_id,
                role,
                content,
                user_id,
                created_at,
                message_created_at,
            )
            raise_chat_id_high_water(self.db, "messages", new_id)
            message = self._message_for_owner(
                new_id, conversation_id, user_id, created_at
            )
            if message is None:
                self.db.rollback()
                raise ConversationUnavailable()
            self._touch_owned_conversation(
                conversation_id, user_id, created_at, role, content
            )
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            if is_foreign_key_violation(exc):
                raise ConversationUnavailable() from None
            raise
        owned = self._message_for_owner(
            new_id, conversation_id, user_id, created_at
        )
        if owned is None:
            raise ConversationUnavailable()
        return owned

    def _insert_message_row(
        self,
        conversation_id: int,
        role: str,
        content: str,
        user_id: int,
        created_at: datetime,
        message_created_at: datetime,
    ) -> int:
        """Insert and return the new id.

        PostgreSQL does not populate lastrowid for INSERT ... SELECT, so that
        dialect uses RETURNING. SQLite and MySQL use lastrowid.
        """
        statement = insert(Message).from_select(
            ["conversation_id", "role", "content", "created_at"],
            select(
                literal(conversation_id),
                literal(role),
                literal(content),
                literal(message_created_at),
            ).where(_owned_conversation(conversation_id, user_id, created_at)),
        )
        if _dialect_name(self.db) == "postgresql":
            result = self.db.execute(statement.returning(Message.id))
            row = result.first()
            if row is None or row[0] is None:
                self.db.rollback()
                raise ConversationUnavailable()
            return int(row[0])
        result = self.db.execute(statement)
        if result.rowcount == 0:
            self.db.rollback()
            raise ConversationUnavailable()
        new_id = _inserted_id(result)
        if new_id is None:
            self.db.rollback()
            raise ConversationUnavailable()
        return new_id

    def _message_for_owner(
        self,
        message_id: int,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> Message | None:
        return (
            self.db.query(Message)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .filter(
                Message.id == message_id,
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                Conversation.created_at == created_at,
            )
            .one_or_none()
        )

    def _touch_owned_conversation(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
        role: str,
        content: str,
    ) -> None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        owned = _owned_filters(conversation_id, user_id, created_at)
        updated = 0
        if role == "user":
            titled = self.db.execute(
                update(Conversation)
                .where(*owned, Conversation.title == "New Thread")
                .values(title=_auto_title(content), updated_at=now)
            )
            updated = titled.rowcount or 0
        if updated != 1:
            touched = self.db.execute(
                update(Conversation).where(*owned).values(updated_at=now)
            )
            updated = touched.rowcount or 0
        if updated != 1:
            self.db.rollback()
            raise ConversationUnavailable()

    def _lock_owned_conversation(
        self,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
    ) -> None:
        """Take a row lock on PostgreSQL so concurrent deletes wait."""
        if _dialect_name(self.db) != "postgresql":
            return
        self.db.execute(
            select(Conversation.id)
            .where(*_owned_filters(conversation_id, user_id, created_at))
            .with_for_update()
        )

    def set_message_sources(
        self,
        message_id: int,
        conversation_id: int,
        user_id: int,
        created_at: datetime,
        sources: str,
    ) -> bool:
        """Store citations only on a message row that was written for this conversation."""
        updated = (
            self.db.query(Message)
            .filter(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
                _owned_conversation(conversation_id, user_id, created_at),
            )
            .update({Message.sources: sources}, synchronize_session=False)
        )
        self.db.commit()
        return updated == 1

    def toggle_pin(self, conversation_id: int, user_id: int) -> Conversation | None:
        """Toggle pin in one UPDATE scoped to the owner and created_at."""
        owned = self.get_conversation(conversation_id, user_id)
        if owned is None:
            return None
        created_at = owned.created_at
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        result = self.db.execute(
            update(Conversation)
            .where(*_owned_filters(conversation_id, user_id, created_at))
            .values(
                pinned=case((Conversation.pinned.is_(True), False), else_=True),
                updated_at=now,
            )
        )
        self.db.commit()
        if result.rowcount != 1:
            return None
        return self.get_owned_conversation(conversation_id, user_id, created_at)

    def set_document_scope(
        self,
        conversation_id: int,
        user_id: int,
        document_scope: str | None,
    ) -> Conversation | None:
        """Write document_scope in one UPDATE scoped to owner and created_at."""
        owned = self.get_conversation(conversation_id, user_id)
        if owned is None:
            return None
        created_at = owned.created_at
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        result = self.db.execute(
            update(Conversation)
            .where(*_owned_filters(conversation_id, user_id, created_at))
            .values(document_scope=document_scope, updated_at=now)
        )
        self.db.commit()
        if result.rowcount != 1:
            return None
        return self.get_owned_conversation(conversation_id, user_id, created_at)


def is_foreign_key_violation(exc: BaseException) -> bool:
    """True for a foreign-key IntegrityError, not a unique or check failure."""
    if not isinstance(exc, IntegrityError):
        return False
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "pgcode", None) or getattr(orig, "sqlstate", None)
    if sqlstate == "23503":
        return True
    args = getattr(orig, "args", None)
    if args and args[0] in (1451, 1452):
        return True
    text = str(orig or exc).lower()
    return "foreign key" in text


def _dialect_name(db) -> str:
    return db.get_bind().dialect.name


def _inserted_id(result) -> int | None:
    lastrowid = getattr(result, "lastrowid", None)
    if isinstance(lastrowid, int) and lastrowid > 0:
        return lastrowid
    primary_key = getattr(result, "inserted_primary_key", None)
    if primary_key and primary_key[0] is not None:
        return int(primary_key[0])
    return None


def _owned_filters(conversation_id: int, user_id: int, created_at: datetime):
    return (
        Conversation.id == conversation_id,
        Conversation.user_id == user_id,
        Conversation.created_at == created_at,
    )


def _owned_conversation(conversation_id: int, user_id: int, created_at: datetime):
    return exists().where(*_owned_filters(conversation_id, user_id, created_at))


def _auto_title(content: str) -> str:
    stripped = content.strip()
    title = stripped[:60]
    if len(stripped) > 60:
        title = title.rsplit(" ", 1)[0] + "..."
    return title


def _snapshot_matches(
    conversation: Conversation,
    *,
    title: str,
    pinned: bool,
    persona_id: int | None,
    document_scope: str | None,
    updated_at: datetime,
) -> bool:
    return (
        conversation.title == title
        and bool(conversation.pinned) == pinned
        and conversation.persona_id == persona_id
        and conversation.document_scope == document_scope
        and serialize_utc_datetime(conversation.updated_at)
        == serialize_utc_datetime(updated_at)
    )
