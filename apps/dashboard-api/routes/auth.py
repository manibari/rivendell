"""Dashboard login endpoints."""

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from auth import COOKIE_NAME, SESSION_DAYS, create_token, get_current_user, get_user_by_email, verify_password

router = APIRouter(prefix="/api/auth", tags=["Auth"])


class LoginInput(BaseModel):
    email: str
    password: str


@router.post("/login")
def login(credentials: LoginInput, request: Request, response: Response) -> dict:
    user = get_user_by_email(credentials.email)
    if user is None or not verify_password(credentials.password, user["password_hash"]):
        raise HTTPException(401, "電子郵件或密碼錯誤")
    response.set_cookie(
        COOKIE_NAME, create_token(user), max_age=SESSION_DAYS * 86400,
        httponly=True, secure=request.url.scheme == "https", samesite="lax", path="/",
    )
    return {"email": user["email"], "role": user["role"]}


@router.post("/logout")
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE_NAME, path="/", samesite="lax")
    return {"ok": True}


@router.get("/me")
def me(request: Request) -> dict:
    user = get_current_user(request)
    return {"email": user["email"], "role": user["role"]}
