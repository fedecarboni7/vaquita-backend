from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from app.config import settings


def _build_groq_llm(model: str, api_key: str) -> BaseChatModel:
    from langchain_groq import ChatGroq

    kwargs: dict[str, Any] = {
        "model": model,
        "api_key": api_key,
        "temperature": 0,
        "max_tokens": 1024,
    }
    if "gpt-oss" in model:
        kwargs["reasoning_effort"] = "low"
    return ChatGroq(**kwargs)


def get_llm(provider: str, api_key: str) -> BaseChatModel:
    if provider == "groq":
        return _build_groq_llm(settings.GROQ_DEFAULT_MODEL, api_key)

    if provider == "google":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.GOOGLE_DEFAULT_MODEL,
            google_api_key=api_key,
        )

    raise ValueError(f"Unsupported provider: {provider}")


def get_fallback_llm(provider: str, api_key: str) -> BaseChatModel | None:
    if provider == "groq":
        if not settings.GROQ_FALLBACK_MODEL:
            return None
        return _build_groq_llm(settings.GROQ_FALLBACK_MODEL, api_key)

    if provider == "google":
        if not settings.GOOGLE_FALLBACK_MODEL:
            return None
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.GOOGLE_FALLBACK_MODEL,
            google_api_key=api_key,
        )

    return None
