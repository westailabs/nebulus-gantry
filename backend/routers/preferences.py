"""Per-user preference endpoints."""
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from backend.dependencies import get_db
from backend.routers.auth import get_current_user
from backend.schemas.preferences import UserPreferencesData, UserPreferencesUpdate
from backend.services.preference_service import PreferenceService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/preferences", tags=["preferences"])


def get_preference_service(db: DBSession = Depends(get_db)) -> PreferenceService:
    return PreferenceService(db)


@router.get("", response_model=UserPreferencesData)
def get_preferences(
    user=Depends(get_current_user),
    service: PreferenceService = Depends(get_preference_service),
):
    """Return the current user's preferences."""
    return service.get_preferences(user.id)


@router.patch("", response_model=UserPreferencesData)
def update_preferences(
    data: UserPreferencesUpdate,
    user=Depends(get_current_user),
    service: PreferenceService = Depends(get_preference_service),
):
    """Update the current user's preferences."""
    try:
        return service.update_preferences(user.id, data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
