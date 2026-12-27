import httpx
import pytest
from groq import BadRequestError, RateLimitError
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError

from app.services.ai_access import is_llm_provider_auth_error, is_llm_provider_rate_limit_error


def _groq_bad_request_error(message: str) -> BadRequestError:
    response = httpx.Response(
        status_code=400,
        request=httpx.Request("POST", "https://api.groq.com/test"),
    )
    return BadRequestError(message, response=response, body=None)


def _groq_rate_limit_error() -> RateLimitError:
    response = httpx.Response(
        status_code=429,
        headers={"retry-after": "1"},
        request=httpx.Request("POST", "https://api.groq.com/test"),
    )
    return RateLimitError("rate limit", response=response, body=None)


def test_groq_rate_limit_error_is_rate_limit() -> None:
    assert is_llm_provider_rate_limit_error(_groq_rate_limit_error()) is True


def test_object_with_status_429_is_rate_limit() -> None:
    class RateLimitLikeError(Exception):
        status_code = 429

    assert is_llm_provider_rate_limit_error(RateLimitLikeError()) is True


@pytest.mark.parametrize(
    "message",
    [
        "429 too many requests",
        "RESOURCE_EXHAUSTED: quota exceeded",
    ],
)
def test_google_error_text_is_rate_limit(message: str) -> None:
    assert is_llm_provider_rate_limit_error(ChatGoogleGenerativeAIError(message)) is True


def test_status_401_is_not_rate_limit() -> None:
    class AuthError(Exception):
        status_code = 401

    assert is_llm_provider_rate_limit_error(AuthError()) is False


def test_rate_limit_error_is_not_classified_as_auth() -> None:
    assert is_llm_provider_auth_error(_groq_rate_limit_error()) is False


@pytest.mark.parametrize(
    "message",
    [
        "tool_use_failed: attempted to call tool 'json' which was not in request.tools",
        "invalid_request_error: bad request",
    ],
)
def test_groq_400_without_auth_marker_is_not_auth(message: str) -> None:
    assert is_llm_provider_auth_error(_groq_bad_request_error(message)) is False


def test_400_api_key_not_valid_is_auth() -> None:
    error = _groq_bad_request_error("API key not valid. Please pass a valid API key.")
    assert is_llm_provider_auth_error(error) is True


def test_status_401_is_auth() -> None:
    class AuthError(Exception):
        status_code = 401

    assert is_llm_provider_auth_error(AuthError()) is True


def test_status_429_is_not_auth() -> None:
    class RateLimitLikeError(Exception):
        status_code = 429

    assert is_llm_provider_auth_error(RateLimitLikeError()) is False
