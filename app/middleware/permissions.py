from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.middleware.authentication import extract_authenticated_email
from app.models.enums import UserRole
from app.models.user import User


def get_authenticated_email(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> str:
    return extract_authenticated_email(request, settings)


def get_current_user(
    email: str = Depends(get_authenticated_email),
    db: Session = Depends(get_db),
) -> User:
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Utente autenticato non censito nell'organizzazione. Contattare un amministratore.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account utente disattivato. Operazione non consentita.",
        )
    return user


def require_admin(current_user: User = Depends(get_current_user)) -> User:
    if current_user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permessi amministratore richiesti per questa operazione.",
        )
    return current_user
