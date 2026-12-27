from sqlalchemy.orm import Session as DBSession

from backend.models.conversation import Conversation
from backend.models.message import Message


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
