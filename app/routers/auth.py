from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, EmailStr

from app.config import get_settings
from app.middleware.permissions import get_current_user
from app.models.user import User
from app.schemas.common import UserOut

router = APIRouter(prefix="/api", tags=["auth"])


class DevSwitchUserIn(BaseModel):
    email: EmailStr


@router.get("/me", response_model=UserOut)
def get_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@router.post("/dev/switch-user")
def dev_switch_user(payload: DevSwitchUserIn) -> JSONResponse:
    if not get_settings().is_dev:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Non disponibile")
    email = str(payload.email).strip().lower()
    resp = JSONResponse(status_code=status.HTTP_200_OK, content={"email": email})
    resp.set_cookie(
        key="DEV_MOCK_EMAIL",
        value=email,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return resp
