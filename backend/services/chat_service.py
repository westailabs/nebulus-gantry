from datetime import datetime

from sqlalchemy import exists
from sqlalchemy.orm import Session as DBSession

from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.schemas.utc_datetime import serialize_utc_datetime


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
        self.db.commit()
        self.db.refresh(conversation)
        return conversation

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

    def delete_conversation(self, conversation_id: int, user_id: int) -> bool:
        conversation = self.get_conversation(conversation_id, user_id)
        if not conversation:
            return False
        self.db.delete(conversation)
        self.db.commit()
        return True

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
        has_messages = exists().where(Message.conversation_id == conversation_id)
        deleted = (
            self.db.query(Conversation)
            .filter(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
                Conversation.updated_at == conversation.updated_at,
                Conversation.title == title,
                Conversation.pinned == pinned,
                Conversation.persona_id == persona_id,
                Conversation.document_scope == document_scope,
                ~has_messages,
            )
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return deleted == 1

    def update_title(self, conversation_id: int, title: str) -> None:
        conversation = self.db.query(Conversation).filter(
            Conversation.id == conversation_id
        ).first()
        if conversation:
            conversation.title = title
            self.db.commit()

    def add_message(self, conversation_id: int, role: str, content: str) -> Message:
        message = Message(conversation_id=conversation_id, role=role, content=content)
        self.db.add(message)

        # Update conversation's updated_at and auto-title on first user message
        conversation = self.db.query(Conversation).filter(Conversation.id == conversation_id).first()
        if conversation:
            from datetime import datetime, timezone
            # Use naive UTC datetime for SQLite compatibility
            conversation.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

            if role == "user" and conversation.title == "New Thread":
                title = content.strip()[:60]
                if len(content.strip()) > 60:
                    title = title.rsplit(" ", 1)[0] + "..."
                conversation.title = title

        self.db.commit()
        self.db.refresh(message)
        return message

    def get_messages(self, conversation_id: int) -> list[Message]:
        return (
            self.db.query(Message)
            .filter(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc())
            .all()
        )

    def toggle_pin(self, conversation_id: int, user_id: int) -> Conversation | None:
        """Toggle the pinned status of a conversation."""
        conv = self.get_conversation(conversation_id, user_id)
        if conv:
            conv.pinned = not conv.pinned
            self.db.commit()
            self.db.refresh(conv)
        return conv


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
