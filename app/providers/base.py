from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

import httpx

from app.config import settings
from app.models import AccountRecord, SessionCredentials, UsageSnapshot


class ProviderError(Exception):
    """Raised when a carrier API request fails for non-auth reasons."""


class SessionExpiredError(ProviderError):
    """Raised when persisted credentials are invalid or expired."""


def parse_cookie_string(cookie_str: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    for part in (cookie_str or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        cookies[k.strip()] = v.strip()
    return cookies


def format_cookie_string(cookies: Dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k)


def merge_response_cookies(session: SessionCredentials, response: httpx.Response) -> bool:
    """Merge Set-Cookie headers back into the persisted session to prolong validity.

    Returns True if the cookie string changed.
    """
    if not response.cookies:
        return False

    current = parse_cookie_string(session.cookie)
    changed = False
    for k, v in response.cookies.items():
        if not k or not v:
            continue
        if current.get(k) != v:
            current[k] = v
            changed = True

    if changed:
        session.cookie = format_cookie_string(current)
    return changed


class BaseCarrierProvider(ABC):
    """Abstract base class for carrier balance & traffic providers."""

    def _build_client(self, session: SessionCredentials) -> httpx.AsyncClient:
        headers: Dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if session.user_agent:
            headers["User-Agent"] = session.user_agent
        if session.cookie:
            headers["Cookie"] = session.cookie
        if session.extra_headers:
            headers.update(session.extra_headers)
        return httpx.AsyncClient(
            headers=headers,
            timeout=settings.HTTP_TIMEOUT_SECONDS,
            follow_redirects=True,
        )

    @abstractmethod
    async def fetch_usage(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Tuple[UsageSnapshot, Optional[SessionCredentials]]:
        """Query balance, bill, data, and voice usage.

        Returns (usage_snapshot, updated_session_or_none).
        """

    async def keep_alive(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Optional[SessionCredentials]:
        """Optional lightweight session refresh/keep-alive hook.

        By default, returns None (no-op). Subclasses may override to call
        token-refresh or session-touch endpoints and return updated credentials.
        """
        return None
