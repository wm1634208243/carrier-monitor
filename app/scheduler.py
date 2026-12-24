from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Optional

from app.config import settings
from app.models import AccountRecord, CarrierType, SessionStatus, UsageSnapshot
from app.notifier import Notifier
from app.providers import get_provider
from app.providers.base import ProviderError, SessionExpiredError
from app.storage import Storage

logger = logging.getLogger(__name__)

CARRIER_LABELS = {
    CarrierType.TELECOM: "中国电信",
    CarrierType.UNICOM: "中国联通",
    CarrierType.MOBILE: "中国移动",
    CarrierType.MOCK: "演示数据",
}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _minutes_since(iso_str: Optional[str]) -> float:
    if not iso_str:
        return 1e9
    try:
        dt = datetime.fromisoformat(iso_str)
        return (datetime.now() - dt).total_seconds() / 60.0
    except Exception:
        return 1e9


class MonitorService:
    """Coordinates usage polling, session keep-alive, persistence, and notifications."""

    def __init__(self, storage: Storage, notifier: Notifier) -> None:
        self.storage = storage
        self.notifier = notifier
        self._task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="carrier-monitor-scheduler")
        logger.info("Background scheduler started (tick=%ss)", settings.SCHEDULER_TICK_SECONDS)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        # Initial quick tick after boot so demo accounts show fresh data
        await asyncio.sleep(2)
        while not self._stop_event.is_set():
            try:
                await self.run_due_jobs()
            except Exception as exc:
                logger.exception("Scheduler tick error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=settings.SCHEDULER_TICK_SECONDS)
            except asyncio.TimeoutError:
                continue

    async def run_due_jobs(self) -> None:
        accounts = self.storage.list_accounts()
        for acc in accounts:
            if not acc.enabled:
                continue
            # Fail-fast: do NOT retry expired accounts automatically to avoid triggering carrier risk control
            if acc.session_status == SessionStatus.EXPIRED:
                continue

            if _minutes_since(acc.last_sync_at) >= acc.poll_interval_minutes:
                await self.sync_account(acc.id, manual=False)
                # Refresh record before checking keep-alive
                acc = self.storage.get_account(acc.id) or acc

            if (
                acc.session_status != SessionStatus.EXPIRED
                and _minutes_since(acc.last_keep_alive_at) >= acc.keep_alive_interval_minutes
            ):
                await self.keep_alive_account(acc.id, manual=False)

    async def sync_account(self, account_id: str, manual: bool = False) -> Optional[UsageSnapshot]:
        account = self.storage.get_account(account_id)
        if not account:
            return None
        session = self.storage.get_session(account_id)
        if not session:
            return None

        provider = get_provider(account.carrier)
        now = _now_iso()

        try:
            snapshot, updated_session = await provider.fetch_usage(account, session)
        except SessionExpiredError as exc:
            logger.warning("Session expired for %s (%s): %s", account.name, account.carrier.value, exc)
            self.storage.update_account_runtime(
                account_id,
                session_status=SessionStatus.EXPIRED,
                last_error=str(exc),
                consecutive_failures=account.consecutive_failures + 1,
            )
            await self._maybe_notify_expired(account, str(exc), force=manual)
            return None
        except ProviderError as exc:
            logger.warning("Sync failed for %s (%s): %s", account.name, account.carrier.value, exc)
            self.storage.update_account_runtime(
                account_id,
                session_status=SessionStatus.ERROR,
                last_error=str(exc),
                consecutive_failures=account.consecutive_failures + 1,
            )
            return None
        except Exception as exc:
            logger.exception("Unexpected error syncing %s: %s", account.name, exc)
            self.storage.update_account_runtime(
                account_id,
                session_status=SessionStatus.ERROR,
                last_error=str(exc),
                consecutive_failures=account.consecutive_failures + 1,
            )
            return None

        if updated_session is not None:
            self.storage.save_session(account_id, updated_session, reset_status=False)

        self.storage.record_usage(account_id, snapshot)
        self.storage.update_account_runtime(
            account_id,
            session_status=SessionStatus.ACTIVE,
            clear_error=True,
            last_sync_at=now,
            consecutive_failures=0,
        )
        await self._maybe_notify_thresholds(account, snapshot)
        return snapshot

    async def keep_alive_account(self, account_id: str, manual: bool = False) -> dict:
        account = self.storage.get_account(account_id)
        if not account:
            return {"ok": False, "message": "账号不存在"}
        session = self.storage.get_session(account_id)
        if not session:
            return {"ok": False, "message": "会话不存在"}

        provider = get_provider(account.carrier)
        now = _now_iso()

        try:
            updated_session = await provider.keep_alive(account, session)
        except SessionExpiredError as exc:
            self.storage.update_account_runtime(
                account_id,
                session_status=SessionStatus.EXPIRED,
                last_error=str(exc),
                last_keep_alive_at=now,
            )
            await self._maybe_notify_expired(account, str(exc), force=manual)
            return {"ok": False, "status": "expired", "message": str(exc)}
        except ProviderError as exc:
            self.storage.update_account_runtime(
                account_id,
                last_error=str(exc),
                last_keep_alive_at=now,
            )
            return {"ok": False, "status": "error", "message": str(exc)}

        if updated_session is not None:
            self.storage.save_session(account_id, updated_session, reset_status=False)

        self.storage.update_account_runtime(
            account_id,
            session_status=SessionStatus.ACTIVE if account.session_status != SessionStatus.EXPIRED else None,
            last_keep_alive_at=now,
        )
        return {"ok": True, "session_updated": updated_session is not None, "checked_at": now}

    async def _maybe_notify_expired(self, account: AccountRecord, reason: str, force: bool = False) -> None:
        cfg = self.storage.get_notification_config()
        if not cfg.enabled or not cfg.notify_on_session_expired:
            return
        if not force and _minutes_since(account.last_notified_at) < cfg.cooldown_minutes:
            return

        label = CARRIER_LABELS.get(account.carrier, account.carrier.value)
        title = f"[{label}] 登录状态已失效"
        body = (
            f"账号：{account.name}"
            f"{f' ({account.phone})' if account.phone else ''}\n"
            f"原因：{reason}\n"
            f"已暂停自动重试以防触发风控，请在 Web 面板更新 Cookie/Token。"
        )
        await self.notifier.send(cfg, title, body)
        self.storage.update_account_runtime(account.id, last_notified_at=_now_iso())

    async def _maybe_notify_thresholds(self, account: AccountRecord, snapshot: UsageSnapshot) -> None:
        cfg = self.storage.get_notification_config()
        if not cfg.enabled:
            return
        if _minutes_since(account.last_notified_at) < cfg.cooldown_minutes:
            return

        alerts = []
        if (
            cfg.notify_on_low_balance
            and account.balance_alert_threshold is not None
            and snapshot.balance is not None
            and snapshot.balance <= account.balance_alert_threshold
        ):
            alerts.append(f"余额不足：当前 {snapshot.balance:.2f} 元（阈值 {account.balance_alert_threshold:.2f} 元）")

        if (
            cfg.notify_on_low_data
            and account.data_alert_threshold_mb is not None
            and snapshot.general_data_remaining_mb is not None
            and snapshot.general_data_remaining_mb <= account.data_alert_threshold_mb
        ):
            rem_gb = snapshot.general_data_remaining_mb / 1024.0
            thr_gb = account.data_alert_threshold_mb / 1024.0
            alerts.append(f"通用流量不足：剩余 {rem_gb:.2f} GB（阈值 {thr_gb:.2f} GB）")

        if not alerts:
            return

        label = CARRIER_LABELS.get(account.carrier, account.carrier.value)
        title = f"[{label}] 用量告警：{account.name}"
        body = "\n".join(alerts)
        await self.notifier.send(cfg, title, body)
        self.storage.update_account_runtime(account.id, last_notified_at=_now_iso())
