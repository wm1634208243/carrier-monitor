from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class CarrierType(str, Enum):
    TELECOM = "telecom"
    UNICOM = "unicom"
    MOBILE = "mobile"
    MOCK = "mock"


class SessionStatus(str, Enum):
    UNKNOWN = "unknown"
    ACTIVE = "active"
    EXPIRING = "expiring"
    EXPIRED = "expired"
    ERROR = "error"


class DataPackageItem(BaseModel):
    name: str
    category: str = "general"  # general | directed | other
    total_mb: Optional[float] = None
    used_mb: Optional[float] = None
    remaining_mb: Optional[float] = None
    expire_at: Optional[str] = None


class UsageSnapshot(BaseModel):
    balance: Optional[float] = None
    current_bill: Optional[float] = None

    general_data_total_mb: Optional[float] = None
    general_data_used_mb: Optional[float] = None
    general_data_remaining_mb: Optional[float] = None

    directed_data_total_mb: Optional[float] = None
    directed_data_used_mb: Optional[float] = None
    directed_data_remaining_mb: Optional[float] = None

    voice_total_min: Optional[float] = None
    voice_used_min: Optional[float] = None
    voice_remaining_min: Optional[float] = None

    packages: List[DataPackageItem] = Field(default_factory=list)
    raw: Dict[str, Any] = Field(default_factory=dict)
    fetched_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class SessionCredentials(BaseModel):
    """Persisted login session and fixed device fingerprint for a carrier account."""

    device_id: str = ""
    user_agent: str = ""
    cookie: str = ""
    token: str = ""
    refresh_token: str = ""
    open_id: str = ""
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_data: Dict[str, Any] = Field(default_factory=dict)
    updated_at: Optional[str] = None
    expires_at: Optional[str] = None


class AccountCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    carrier: CarrierType
    phone: str = Field("", max_length=32)
    enabled: bool = True
    poll_interval_minutes: int = Field(30, ge=5, le=1440)
    keep_alive_interval_minutes: int = Field(180, ge=15, le=1440)
    balance_alert_threshold: Optional[float] = Field(None, ge=0)
    data_alert_threshold_mb: Optional[float] = Field(None, ge=0)

    # Initial session credentials (optional for mock)
    cookie: str = ""
    token: str = ""
    refresh_token: str = ""
    open_id: str = ""
    device_id: str = ""
    user_agent: str = ""
    extra_headers: Dict[str, str] = Field(default_factory=dict)
    extra_data: Dict[str, Any] = Field(default_factory=dict)


class AccountUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    phone: Optional[str] = Field(None, max_length=32)
    enabled: Optional[bool] = None
    poll_interval_minutes: Optional[int] = Field(None, ge=5, le=1440)
    keep_alive_interval_minutes: Optional[int] = Field(None, ge=15, le=1440)
    balance_alert_threshold: Optional[float] = Field(None, ge=0)
    data_alert_threshold_mb: Optional[float] = Field(None, ge=0)


class SessionUpdateRequest(BaseModel):
    cookie: Optional[str] = None
    token: Optional[str] = None
    refresh_token: Optional[str] = None
    open_id: Optional[str] = None
    device_id: Optional[str] = None
    user_agent: Optional[str] = None
    extra_headers: Optional[Dict[str, str]] = None
    extra_data: Optional[Dict[str, Any]] = None
    expires_at: Optional[str] = None


class AccountRecord(BaseModel):
    id: str
    name: str
    carrier: CarrierType
    phone: str = ""
    enabled: bool = True
    poll_interval_minutes: int = 30
    keep_alive_interval_minutes: int = 180
    balance_alert_threshold: Optional[float] = None
    data_alert_threshold_mb: Optional[float] = None
    session_status: SessionStatus = SessionStatus.UNKNOWN
    last_error: Optional[str] = None
    last_sync_at: Optional[str] = None
    last_keep_alive_at: Optional[str] = None
    last_notified_at: Optional[str] = None
    consecutive_failures: int = 0
    created_at: str
    updated_at: str

    # Masked summary for UI without leaking secrets
    has_cookie: bool = False
    has_token: bool = False
    has_refresh_token: bool = False
    has_open_id: bool = False
    device_id: str = ""
    session_updated_at: Optional[str] = None

    latest_usage: Optional[UsageSnapshot] = None


class NotificationConfig(BaseModel):
    enabled: bool = False
    bark_url: str = ""
    wecom_webhook: str = ""
    dingtalk_webhook: str = ""
    dingtalk_secret: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    generic_webhook_url: str = ""
    notify_on_session_expired: bool = True
    notify_on_low_balance: bool = True
    notify_on_low_data: bool = True
    cooldown_minutes: int = Field(360, ge=1, le=10080)
