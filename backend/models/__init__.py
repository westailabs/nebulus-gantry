from sqlalchemy import event

from backend.chat_schema import raise_chat_id_high_water
from backend.models.user import User
from backend.models.conversation import Conversation
from backend.models.message import Message
from backend.models.session import Session
from backend.models.collection import Collection
from backend.models.document import Document
from backend.models.document_chunk import DocumentChunk
from backend.models.persona import Persona
from backend.models.audit_event import AuditEvent
from backend.models.instance_setting import InstanceSetting
from backend.models.persona_tool_allowlist import PersonaToolAllowlist
from backend.models.user_preference import UserPreference
from backend.models.chat_id_high_water import ChatIdHighWater
from backend.models.pending_vector_cleanup import PendingVectorCleanup


@event.listens_for(Conversation, "after_insert")
@event.listens_for(Message, "after_insert")
def _record_chat_id(_mapper, connection, target):
    raise_chat_id_high_water(connection, target.__tablename__, int(target.id))


__all__ = [
    "User",
    "Conversation",
    "Message",
    "Session",
    "Collection",
    "Document",
    "DocumentChunk",
    "Persona",
    "AuditEvent",
    "InstanceSetting",
    "PersonaToolAllowlist",
    "UserPreference",
    "ChatIdHighWater",
    "PendingVectorCleanup",
]
