import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from jose import JWTError
from pydantic import EmailStr

from src.api.auth.auth import (
    REFRESH_COOKIE_NAME,
    TOKEN_TYPE_REFRESH,
    clear_refresh_cookie,
    create_access_token,
    create_refresh_token,
    decode_token,
    is_refresh_jti_active,
    revoke_refresh_jti,
    set_refresh_cookie,
    store_refresh_jti,
)
from src.api.routers.rate_limit import enforce_auth_rate_limit
from src.api.auth.mail import (
    generate_password_reset_token,
    generate_signup_confirmation_token,
    password_fingerprint,
    read_password_reset_token,
    read_signup_confirmation_token,
    send_confirmation_email,
    send_reset_password_email,
)
from src.api.auth.schema import (
    PendingSignup,
    ResetPasswordArgs,
    SignInArgs,
    SignUpArgs,
    Token,
)
from src.dependencies import get_user_service
from src.services.user_service import UserService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Auth"])


@router.post("/login", response_model=Token, dependencies=[Depends(enforce_auth_rate_limit)])
async def login(
    args: SignInArgs,
    request: Request,
    response: Response,
    service: UserService = Depends(get_user_service),
) -> Token:
    user = await service.authenticate_user(args.email, args.password)
    if user is None:
        raise HTTPException(status_code=400, detail="Incorrect email or password")
    refresh_token, jti = create_refresh_token(user.id)
    redis = getattr(request.app.state, "arq_pool", None)
    await store_refresh_jti(redis, user.id, jti)
    set_refresh_cookie(response, refresh_token)
    return Token(access_token=create_access_token(user.id), token_type="bearer")


@router.post("/refresh", response_model=Token, dependencies=[Depends(enforce_auth_rate_limit)])
async def refresh_session(
    request: Request,
    response: Response,
    service: UserService = Depends(get_user_service),
) -> Token:
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired refresh token",
    )
    if not raw_refresh:
        raise unauthorized

    try:
        payload = decode_token(raw_refresh, TOKEN_TYPE_REFRESH)
        user_id = int(payload["sub"])
        old_jti = str(payload["jti"])
    except (JWTError, KeyError, ValueError):
        clear_refresh_cookie(response)
        raise unauthorized

    redis = getattr(request.app.state, "arq_pool", None)
    if not await is_refresh_jti_active(redis, old_jti, user_id):
        clear_refresh_cookie(response)
        raise unauthorized

    user = await service.user_repo.get_auth_user_by_id(user_id)
    if user is None:
        await revoke_refresh_jti(redis, old_jti)
        clear_refresh_cookie(response)
        raise unauthorized

    await revoke_refresh_jti(redis, old_jti)
    new_refresh, new_jti = create_refresh_token(user.id)
    await store_refresh_jti(redis, user.id, new_jti)
    set_refresh_cookie(response, new_refresh)
    return Token(access_token=create_access_token(user.id), token_type="bearer")


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response) -> None:
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_refresh:
        try:
            payload = decode_token(raw_refresh, TOKEN_TYPE_REFRESH)
            jti = payload.get("jti")
            if jti:
                redis = getattr(request.app.state, "arq_pool", None)
                await revoke_refresh_jti(redis, str(jti))
        except JWTError:
            pass
    clear_refresh_cookie(response)


@router.post("/signup", dependencies=[Depends(enforce_auth_rate_limit)])
async def signup(
    args: SignUpArgs,
    service: UserService = Depends(get_user_service),
):
    try:
        password_hash = await service.prepare_signup(args.username, args.email, args.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    pending = PendingSignup(
        email=args.email,
        username=args.username,
        password_hash=password_hash,
    )
    await send_confirmation_email(
        generate_signup_confirmation_token(pending),
        pending.username,
        pending.email,
    )
    return {"detail": "Email has been sent"}


@router.post("/signup-confirmation")
async def signup_confirmation(
    token: str,
    request: Request,
    response: Response,
    service: UserService = Depends(get_user_service),
):
    try:
        pending = read_signup_confirmation_token(token)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if await service.user_repo.exists_by_email(pending.email):
        return {"detail": "Email has been already confirmed"}

    try:
        user = await service.create_user_from_hash(
            username=pending.username,
            email=pending.email,
            password_hash=pending.password_hash,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    refresh_token, jti = create_refresh_token(user.id)
    redis = getattr(request.app.state, "arq_pool", None)
    await store_refresh_jti(redis, user.id, jti)
    set_refresh_cookie(response, refresh_token)
    return {"access_token": create_access_token(user.id), "token_type": "bearer"}


@router.post("/password-recovery", dependencies=[Depends(enforce_auth_rate_limit)])
async def recover_password(
    email: EmailStr,
    service: UserService = Depends(get_user_service),
):
    user = await service.user_repo.get_by_email(email)
    if user is not None:
        await send_reset_password_email(
            generate_password_reset_token(user),
            user.username,
            user.email,
        )
        logger.info("password_recovery_email_sent: user_id=%s", user.id)
    return {"detail": "Email has been sent"}


@router.patch("/reset-password")
async def reset_password(
    args: ResetPasswordArgs,
    service: UserService = Depends(get_user_service),
):
    invalid = HTTPException(status_code=400, detail="Invalid or expired token")

    try:
        user_id, fingerprint = read_password_reset_token(args.token)
    except ValueError:
        raise invalid

    try:
        user = await service.get_user(user_id)
    except ValueError:
        raise invalid

    if password_fingerprint(user.password_hash) != fingerprint:
        raise invalid

    try:
        await service.reset_password(user.id, args.new_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    return {"detail": "Password updated successfully"}