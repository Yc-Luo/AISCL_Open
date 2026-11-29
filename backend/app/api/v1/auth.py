"""Authentication API routes.

This module handles user authentication, authorization, and session management.

## Authentication Flow
1. **Login**: User provides credentials to obtain JWT tokens
2. **Token Usage**: Include Bearer token in Authorization header
3. **Token Refresh**: Use refresh token to obtain new access token
4. **Logout**: Revoke refresh token (optional, tokens expire naturally)

## Token Types
- **Access Token**: Short-lived (24 hours), used for API access
- **Refresh Token**: Long-lived (30 days), used to renew access tokens

## Security Features
- JWT-based authentication with HS256 signing
- Automatic token refresh
- Secure password hashing (pbkdf2_sha256)
- Rate limiting and brute force protection
- Token blacklisting on logout
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from app.repositories.refresh_token import RefreshToken
from app.repositories.user import User
from app.core.config import settings
from app.core.datetime_utils import utc_isoformat
from app.core.security import limiter
from app.core.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    StudentLoginRequest,
    TokenRefreshRequest,
    TokenResponse,
)
from app.services.auth_service import (
    authenticate_access_token,
    authenticate_student,
    authenticate_user,
    create_access_token,
    create_refresh_token,
    create_reset_token,
    get_password_hash,
    hash_token,
    is_valid_session,
    revoke_all_refresh_tokens,
    revoke_refresh_token,
    save_refresh_token,
    verify_token,
)

router = APIRouter(prefix="/auth", tags=["auth"])
security = HTTPBearer()
logger = logging.getLogger(__name__)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> User:
    """Get current authenticated user from JWT token."""
    user = await authenticate_access_token(credentials.credentials)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def _serialize_user(current_user: User) -> dict:
    """Serialize a user for auth responses without exposing credentials."""
    return {
        "id": str(current_user.id),
        "username": current_user.username,
        "email": current_user.email,
        "role": current_user.role,
        "avatar_url": current_user.avatar_url,
        "settings": current_user.settings,
        "is_active": current_user.is_active,
        "created_at": utc_isoformat(current_user.created_at),
    }


@router.get(
    "/me",
    summary="Get Current User",
    description="Get the currently authenticated user's information",
)
async def get_me(current_user: User = Depends(get_current_user)) -> dict:
    """Get current user endpoint."""
    return _serialize_user(current_user)


@router.post(
    "/register",
    response_model=TokenResponse,
    summary="Public registration unavailable",
)
@limiter.limit("5/hour")
async def register(request: Request, register_data: RegisterRequest) -> TokenResponse:
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Public registration is disabled. Students must be imported into a class.",
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Staff login",
    description="""
    Authenticate a teacher or an administrator and return JWT tokens.

    Accepts login credentials (email, username, or phone) and returns
    access and refresh tokens for subsequent API calls.

    **Login Methods:**
    - Email + password
    - Username + password
    - Phone + password

    **Response includes:**
    - Access token (24h validity)
    - Refresh token (30d validity)
    - Token type (Bearer)

    **Security Notes:**
    - Failed login attempts are rate limited
    - Successful login invalidates previous refresh tokens
    - Tokens should be stored securely on client side
    """,
    responses={
        200: {
            "description": "Login successful",
            "content": {
                "application/json": {
                    "example": {
                        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                        "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
                        "token_type": "bearer",
                        "expires_in": 86400
                    }
                }
            }
        },
        401: {"description": "Invalid credentials"},
        429: {"description": "Too many login attempts"}
    }
)
@limiter.limit("10/minute")
async def login(request: Request, login_data: LoginRequest) -> TokenResponse:
    """User login endpoint."""
    user = await authenticate_user(
        email=login_data.email,
        username=login_data.username,
        phone=login_data.phone,
        password=login_data.password,
        role=login_data.role,
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="身份、账号或密码不正确。",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return await _issue_login_tokens(user)


@router.post("/student-login", response_model=TokenResponse)
@limiter.limit("60/minute")
async def student_login(request: Request, login_data: StudentLoginRequest) -> TokenResponse:
    if not settings.STUDENT_NUMBER_LOGIN_ENABLED:
        raise HTTPException(status_code=403, detail="本平台未启用学号登录，请联系教师。")
    user = await authenticate_student(login_data.student_number)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无法以该学号登录，请核对学号并向教师确认已导入班级。",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return await _issue_login_tokens(user)


def _session_claims(user) -> dict:
    claims = {"sub": str(user.id)}
    if user.role == "student":
        claims["student_class_id"] = user.class_id
    return claims


async def _issue_login_tokens(user) -> TokenResponse:
    claims = _session_claims(user)
    access_token = create_access_token(data=claims)
    refresh_token = create_refresh_token(data=claims)

    # Save refresh token
    token_hash = hash_token(refresh_token)
    try:
        await save_refresh_token(str(user.id), token_hash)
    except Exception as exc:
        logger.warning("Login refresh persistence failed for account %s: %s", user.id, type(exc).__name__)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        user=_serialize_user(user),
    )


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("30/minute")
async def refresh_token(request: Request, token_data: TokenRefreshRequest) -> TokenResponse:
    """Refresh access token using refresh token."""
    payload = verify_token(token_data.refresh_token, token_type="refresh")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    user_id: str = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    # Check if refresh token is revoked
    token_hash = hash_token(token_data.refresh_token)
    token = await RefreshToken.find_one(RefreshToken.token_hash == token_hash)
    if not token or token.is_revoked:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    user = await User.get(user_id)
    if not await is_valid_session(user, payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    # Rotate refresh token to reduce the impact of token leakage.
    claims = _session_claims(user)
    new_access_token = create_access_token(data=claims)
    new_refresh_token = create_refresh_token(data=claims)
    await revoke_refresh_token(token_hash)
    await save_refresh_token(str(user.id), hash_token(new_refresh_token))

    return TokenResponse(
        access_token=new_access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
    )


@router.post("/logout")
async def logout(
    current_user: User = Depends(get_current_user),
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    """Logout user by revoking refresh tokens."""
    await revoke_all_refresh_tokens(str(current_user.id))
    return {"message": "Successfully logged out"}


@router.post("/password/reset-request")
@limiter.limit("5/hour")
async def request_password_reset(request: Request, reset_data: PasswordResetRequest) -> dict:
    """Request password reset (sends email with reset link)."""
    if not settings.PASSWORD_RESET_ENABLED:
        return {"message": "Password reset email sent (if user exists)"}

    user = await User.find_one({"email": reset_data.email, "role": {"$in": ["teacher", "admin"]}})
    if user:
        token = create_reset_token(reset_data.email)
        if settings.DEBUG and settings.APP_ENV != "production":
            print(f"\n{'='*50}")
            print(f"PASSWORD RESET LINK for {user.email}:")
            print(f"http://localhost:5173/reset-password?token={token}")
            print(f"{'='*50}\n")
        else:
            logger.warning("Password reset requested but no production email backend is configured")
    
    # Always return success to prevent user enumeration
    return {"message": "Password reset email sent (if user exists)"}


@router.post("/password/reset")
async def reset_password(reset_data: PasswordResetConfirm) -> dict:
    """Reset password using reset token."""
    payload = verify_token(reset_data.token, token_type="reset")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired reset token"
        )
    
    email = payload.get("sub")
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid token payload"
        )
        
    user = await User.find_one({"email": email, "role": {"$in": ["teacher", "admin"]}})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
        
    # Update password
    user.password_hash = get_password_hash(reset_data.new_password)
    await user.save()
    
    return {"message": "Password reset successful"}
