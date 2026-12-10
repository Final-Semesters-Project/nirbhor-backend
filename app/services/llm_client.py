"""
Provider-independent LLM call for the weekly AI review summary.

Talks to any OpenAI-compatible `/chat/completions` endpoint, so switching between
Gemini, Groq, OpenRouter, OpenAI (or anything else compatible) is just env vars:
AI_API_KEY, AI_BASE_URL, AI_MODEL (+ optional AI_FALLBACK_MODEL). No provider SDK
needed, only httpx.

Reliability: transient failures (HTTP 429/5xx, timeouts, connection errors, or an
unreadable answer) are retried with a short backoff; if the main model still fails,
the optional fallback model gets the same treatment. The weekly job therefore does not
lose a whole week to one "503 model is overloaded".

This module imports nothing from the app (no settings, no DB) so it can be unit-tested
in isolation; the job passes the config values in.
"""
import asyncio
import json
import re
from collections.abc import Awaitable, Callable

import httpx
from loguru import logger

# Generous on purpose: some "thinking" models count hidden reasoning tokens against
# this limit, and a too-small value returns an empty answer. Output is only ~2 sentences.
MAX_OUTPUT_TOKENS = 1000

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
RETRY_DELAYS = (2.0, 6.0)  # seconds to wait between attempts -> 3 attempts per model

_PROMPT = """You are summarizing worker reviews for a labor marketplace in Bangladesh.

Reviews:
{review_text}

Write exactly 2 sentences summarizing what customers commonly say.
Be specific. Mention both strengths and any repeated concerns if present.

Respond ONLY with valid JSON, no other text:
{{"en": "English summary.", "bn": "বাংলা সারসংক্ষেপ।"}}"""


def parse_summary_json(raw: str) -> dict:
    """Accepts bare JSON, ```json fenced JSON, or JSON surrounded by extra text."""
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


async def _try_model(
    client: httpx.AsyncClient,
    url: str,
    headers: dict,
    model: str,
    review_text: str,
    retry_delays: tuple[float, ...],
    sleep: Callable[[float], Awaitable[None]],
) -> tuple[str | None, str | None]:
    """All attempts for ONE model. (None, None) when every attempt failed."""
    payload = {
        "model": model,
        "max_tokens": MAX_OUTPUT_TOKENS,
        "temperature": 0.3,
        "messages": [{"role": "user", "content": _PROMPT.format(review_text=review_text)}],
    }
    total_attempts = len(retry_delays) + 1

    for attempt in range(total_attempts):
        retryable = True
        try:
            response = await client.post(url, json=payload, headers=headers)
            response.raise_for_status()
            raw = response.json()["choices"][0]["message"]["content"] or ""
            data = parse_summary_json(raw)
            en = str(data.get("en", "")).strip()
            if not en:
                raise ValueError("empty English summary")
            return en, (str(data.get("bn", "")).strip() or None)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            # 400/401/403 bad key or no credit, 404 wrong model: retrying cannot help
            retryable = code in RETRYABLE_STATUS
            reason = f"HTTP {code}: {e.response.text[:200]!r}"
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            reason = f"unreadable answer ({type(e).__name__})"      # model glitch: retry
        except httpx.HTTPError as e:
            reason = f"network error {type(e).__name__}: {e}"        # timeout/DNS/conn

        last = attempt == total_attempts - 1
        if not retryable or last:
            logger.error(f"AI summary [{model}]: giving up after attempt {attempt + 1}: {reason}")
            return None, None
        logger.warning(f"AI summary [{model}]: attempt {attempt + 1}/{total_attempts} failed "
                       f"({reason}); retrying in {retry_delays[attempt]}s")
        await sleep(retry_delays[attempt])

    return None, None  # unreachable; keeps type checkers happy


async def generate_bilingual_summary(
    review_text: str,
    *,
    api_key: str,
    base_url: str,
    model: str,
    fallback_model: str | None = None,
    client: httpx.AsyncClient | None = None,                # injectable for tests
    timeout: float = 20.0,
    retry_delays: tuple[float, ...] = RETRY_DELAYS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,   # injectable for tests
) -> tuple[str | None, str | None]:
    """Returns (summary_en, summary_bn). (None, None) on failure; never raises."""
    if not api_key:
        logger.error("AI summary: AI_API_KEY is not set, skipping")
        return None, None

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}"}
    models = [model]
    if fallback_model and fallback_model != model:
        models.append(fallback_model)

    own_client = client is None
    client = client or httpx.AsyncClient(timeout=timeout)
    try:
        for name in models:
            result = await _try_model(client, url, headers, name, review_text, retry_delays, sleep)
            if result[0]:
                if name != model:
                    logger.warning(f"AI summary: main model failed, used fallback model {name}")
                return result
    finally:
        if own_client:
            await client.aclose()
    return None, None
