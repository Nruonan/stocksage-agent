"""
智能股票分析助手 — 登录注册 API
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies.auth import get_current_user
from app.models.database import get_db_session
from app.models.user import User
from app.services import auth_service
from app.utils.response import error_response, success_response


router = APIRouter(prefix="/auth", tags=["用户认证"])


class AuthRequest(BaseModel):
    """登录/注册请求体。"""

    username: str = Field(..., min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_]+$")
    password: str = Field(..., min_length=6, max_length=128)


def _auth_payload(user: User) -> dict:
    token = auth_service.create_access_token(user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in_minutes": settings.JWT_EXPIRE_MINUTES,
        "user": user.to_public_dict(),
    }


@router.post("/register")
async def register(body: AuthRequest, db: AsyncSession = Depends(get_db_session)):
    """注册新用户并返回登录 token。"""
    username = auth_service.normalize_username(body.username)
    existing = await auth_service.get_user_by_username(db, username)
    if existing is not None:
        return error_response(code=409, message="用户名已存在")

    try:
        user = await auth_service.create_user(db, username, body.password)
    except IntegrityError:
        await db.rollback()
        return error_response(code=409, message="用户名已存在")

    return success_response(data=_auth_payload(user), message="注册成功")


@router.post("/login")
async def login(body: AuthRequest, db: AsyncSession = Depends(get_db_session)):
    """用户名密码登录。"""
    user = await auth_service.authenticate_user(db, body.username, body.password)
    if user is None:
        return error_response(code=401, message="用户名或密码错误")
    return success_response(data=_auth_payload(user), message="登录成功")


@router.get("/me")
async def me(current_user: User = Depends(get_current_user)):
    """获取当前登录用户。"""
    return success_response(data={"user": current_user.to_public_dict()})
