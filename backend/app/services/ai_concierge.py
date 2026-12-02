"""AI Santa concierge (Stage 10): DeepSeek client + strict response validation.

Design notes:
- Raw httpx.AsyncClient per the spec (OpenAI-compatible /chat/completions).
  The transport is injectable: `build_client()` falls back to the module-level
  `DEFAULT_TRANSPORT` (None in production); tests point it at
  httpx.MockTransport so the suite makes zero real network calls.
- The model NEVER returns shop URLs. The prompt forbids them and the server
  builds ozon_url/wb_url from search_query via urllib.parse.urlencode — any
  URL fields the model returns anyway are ignored (strict 4-key extraction).
- A failed AI call does NOT refund the Redis counter: the rate limit is
  bumped before the DeepSeek call (see app/api/v1/ai.py).
"""

import json
import logging
from typing import NoReturn
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field, model_validator

from app.core.config import get_settings

logger = logging.getLogger(__name__)

# v4.1-flash on OpenRouter is a reasoning model: it spends tokens on
# hidden reasoning before the JSON answer, so 900 (the non-reasoning
# deepseek-flash budget) returned content: null. Generous headroom.
MAX_TOKENS = 3000
# Reasoning adds latency; 30s was tight on the first live OpenRouter call.
REQUEST_TIMEOUT = httpx.Timeout(60.0)
# 25h TTL: a counter bumped at 23:59 UTC must not outlive its UTC day, and one
# bumped right after midnight must still be alive at the next key date change.
COUNTER_TTL_SECONDS = 90000
PUBLIC_DAILY_LIMIT = 3
FREE_ROOM_DAILY_LIMIT = 3
PAID_ROOM_DAILY_LIMIT = 30

OZON_URL_PREFIX = "https://www.ozon.ru/search/?"
WB_URL_PREFIX = "https://www.wildberries.ru/catalog/0/search.aspx?"

REQUIRED_IDEA_KEYS = ("title", "why_fits", "estimated_price_rub", "search_query")
IDEAS_COUNT = 5
MAX_WHY_FITS_LEN = 200

DEFAULT_TRANSPORT: httpx.AsyncBaseTransport | None = None

# System prompt (Russian, per the Stage 10 brief; kept here next to the
# response parser so the contract stays in one file).
SYSTEM_PROMPT = (
    "Ты — «ИИ-Санта» сервиса тайного Санты Wenyro. Тебе дают описание "
    "получателя, его интересы и бюджет в рублях. Придумай РОВНО 5 идей "
    "подарков — реальных товаров, которые можно купить на Ozon или "
    "Wildberries. Отвечай ТОЛЬКО строгим JSON-объектом вида "
    '{"ideas": [{"title": str, "why_fits": str, "estimated_price_rub": int, '
    '"search_query": str}]}, без markdown и пояснений. why_fits — не длиннее '
    "200 символов. estimated_price_rub — целое число рублей внутри указанного "
    "бюджета. search_query — короткий русский поисковый запрос для "
    "маркетплейса. Ссылки на сайты не добавляй — их проставит сервер."
)


class SuggestInput(BaseModel):
    """Body for both AI endpoints (room context comes from the path)."""

    recipient_profile: str = Field(min_length=1, max_length=2000)
    interests: list[str] = Field(default_factory=list, max_length=10)
    budget_min: int = Field(ge=0)
    budget_max: int = Field(ge=0)

    @model_validator(mode="after")
    def _budgets(self) -> "SuggestInput":
        if not self.recipient_profile.strip():
            raise ValueError("recipient_profile must not be empty")
        self.recipient_profile = self.recipient_profile.strip()
        if self.budget_max < self.budget_min:
            raise ValueError("budget_max must be >= budget_min")
        return self


class AiDisabled(Exception):
    """DeepSeek API key is not configured -> 503 ai_disabled."""


class AiUnavailable(Exception):
    """DeepSeek unreachable / HTTP error / timeout -> 502 ai_unavailable."""


class AiBadResponse(Exception):
    """DeepSeek answered but the content fails validation -> 502 ai_bad_response."""


def enabled() -> bool:
    return bool(get_settings().deepseek_api_key.get_secret_value())


def build_client(
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """AsyncClient for DeepSeek; `transport` (or DEFAULT_TRANSPORT) overrides
    the network transport — the test seam (httpx.MockTransport)."""
    settings = get_settings()
    return httpx.AsyncClient(
        base_url=settings.deepseek_base_url,
        timeout=REQUEST_TIMEOUT,
        transport=transport or DEFAULT_TRANSPORT,
    )


def _user_message(data: SuggestInput) -> str:
    interests = ", ".join(data.interests) if data.interests else "не указаны"
    return (
        f"Описание получателя: {data.recipient_profile}\n"
        f"Интересы: {interests}\n"
        f"Бюджет: от {data.budget_min} до {data.budget_max} рублей.\n"
        f'Верни строгий JSON {{"ideas": [...{IDEAS_COUNT} элементов...]}} '
        "с ключами title, why_fits, estimated_price_rub, search_query."
    )


def _reject(reason: str) -> NoReturn:
    # Log the parse reason only — never raw model content/keys in bulk.
    logger.warning("rejecting DeepSeek response: %s", reason)
    raise AiBadResponse from None


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t[3:]
        if t[:4].lower() == "json":
            t = t[4:]
        if t.endswith("```"):
            t = t[:-3]
    return t.strip()


def _parse_ideas(content: str) -> list[dict]:
    """Strict server-side validation of the model's JSON content.

    Accepts exactly 5 ideas, each with the 4 required keys and correct types
    (estimated_price_rub int >= 0; strings non-empty). Extra keys — including
    any model-suggested ozon_url/wb_url — are ignored: the server builds URLs.
    """
    try:
        data = json.loads(_strip_fences(content))
    except ValueError:
        _reject("model content is not valid JSON")
    if not isinstance(data, dict):
        _reject("model JSON is not an object")
    ideas = data.get("ideas")
    if not isinstance(ideas, list) or len(ideas) != IDEAS_COUNT:
        got = len(ideas) if isinstance(ideas, list) else type(ideas).__name__
        _reject(f"'ideas' must be a list of exactly {IDEAS_COUNT}, got {got}")
    parsed: list[dict] = []
    for index, idea in enumerate(ideas):
        if not isinstance(idea, dict):
            _reject(f"idea #{index} is not an object")
        item: dict = {}
        for key in REQUIRED_IDEA_KEYS:
            value = idea.get(key)
            if key == "estimated_price_rub":
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    _reject(f"idea #{index}: {key} must be an int >= 0")
            elif not isinstance(value, str) or not value.strip():
                _reject(f"idea #{index}: {key} must be a non-empty string")
                value = ""
            else:
                value = value.strip()
                if key == "why_fits" and len(value) > MAX_WHY_FITS_LEN:
                    _reject(f"idea #{index}: why_fits longer than {MAX_WHY_FITS_LEN}")
            item[key] = value
        parsed.append(item)
    return parsed


def _finalize(idea: dict) -> dict:
    """Build the shop URLs server-side from the validated search_query."""
    return {
        **idea,
        "ozon_url": OZON_URL_PREFIX + urlencode({"text": idea["search_query"]}),
        "wb_url": WB_URL_PREFIX + urlencode({"search": idea["search_query"]}),
    }


def _content_text(message: object) -> str | None:
    """Extract the answer text from an OpenAI-compatible message.

    OpenRouter may deliver content as a string, a list of typed parts
    ([{"type": "text", "text": ...}]) or a {"text": ...} object; reasoning
    models can return None when the token budget is spent on reasoning.
    """
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        if parts:
            return "".join(parts)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return None


async def generate_ideas(data: SuggestInput) -> list[dict]:
    """One DeepSeek round-trip -> 5 validated ideas with server-built URLs.

    Raises AiDisabled / AiUnavailable / AiBadResponse (mapped to 503/502 in
    the endpoints). Never lets the raw API key or a 500 escape.
    """
    settings = get_settings()
    api_key = settings.deepseek_api_key.get_secret_value()
    if not api_key:
        raise AiDisabled
    body = {
        "model": settings.deepseek_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _user_message(data)},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": MAX_TOKENS,
        # Per the spec («thinking отключён»). Not an OpenAI field: documented
        # deviation, harmless for OpenAI-compatible backends that ignore it.
        "thinking": {"type": "disabled"},
    }
    try:
        async with build_client() as client:
            resp = await client.post(
                "/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except Exception:
        # Timeouts / connection / TLS errors: logged with the reason, the key
        # never appears in logs or error bodies.
        logger.warning("deepseek call failed: %s", "network/timeout error")
        raise AiUnavailable from None
    if resp.status_code != 200:
        logger.warning("deepseek returned HTTP %s", resp.status_code)
        raise AiUnavailable
    try:
        payload = resp.json()
        message = payload["choices"][0]["message"]
    except (ValueError, KeyError, IndexError, TypeError):
        _reject("deepseek envelope has no choices/message/content")
    content = _content_text(message)
    if content is None:
        _reject("deepseek content is not a string")
    return [_finalize(idea) for idea in _parse_ideas(content)]
