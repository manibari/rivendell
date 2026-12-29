"""Dashboard login endpoints."""

import sqlite3

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

import login_state
from auth import (
    COOKIE_NAME, SESSION_DAYS, UNAVAILABLE, create_token, get_current_user,
    get_user_by_email, origin_allowed, request_token, verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["Auth"])


class LoginInput(BaseModel):
    email: str
    password: str


@router.post("/login")
def login(credentials: LoginInput, request: Request, response: Response) -> dict:
    try:
        user = get_user_by_email(credentials.email)
    except (sqlite3.Error, OSError):
        raise HTTPException(503, UNAVAILABLE) from None
    if user is None or not verify_password(credentials.password, user["password_hash"]):
        raise HTTPException(401, "電子郵件或密碼錯誤")
    response.set_cookie(
        COOKIE_NAME, create_token(user), max_age=SESSION_DAYS * 86400,
        httponly=True, secure=request.url.scheme == "https", samesite="lax", path="/",
    )
    return {"email": user["email"], "role": user["role"]}


@router.post("/logout")
def logout(request: Request, response: Response) -> dict:
    if not origin_allowed(request):
        raise HTTPException(403, "不允許此來源登出")
    state = login_state.check(request_token(request))
    if state.unavailable:
        raise HTTPException(503, UNAVAILABLE)
    if state.user:
        try:
            login_state.end_login(state)
        except (sqlite3.Error, OSError):
            raise HTTPException(503, "暫時無法登出，請稍後再試") from None
    response.delete_cookie(COOKIE_NAME, path="/", samesite="lax")
    return {"ok": True}


@router.get("/me")
def me(request: Request) -> dict:
    user = get_current_user(request)
    return {"email": user["email"], "role": user["role"]}
