from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
import urllib.parse
from typing import Dict, List

import httpx

from app.config import settings
from app.models import NotificationConfig

logger = logging.getLogger(__name__)


class Notifier:
    """Multi-channel notification dispatcher (Bark, WeCom, DingTalk, Telegram, Webhook)."""

    async def send(self, cfg: NotificationConfig, title: str, body: str, force: bool = False) -> Dict[str, str]:
        results: Dict[str, str] = {}
        if not force and not cfg.enabled:
            return results

        async with httpx.AsyncClient(timeout=settings.HTTP_TIMEOUT_SECONDS) as client:
            if cfg.bark_url.strip():
                results["bark"] = await self._send_bark(client, cfg.bark_url.strip(), title, body)
            if cfg.wecom_webhook.strip():
                results["wecom"] = await self._send_wecom(client, cfg.wecom_webhook.strip(), title, body)
            if cfg.dingtalk_webhook.strip():
                results["dingtalk"] = await self._send_dingtalk(
                    client, cfg.dingtalk_webhook.strip(), cfg.dingtalk_secret.strip(), title, body
                )
            if cfg.telegram_bot_token.strip() and cfg.telegram_chat_id.strip():
                results["telegram"] = await self._send_telegram(
                    client, cfg.telegram_bot_token.strip(), cfg.telegram_chat_id.strip(), title, body
                )
            if cfg.generic_webhook_url.strip():
                results["webhook"] = await self._send_generic_webhook(
                    client, cfg.generic_webhook_url.strip(), title, body
                )

        return results

    @staticmethod
    async def _send_bark(client: httpx.AsyncClient, base_url: str, title: str, body: str) -> str:
        try:
            url = base_url.rstrip("/")
            resp = await client.post(
                f"{url}/push",
                json={"title": title, "body": body, "group": "CarrierMonitor"},
            )
            if resp.status_code < 300:
                return "ok"
            # Fallback to GET path format
            t = urllib.parse.quote(title, safe="")
            b = urllib.parse.quote(body, safe="")
            resp2 = await client.get(f"{url}/{t}/{b}")
            return "ok" if resp2.status_code < 300 else f"http_{resp2.status_code}"
        except Exception as exc:
            logger.warning("Bark notification failed: %s", exc)
            return f"error: {exc}"

    @staticmethod
    async def _send_wecom(client: httpx.AsyncClient, webhook: str, title: str, body: str) -> str:
        try:
            payload = {"msgtype": "text", "text": {"content": f"{title}\n{body}"}}
            resp = await client.post(webhook, json=payload)
            return "ok" if resp.status_code < 300 else f"http_{resp.status_code}"
        except Exception as exc:
            logger.warning("WeCom notification failed: %s", exc)
            return f"error: {exc}"

    @staticmethod
    async def _send_dingtalk(
        client: httpx.AsyncClient,
        webhook: str,
        secret: str,
        title: str,
        body: str,
    ) -> str:
        try:
            url = webhook
            if secret:
                ts = str(round(time.time() * 1000))
                sign_str = f"{ts}\n{secret}".encode("utf-8")
                hmac_code = hmac.new(secret.encode("utf-8"), sign_str, digestmod=hashlib.sha256).digest()
                sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
                sep = "&" if "?" in url else "?"
                url = f"{url}{sep}timestamp={ts}&sign={sign}"
            payload = {"msgtype": "text", "text": {"content": f"{title}\n{body}"}}
            resp = await client.post(url, json=payload)
            return "ok" if resp.status_code < 300 else f"http_{resp.status_code}"
        except Exception as exc:
            logger.warning("DingTalk notification failed: %s", exc)
            return f"error: {exc}"

    @staticmethod
    async def _send_telegram(
        client: httpx.AsyncClient,
        bot_token: str,
        chat_id: str,
        title: str,
        body: str,
    ) -> str:
        try:
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            payload = {"chat_id": chat_id, "text": f"{title}\n\n{body}"}
            resp = await client.post(url, json=payload)
            return "ok" if resp.status_code < 300 else f"http_{resp.status_code}"
        except Exception as exc:
            logger.warning("Telegram notification failed: %s", exc)
            return f"error: {exc}"

    @staticmethod
    async def _send_generic_webhook(client: httpx.AsyncClient, url: str, title: str, body: str) -> str:
        try:
            resp = await client.post(url, json={"title": title, "body": body, "source": "carrier-monitor"})
            return "ok" if resp.status_code < 300 else f"http_{resp.status_code}"
        except Exception as exc:
            logger.warning("Generic webhook notification failed: %s", exc)
            return f"error: {exc}"
