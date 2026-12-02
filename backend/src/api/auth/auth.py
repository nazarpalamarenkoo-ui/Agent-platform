from datetime import datetime, timedelta, timezone
import json
import logging
import uuid

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import settings
from src.core.logging import user_id_ctx
from src.db.db_connection import get_db
from src.db.enums.user_role import UserRole
from src.db.models.users import User
from src.repositories.user_repo import UserRepository

logger = logging.getLogger(__name__)

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 14
REFRESH_COOKIE_NAME = "refresh_token"
AUTH_USER_CACHE_TTL_SECONDS = 30

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"
TOKEN_TYPE_PASSWORD_RESET = "password_reset"
TOKEN_TYPE_SIGNUP = "signup"

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")


def _auth_user_cache_key(user_id: int) -> str:
    return f"auth:user:{user_id}"


def _serialize_auth_user(user: User) -> str:
    role_val = user.role.value if isinstance(user.role, UserRole) else str(user.role)
    created = user.created_at.isoformat() if isinstance(user.created_at, datetime) else None
    return json.dumps(
        {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "role": role_val,
            "token_limit": user.token_limit,
            "tokens_used": user.tokens_used,
            "created_at": created,
        }
    )


def _deserialize_auth_user(raw: bytes | str) -> User:
    data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    created_at = (
        datetime.fromisoformat(data["created_at"])
        if data.get("created_at")
        else datetime.now(timezone.utc)
    )
    return User(
        id=int(data["id"]),
        username=data["username"],
        email=data["email"],
        password_hash="",
        role=UserRole(data["role"]),
        token_limit=int(data["token_limit"]),
        tokens_used=int(data["tokens_used"]),
        created_at=created_at,
    )


async def invalidate_user_cache(redis, user_id: int) -> None:
    if redis is None:
        return
    try:
        await redis.delete(_auth_user_cache_key(user_id))
    except Exception:
        logger.warning("Failed to invalidate auth cache for user_id=%s", user_id, exc_info=True)


async def invalidate_user_cache_from_request(request: Request, user_id: int) -> None:
    redis = getattr(request.app.state, "arq_pool", None)
    await invalidate_user_cache(redis, user_id)


def create_token(
    subject: str,
    token_type: str,
    expires_delta: timedelta,
    extra: dict | None = None,
) -> str:
    payload = dict(extra or {})
    payload["sub"] = subject
    payload["typ"] = token_type
    payload["exp"] = datetime.now(timezone.utc) + expires_delta
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str) -> dict:
    payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=[ALGORITHM])
    if payload.get("typ") != expected_type:
        raise JWTError("Unexpected token type")
    return payload


def create_access_token(user_id: int) -> str:
    minutes = int(getattr(settings, "ACCESS_TOKEN_EXPIRE_MINUTES", ACCESS_TOKEN_EXPIRE_MINUTES))
    return create_token(
        subject=str(user_id),
        token_type=TOKEN_TYPE_ACCESS,
        expires_delta=timedelta(minutes=minutes),
    )


def create_refresh_token(user_id: int) -> tuple[str, str]:
    days = int(getattr(settings, "REFRESH_TOKEN_EXPIRE_DAYS", REFRESH_TOKEN_EXPIRE_DAYS))
    jti = uuid.uuid4().hex
    token = create_token(
        subject=str(user_id),
        token_type=TOKEN_TYPE_REFRESH,
        expires_delta=timedelta(days=days),
        extra={"jti": jti},
    )
    return token, jti


def _refresh_jti_key(jti: str) -> str:
    return f"auth:refresh:{jti}"


async def store_refresh_jti(redis, user_id: int, jti: str) -> None:
    if redis is None:
        return
    days = int(getattr(settings, "REFRESH_TOKEN_EXPIRE_DAYS", REFRESH_TOKEN_EXPIRE_DAYS))
    try:
        await redis.set(_refresh_jti_key(jti), str(user_id), ex=days * 86400)
    except Exception:
        logger.warning("Failed to store refresh token jti for user_id=%s", user_id, exc_info=True)


async def is_refresh_jti_active(redis, jti: str, user_id: int) -> bool:
    if redis is None:
        return True
    try:
        stored = await redis.get(_refresh_jti_key(jti))
        if stored is None:
            return False
        raw = stored.decode("utf-8") if isinstance(stored, bytes) else str(stored)
        return raw == str(user_id)
    except Exception:
        logger.warning("Failed to check refresh token jti for user_id=%s", user_id, exc_info=True)
        return False


async def revoke_refresh_jti(redis, jti: str) -> None:
    if redis is None or not jti:
        return
    try:
        await redis.delete(_refresh_jti_key(jti))
    except Exception:
        logger.warning("Failed to revoke refresh token jti", exc_info=True)


def set_refresh_cookie(response: Response, refresh_token: str) -> None:
    days = int(getattr(settings, "REFRESH_TOKEN_EXPIRE_DAYS", REFRESH_TOKEN_EXPIRE_DAYS))
    secure = str(getattr(settings, "FRONTEND_URL", "")).startswith("https://")
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/auth",
        max_age=days * 86400,
    )


def clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path="/auth")


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_db),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        unverified = jwt.get_unverified_claims(token)
        token_type = unverified.get("typ")
    except JWTError:
        raise credentials_exception

    if token_type == "device":
        from src.repositories.device_code_repo import DeviceCodeRepository
        from src.services.device_auth_service import DeviceAuthService

        try:
            device = await DeviceAuthService(DeviceCodeRepository(session)).authenticate(token)
            user_id = device.user_id
        except ValueError:
            raise credentials_exception
    else:
        try:
            payload = decode_token(token, TOKEN_TYPE_ACCESS)
            user_id = int(payload["sub"])
        except (JWTError, KeyError, ValueError):
            raise credentials_exception

    redis = getattr(request.app.state, "arq_pool", None)
    ttl = int(getattr(settings, "AUTH_USER_CACHE_TTL_SECONDS", AUTH_USER_CACHE_TTL_SECONDS))
    cache_key = _auth_user_cache_key(user_id)

    if redis is not None and ttl > 0:
        try:
            cached = await redis.get(cache_key)
            if cached:
                user = _deserialize_auth_user(cached)
                user_id_ctx.set(user.id)
                request.state.user_id = user.id
                return user
        except Exception:
            logger.warning("Auth user cache read failed for user_id=%s", user_id, exc_info=True)

    user = await UserRepository(session).get_auth_user_by_id(user_id)
    if user is None:
        raise credentials_exception

    if redis is not None and ttl > 0:
        try:
            await redis.set(cache_key, _serialize_auth_user(user), ex=ttl)
        except Exception:
            logger.warning("Auth user cache write failed for user_id=%s", user_id, exc_info=True)

    user_id_ctx.set(user.id)
    request.state.user_id = user.id
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user


async def require_super_admin(user: User = Depends(get_current_user)) -> User:
    if not user.is_super_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super admin access required",
        )
    return user