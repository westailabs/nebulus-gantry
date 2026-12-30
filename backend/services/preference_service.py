"""Load, validate, and persist per-user preferences."""
import json
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session as DBSession

from backend.models.persona import Persona
from backend.models.user_preference import UserPreference
from backend.schemas.preferences import UserPreferencesData, UserPreferencesUpdate
from backend.services.persona_service import PersonaService

logger = logging.getLogger(__name__)


class PreferenceService:
    """Service for per-user settings stored as a JSON document."""

    def __init__(self, db: DBSession):
        self.db = db
        self.personas = PersonaService(db)

    def get_preferences(self, user_id: int) -> UserPreferencesData:
        """Return sanitized preferences for a user.

        A stored default persona that was deleted or is no longer visible is
        treated as unset so callers fall back to the system default.
        """
        data = self._read_data(user_id)
        persona_id = data.default_persona_id
        if persona_id is not None and self.personas.get_persona(persona_id, user_id) is None:
            data = data.model_copy(update={"default_persona_id": None})
        return data

    def update_preferences(
        self, user_id: int, update: UserPreferencesUpdate
    ) -> UserPreferencesData:
        """Apply a partial preference update after validating persona access.

        Raises:
            ValueError: If ``default_persona_id`` is set to a persona the user
                cannot use.
        """
        raw = self._read_raw(user_id)
        changes = update.model_dump(exclude_unset=True)
        if "default_persona_id" in changes:
            persona_id = changes["default_persona_id"]
            if persona_id is not None:
                persona = self.personas.get_persona(persona_id, user_id)
                if persona is None:
                    raise ValueError("Persona not found or not available")
            raw["default_persona_id"] = persona_id
        if "theme" in changes:
            raw["theme"] = changes["theme"]

        self._write_raw(user_id, raw)
        return self.get_preferences(user_id)

    def resolve_starting_persona(self, user_id: int) -> Persona | None:
        """Persona for a new conversation: user default, else system default."""
        prefs = self.get_preferences(user_id)
        if prefs.default_persona_id is not None:
            persona = self.personas.get_persona(prefs.default_persona_id, user_id)
            if persona is not None:
                return persona
        return self.personas.get_default_system_persona()

    def _row(self, user_id: int) -> UserPreference | None:
        return (
            self.db.query(UserPreference)
            .filter(UserPreference.user_id == user_id)
            .first()
        )

    def _read_raw(self, user_id: int) -> dict:
        row = self._row(user_id)
        if row is None or not row.settings:
            return {}
        try:
            parsed = json.loads(row.settings)
        except json.JSONDecodeError:
            logger.warning("Invalid preferences JSON for user %s", user_id)
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _read_data(self, user_id: int) -> UserPreferencesData:
        raw = self._read_raw(user_id)
        known = {
            key: raw[key]
            for key in UserPreferencesData.model_fields
            if key in raw
        }
        try:
            return UserPreferencesData.model_validate(known)
        except Exception:
            logger.warning("Invalid preference values for user %s", user_id)
            known.pop("theme", None)
            try:
                return UserPreferencesData.model_validate(known)
            except Exception:
                return UserPreferencesData()

    def _write_raw(self, user_id: int, raw: dict) -> None:
        payload = json.dumps(raw)
        row = self._row(user_id)
        now = datetime.now(timezone.utc)
        if row is None:
            row = UserPreference(user_id=user_id, settings=payload, updated_at=now)
            self.db.add(row)
        else:
            row.settings = payload
            row.updated_at = now
        self.db.commit()
