from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from cryptography.exceptions import InvalidTag
from fastapi import HTTPException, status
from groq import RateLimitError as GroqRateLimitError
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.agent_usage import AgentUsage, UsageType
from app.models.user import User
from app.models.user_api_key import UserApiKey
from app.services.encryption import decrypt_key

FREE_LIMIT_REACHED_AGENT_MESSAGE = (
    "Alcanzaste el límite diario gratuito. Agregá tu propia API key en Configuración para seguir usando el agente."
)
FREE_LIMIT_REACHED_TRANSCRIBE_MESSAGE = "Alcanzaste el límite diario gratuito de transcripción. Agregá tu propia API key en Configuración para seguir transcribiendo audio."
FALLBACK_API_KEY_MISSING_MESSAGE = "No hay API key de fallback configurada en el servidor."
INVALID_API_KEY_MESSAGE = "Tu API key no es válida. Revisá que sea correcta en Configuración."
UNREADABLE_API_KEY_MESSAGE = (
    "La API key guardada no se puede desencriptar. Eliminála y volvé a guardarla en Configuración."
)


@dataclass(slots=True)
class ResolvedApiCredentials:
    provider: str
    api_key: str


async def _get_persisted_user_api_key(
    *,
    current_user: User,
    session: AsyncSession,
) -> tuple[str, str] | None:
    result = await session.execute(select(UserApiKey).where(UserApiKey.user_id == current_user.id))
    user_api_key = result.scalar_one_or_none()
    if user_api_key is None:
        return None

    try:
        decrypted_key = decrypt_key(user_api_key.encrypted_key)
    except InvalidTag as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=UNREADABLE_API_KEY_MESSAGE,
        ) from exc

    return user_api_key.provider.value, decrypted_key


async def _consume_free_quota(
    *,
    current_user: User,
    session: AsyncSession,
    usage_type: UsageType,
) -> bool:
    today = date.today()
    usage = await session.get(
        AgentUsage,
        {
            "user_id": current_user.id,
            "usage_type": usage_type,
        },
    )

    if usage is None:
        usage = AgentUsage(
            user_id=current_user.id,
            date=today,
            usage_type=usage_type,
            request_count=1,
        )
        session.add(usage)
        await session.commit()
        return True

    if usage.date != today:
        usage.date = today
        usage.request_count = 1
        await session.commit()
        return True

    if usage.request_count >= settings.FREE_DAILY_LIMIT:
        return False

    usage.request_count += 1
    await session.commit()
    return True


async def resolve_api_credentials(
    *,
    current_user: User,
    session: AsyncSession,
    usage_type: UsageType,
    limit_reached_message: str = FREE_LIMIT_REACHED_AGENT_MESSAGE,
) -> ResolvedApiCredentials:
    persisted_credentials = await _get_persisted_user_api_key(current_user=current_user, session=session)
    if persisted_credentials is not None:
        provider, api_key = persisted_credentials
        return ResolvedApiCredentials(provider=provider, api_key=api_key)

    if not settings.GROQ_API_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=FALLBACK_API_KEY_MISSING_MESSAGE,
        )

    within_limit = await _consume_free_quota(
        current_user=current_user,
        session=session,
        usage_type=usage_type,
    )
    if not within_limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=limit_reached_message,
        )

    return ResolvedApiCredentials(provider="groq", api_key=settings.GROQ_API_KEY)


def is_llm_provider_rate_limit_error(error: Exception) -> bool:
    if isinstance(error, GroqRateLimitError):
        return True

    status_code = getattr(error, "status_code", None)
    if status_code == 429:
        return True

    if isinstance(error, ChatGoogleGenerativeAIError):
        text = str(error).upper()
        if "429" in text or "RESOURCE_EXHAUSTED" in text:
            return True

    return False


def is_llm_provider_auth_error(error: Exception) -> bool:
    if is_llm_provider_rate_limit_error(error):
        return False

    status_code = getattr(error, "status_code", None)
    if status_code in {401, 403}:
        return True

    if isinstance(error, ValueError) and "unsupported provider" in str(error).lower():
        return True

    text = str(error).lower()
    auth_markers = (
        "invalid api key",
        "api key is invalid",
        "incorrect api key",
        "api key not valid",
        "api_key_invalid",
        "invalid_api_key",
        "authentication",
        "unauthorized",
        "forbidden",
        "permission denied",
        "permissiondenied",
        "unauthenticated",
        "credentials",
        "invalid_argument",
    )
    return any(marker in text for marker in auth_markers)
