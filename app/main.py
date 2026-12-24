from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.models import (
    AccountCreateRequest,
    AccountRecord,
    AccountUpdateRequest,
    CarrierType,
    NotificationConfig,
    SessionUpdateRequest,
    UsageSnapshot,
)
from app.notifier import Notifier
from app.scheduler import MonitorService
from app.storage import Storage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

storage = Storage()
notifier = Notifier()
monitor_service = MonitorService(storage, notifier)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def _seed_demo_if_empty() -> None:
    if not settings.SEED_DEMO_ACCOUNTS:
        return
    if storage.list_accounts():
        return
    storage.create_account(
        AccountCreateRequest(
            name="演示-电信主卡",
            carrier=CarrierType.MOCK,
            phone="189****0001",
            poll_interval_minutes=60,
            keep_alive_interval_minutes=180,
            balance_alert_threshold=30.0,
            data_alert_threshold_mb=2048.0,
        )
    )
    storage.create_account(
        AccountCreateRequest(
            name="演示-联通副卡",
            carrier=CarrierType.MOCK,
            phone="186****0002",
            poll_interval_minutes=60,
            keep_alive_interval_minutes=180,
            balance_alert_threshold=20.0,
            data_alert_threshold_mb=1024.0,
        )
    )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _seed_demo_if_empty()
    monitor_service.start()
    yield
    await monitor_service.stop()


app = FastAPI(title=settings.APP_NAME, version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_api_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    if settings.API_KEY and x_api_key != settings.API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {"status": "ok", "app": settings.APP_NAME, "version": "1.0.0"}


@app.get("/api/summary", dependencies=[Depends(verify_api_key)])
async def get_summary() -> Dict[str, Any]:
    """Compact summary endpoint tailored for Home Assistant, Scriptable, and widgets."""
    accounts = storage.list_accounts()
    items: List[Dict[str, Any]] = []
    for acc in accounts:
        u = acc.latest_usage
        items.append(
            {
                "id": acc.id,
                "name": acc.name,
                "carrier": acc.carrier.value,
                "phone": acc.phone,
                "status": acc.session_status.value,
                "balance": u.balance if u else None,
                "current_bill": u.current_bill if u else None,
                "general_data_remaining_mb": u.general_data_remaining_mb if u else None,
                "general_data_total_mb": u.general_data_total_mb if u else None,
                "general_data_used_mb": u.general_data_used_mb if u else None,
                "directed_data_remaining_mb": u.directed_data_remaining_mb if u else None,
                "voice_remaining_min": u.voice_remaining_min if u else None,
                "last_sync_at": acc.last_sync_at,
                "last_keep_alive_at": acc.last_keep_alive_at,
                "last_error": acc.last_error,
            }
        )
    return {"count": len(items), "accounts": items}


@app.get("/api/accounts", response_model=List[AccountRecord], dependencies=[Depends(verify_api_key)])
async def list_accounts() -> List[AccountRecord]:
    return storage.list_accounts()


@app.post("/api/accounts", response_model=AccountRecord, dependencies=[Depends(verify_api_key)])
async def create_account(req: AccountCreateRequest) -> AccountRecord:
    account = storage.create_account(req)
    # Trigger immediate sync for mock accounts or accounts that already supplied credentials
    if account.carrier == CarrierType.MOCK or req.cookie or req.token or req.open_id:
        await monitor_service.sync_account(account.id, manual=True)
        account = storage.get_account(account.id) or account
    return account


@app.get("/api/accounts/{account_id}", response_model=AccountRecord, dependencies=[Depends(verify_api_key)])
async def get_account(account_id: str) -> AccountRecord:
    account = storage.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    return account


@app.patch("/api/accounts/{account_id}", response_model=AccountRecord, dependencies=[Depends(verify_api_key)])
async def update_account(account_id: str, req: AccountUpdateRequest) -> AccountRecord:
    account = storage.update_account(account_id, req)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    return account


@app.delete("/api/accounts/{account_id}", dependencies=[Depends(verify_api_key)])
async def delete_account(account_id: str) -> Dict[str, Any]:
    ok = storage.delete_account(account_id)
    if not ok:
        raise HTTPException(status_code=404, detail="账号不存在")
    return {"deleted": True, "id": account_id}


@app.post("/api/accounts/{account_id}/session", response_model=AccountRecord, dependencies=[Depends(verify_api_key)])
async def update_session(account_id: str, req: SessionUpdateRequest) -> AccountRecord:
    session = storage.update_session_fields(account_id, req)
    if not session:
        raise HTTPException(status_code=404, detail="账号不存在")
    # Immediately try a sync with the fresh credentials
    await monitor_service.sync_account(account_id, manual=True)
    account = storage.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    return account


@app.post("/api/accounts/{account_id}/refresh", response_model=AccountRecord, dependencies=[Depends(verify_api_key)])
async def refresh_account(account_id: str) -> AccountRecord:
    account = storage.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    await monitor_service.sync_account(account_id, manual=True)
    return storage.get_account(account_id) or account


@app.post("/api/accounts/{account_id}/keep-alive", dependencies=[Depends(verify_api_key)])
async def keep_alive_account(account_id: str) -> Dict[str, Any]:
    return await monitor_service.keep_alive_account(account_id, manual=True)


@app.get(
    "/api/accounts/{account_id}/history",
    response_model=List[UsageSnapshot],
    dependencies=[Depends(verify_api_key)],
)
async def get_history(account_id: str, limit: int = 30) -> List[UsageSnapshot]:
    if not storage.get_account(account_id):
        raise HTTPException(status_code=404, detail="账号不存在")
    return storage.get_usage_history(account_id, limit=max(1, min(limit, 200)))


@app.get("/api/notifications", response_model=NotificationConfig, dependencies=[Depends(verify_api_key)])
async def get_notifications() -> NotificationConfig:
    return storage.get_notification_config()


@app.put("/api/notifications", response_model=NotificationConfig, dependencies=[Depends(verify_api_key)])
async def save_notifications(cfg: NotificationConfig) -> NotificationConfig:
    return storage.save_notification_config(cfg)


@app.post("/api/notifications/test", dependencies=[Depends(verify_api_key)])
async def test_notifications(cfg: Optional[NotificationConfig] = None) -> Dict[str, Any]:
    target_cfg = cfg or storage.get_notification_config()
    results = await notifier.send(
        target_cfg,
        title="Carrier Monitor 测试推送",
        body="如果你收到这条消息，说明失效提醒与用量告警通道已配置成功。",
        force=True,
    )
    return {"results": results}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
