from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings
from app.models import (
    AccountCreateRequest,
    AccountRecord,
    AccountUpdateRequest,
    CarrierType,
    NotificationConfig,
    SessionCredentials,
    SessionStatus,
    SessionUpdateRequest,
    UsageSnapshot,
)

DEFAULT_USER_AGENTS: Dict[CarrierType, str] = {
    CarrierType.TELECOM: (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 CtClient;11.0.0"
    ),
    CarrierType.UNICOM: (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 unicom{version:iphone_c@11.0500}"
    ),
    CarrierType.MOBILE: (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 leadeon/10.5.0"
    ),
    CarrierType.MOCK: "CarrierMonitor-Mock/1.0",
}


class CredentialCipher:
    """Encrypts persisted cookies/tokens at rest using Fernet."""

    def __init__(self, key_path: Path, env_secret: str = "") -> None:
        self._fernet = self._init_fernet(key_path, env_secret)

    @staticmethod
    def _init_fernet(key_path: Path, env_secret: str) -> Fernet:
        if env_secret:
            digest = hashlib.sha256(env_secret.encode("utf-8")).digest()
            key = base64.urlsafe_b64encode(digest)
            return Fernet(key)

        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            key = key_path.read_bytes().strip()
            return Fernet(key)

        key = Fernet.generate_key()
        key_path.write_bytes(key)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return Fernet(key)

    def encrypt(self, value: str) -> str:
        if not value:
            return ""
        return self._fernet.encrypt(value.encode("utf-8")).decode("utf-8")

    def decrypt(self, token: str) -> str:
        if not token:
            return ""
        try:
            return self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except InvalidToken:
            return ""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def generate_device_id(carrier: CarrierType) -> str:
    if carrier == CarrierType.TELECOM:
        return uuid.uuid4().hex.upper()
    if carrier == CarrierType.UNICOM:
        return secrets.token_hex(16)
    if carrier == CarrierType.MOBILE:
        return f"cm-{secrets.token_hex(12)}"
    return f"mock-{secrets.token_hex(6)}"


class Storage:
    """SQLite storage layer for accounts, encrypted sessions, usage history, and settings."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or settings.DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.cipher = CredentialCipher(settings.SECRET_KEY_PATH, settings.SESSION_SECRET)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    carrier TEXT NOT NULL,
                    phone TEXT DEFAULT '',
                    enabled INTEGER DEFAULT 1,
                    poll_interval_minutes INTEGER DEFAULT 30,
                    keep_alive_interval_minutes INTEGER DEFAULT 180,
                    balance_alert_threshold REAL,
                    data_alert_threshold_mb REAL,
                    session_status TEXT DEFAULT 'unknown',
                    last_error TEXT,
                    last_sync_at TEXT,
                    last_keep_alive_at TEXT,
                    last_notified_at TEXT,
                    consecutive_failures INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS account_sessions (
                    account_id TEXT PRIMARY KEY,
                    device_id TEXT DEFAULT '',
                    user_agent TEXT DEFAULT '',
                    cookie_enc TEXT DEFAULT '',
                    token_enc TEXT DEFAULT '',
                    refresh_token_enc TEXT DEFAULT '',
                    open_id_enc TEXT DEFAULT '',
                    extra_headers_enc TEXT DEFAULT '',
                    extra_data_enc TEXT DEFAULT '',
                    updated_at TEXT,
                    expires_at TEXT,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS usage_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    balance REAL,
                    current_bill REAL,
                    general_data_total_mb REAL,
                    general_data_used_mb REAL,
                    general_data_remaining_mb REAL,
                    directed_data_total_mb REAL,
                    directed_data_used_mb REAL,
                    directed_data_remaining_mb REAL,
                    voice_total_min REAL,
                    voice_used_min REAL,
                    voice_remaining_min REAL,
                    packages_json TEXT DEFAULT '[]',
                    raw_json TEXT DEFAULT '{}',
                    fetched_at TEXT NOT NULL,
                    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_usage_account_time
                    ON usage_snapshots(account_id, fetched_at DESC);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def create_account(self, req: AccountCreateRequest) -> AccountRecord:
        account_id = uuid.uuid4().hex[:12]
        now = _now_iso()
        device_id = req.device_id.strip() or generate_device_id(req.carrier)
        user_agent = req.user_agent.strip() or DEFAULT_USER_AGENTS.get(req.carrier, "")

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO accounts (
                    id, name, carrier, phone, enabled,
                    poll_interval_minutes, keep_alive_interval_minutes,
                    balance_alert_threshold, data_alert_threshold_mb,
                    session_status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    req.name.strip(),
                    req.carrier.value,
                    req.phone.strip(),
                    1 if req.enabled else 0,
                    req.poll_interval_minutes,
                    req.keep_alive_interval_minutes,
                    req.balance_alert_threshold,
                    req.data_alert_threshold_mb,
                    SessionStatus.ACTIVE.value if req.carrier == CarrierType.MOCK else SessionStatus.UNKNOWN.value,
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO account_sessions (
                    account_id, device_id, user_agent,
                    cookie_enc, token_enc, refresh_token_enc, open_id_enc,
                    extra_headers_enc, extra_data_enc, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    device_id,
                    user_agent,
                    self.cipher.encrypt(req.cookie.strip()),
                    self.cipher.encrypt(req.token.strip()),
                    self.cipher.encrypt(req.refresh_token.strip()),
                    self.cipher.encrypt(req.open_id.strip()),
                    self.cipher.encrypt(json.dumps(req.extra_headers, ensure_ascii=False)),
                    self.cipher.encrypt(json.dumps(req.extra_data, ensure_ascii=False)),
                    now,
                    None,
                ),
            )

        return self.get_account(account_id)  # type: ignore[return-value]

    def list_accounts(self) -> List[AccountRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.*,
                       s.device_id AS s_device_id,
                       s.cookie_enc AS s_cookie_enc,
                       s.token_enc AS s_token_enc,
                       s.refresh_token_enc AS s_refresh_token_enc,
                       s.open_id_enc AS s_open_id_enc,
                       s.updated_at AS s_updated_at
                FROM accounts a
                LEFT JOIN account_sessions s ON a.id = s.account_id
                ORDER BY a.created_at ASC
                """
            ).fetchall()

            accounts: List[AccountRecord] = []
            for row in rows:
                latest = self._get_latest_usage_conn(conn, row["id"])
                accounts.append(self._row_to_account(row, latest))
            return accounts

    def get_account(self, account_id: str) -> Optional[AccountRecord]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT a.*,
                       s.device_id AS s_device_id,
                       s.cookie_enc AS s_cookie_enc,
                       s.token_enc AS s_token_enc,
                       s.refresh_token_enc AS s_refresh_token_enc,
                       s.open_id_enc AS s_open_id_enc,
                       s.updated_at AS s_updated_at
                FROM accounts a
                LEFT JOIN account_sessions s ON a.id = s.account_id
                WHERE a.id = ?
                """,
                (account_id,),
            ).fetchone()
            if not row:
                return None
            latest = self._get_latest_usage_conn(conn, account_id)
            return self._row_to_account(row, latest)

    def update_account(self, account_id: str, req: AccountUpdateRequest) -> Optional[AccountRecord]:
        updates: List[str] = []
        values: List[Any] = []
        data = req.model_dump(exclude_unset=True)
        if not data:
            return self.get_account(account_id)

        for field, val in data.items():
            if field == "enabled":
                updates.append("enabled = ?")
                values.append(1 if val else 0)
            else:
                updates.append(f"{field} = ?")
                values.append(val)

        updates.append("updated_at = ?")
        values.append(_now_iso())
        values.append(account_id)

        with self._connect() as conn:
            conn.execute(f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?", values)

        return self.get_account(account_id)

    def delete_account(self, account_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            return cur.rowcount > 0

    def get_session(self, account_id: str) -> Optional[SessionCredentials]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM account_sessions WHERE account_id = ?",
                (account_id,),
            ).fetchone()
            if not row:
                return None

            extra_headers_str = self.cipher.decrypt(row["extra_headers_enc"] or "")
            extra_data_str = self.cipher.decrypt(row["extra_data_enc"] or "")
            return SessionCredentials(
                device_id=row["device_id"] or "",
                user_agent=row["user_agent"] or "",
                cookie=self.cipher.decrypt(row["cookie_enc"] or ""),
                token=self.cipher.decrypt(row["token_enc"] or ""),
                refresh_token=self.cipher.decrypt(row["refresh_token_enc"] or ""),
                open_id=self.cipher.decrypt(row["open_id_enc"] or ""),
                extra_headers=json.loads(extra_headers_str) if extra_headers_str else {},
                extra_data=json.loads(extra_data_str) if extra_data_str else {},
                updated_at=row["updated_at"],
                expires_at=row["expires_at"],
            )

    def save_session(self, account_id: str, session: SessionCredentials, reset_status: bool = False) -> None:
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO account_sessions (
                    account_id, device_id, user_agent,
                    cookie_enc, token_enc, refresh_token_enc, open_id_enc,
                    extra_headers_enc, extra_data_enc, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    device_id = excluded.device_id,
                    user_agent = excluded.user_agent,
                    cookie_enc = excluded.cookie_enc,
                    token_enc = excluded.token_enc,
                    refresh_token_enc = excluded.refresh_token_enc,
                    open_id_enc = excluded.open_id_enc,
                    extra_headers_enc = excluded.extra_headers_enc,
                    extra_data_enc = excluded.extra_data_enc,
                    updated_at = excluded.updated_at,
                    expires_at = excluded.expires_at
                """,
                (
                    account_id,
                    session.device_id,
                    session.user_agent,
                    self.cipher.encrypt(session.cookie),
                    self.cipher.encrypt(session.token),
                    self.cipher.encrypt(session.refresh_token),
                    self.cipher.encrypt(session.open_id),
                    self.cipher.encrypt(json.dumps(session.extra_headers, ensure_ascii=False)),
                    self.cipher.encrypt(json.dumps(session.extra_data, ensure_ascii=False)),
                    now,
                    session.expires_at,
                ),
            )
            if reset_status:
                conn.execute(
                    """
                    UPDATE accounts
                    SET session_status = ?, last_error = NULL, consecutive_failures = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (SessionStatus.UNKNOWN.value, now, account_id),
                )

    def update_session_fields(self, account_id: str, req: SessionUpdateRequest) -> Optional[SessionCredentials]:
        current = self.get_session(account_id)
        if not current:
            return None

        data = req.model_dump(exclude_unset=True)
        for key, value in data.items():
            if value is not None:
                setattr(current, key, value.strip() if isinstance(value, str) else value)

        self.save_session(account_id, current, reset_status=True)
        return self.get_session(account_id)

    def update_account_runtime(
        self,
        account_id: str,
        *,
        session_status: Optional[SessionStatus] = None,
        last_error: Optional[str] = None,
        clear_error: bool = False,
        last_sync_at: Optional[str] = None,
        last_keep_alive_at: Optional[str] = None,
        last_notified_at: Optional[str] = None,
        consecutive_failures: Optional[int] = None,
    ) -> None:
        updates: List[str] = []
        values: List[Any] = []

        if session_status is not None:
            updates.append("session_status = ?")
            values.append(session_status.value)
        if clear_error:
            updates.append("last_error = NULL")
        elif last_error is not None:
            updates.append("last_error = ?")
            values.append(last_error[:500])
        if last_sync_at is not None:
            updates.append("last_sync_at = ?")
            values.append(last_sync_at)
        if last_keep_alive_at is not None:
            updates.append("last_keep_alive_at = ?")
            values.append(last_keep_alive_at)
        if last_notified_at is not None:
            updates.append("last_notified_at = ?")
            values.append(last_notified_at)
        if consecutive_failures is not None:
            updates.append("consecutive_failures = ?")
            values.append(consecutive_failures)

        if not updates:
            return
        updates.append("updated_at = ?")
        values.append(_now_iso())
        values.append(account_id)

        with self._connect() as conn:
            conn.execute(f"UPDATE accounts SET {', '.join(updates)} WHERE id = ?", values)

    def record_usage(self, account_id: str, usage: UsageSnapshot) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_snapshots (
                    account_id, balance, current_bill,
                    general_data_total_mb, general_data_used_mb, general_data_remaining_mb,
                    directed_data_total_mb, directed_data_used_mb, directed_data_remaining_mb,
                    voice_total_min, voice_used_min, voice_remaining_min,
                    packages_json, raw_json, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account_id,
                    usage.balance,
                    usage.current_bill,
                    usage.general_data_total_mb,
                    usage.general_data_used_mb,
                    usage.general_data_remaining_mb,
                    usage.directed_data_total_mb,
                    usage.directed_data_used_mb,
                    usage.directed_data_remaining_mb,
                    usage.voice_total_min,
                    usage.voice_used_min,
                    usage.voice_remaining_min,
                    json.dumps([p.model_dump() for p in usage.packages], ensure_ascii=False),
                    json.dumps(usage.raw, ensure_ascii=False),
                    usage.fetched_at,
                ),
            )
            # Keep last 200 snapshots per account to bound DB size
            conn.execute(
                """
                DELETE FROM usage_snapshots
                WHERE account_id = ? AND id NOT IN (
                    SELECT id FROM usage_snapshots
                    WHERE account_id = ?
                    ORDER BY fetched_at DESC, id DESC
                    LIMIT 200
                )
                """,
                (account_id, account_id),
            )

    def get_usage_history(self, account_id: str, limit: int = 30) -> List[UsageSnapshot]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM usage_snapshots
                WHERE account_id = ?
                ORDER BY fetched_at DESC, id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
            return [self._row_to_usage(r) for r in rows]

    def get_notification_config(self) -> NotificationConfig:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = 'notification'").fetchone()
            if not row:
                return NotificationConfig(cooldown_minutes=settings.NOTIFY_COOLDOWN_MINUTES)
            return NotificationConfig.model_validate_json(row["value"])

    def save_notification_config(self, cfg: NotificationConfig) -> NotificationConfig:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES ('notification', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (cfg.model_dump_json(),),
            )
        return self.get_notification_config()

    def _get_latest_usage_conn(self, conn: sqlite3.Connection, account_id: str) -> Optional[UsageSnapshot]:
        row = conn.execute(
            """
            SELECT * FROM usage_snapshots
            WHERE account_id = ?
            ORDER BY fetched_at DESC, id DESC
            LIMIT 1
            """,
            (account_id,),
        ).fetchone()
        return self._row_to_usage(row) if row else None

    @staticmethod
    def _row_to_usage(row: sqlite3.Row) -> UsageSnapshot:
        packages = json.loads(row["packages_json"] or "[]")
        raw = json.loads(row["raw_json"] or "{}")
        return UsageSnapshot(
            balance=row["balance"],
            current_bill=row["current_bill"],
            general_data_total_mb=row["general_data_total_mb"],
            general_data_used_mb=row["general_data_used_mb"],
            general_data_remaining_mb=row["general_data_remaining_mb"],
            directed_data_total_mb=row["directed_data_total_mb"],
            directed_data_used_mb=row["directed_data_used_mb"],
            directed_data_remaining_mb=row["directed_data_remaining_mb"],
            voice_total_min=row["voice_total_min"],
            voice_used_min=row["voice_used_min"],
            voice_remaining_min=row["voice_remaining_min"],
            packages=packages,
            raw=raw,
            fetched_at=row["fetched_at"],
        )

    @staticmethod
    def _row_to_account(row: sqlite3.Row, latest: Optional[UsageSnapshot]) -> AccountRecord:
        return AccountRecord(
            id=row["id"],
            name=row["name"],
            carrier=CarrierType(row["carrier"]),
            phone=row["phone"] or "",
            enabled=bool(row["enabled"]),
            poll_interval_minutes=row["poll_interval_minutes"],
            keep_alive_interval_minutes=row["keep_alive_interval_minutes"],
            balance_alert_threshold=row["balance_alert_threshold"],
            data_alert_threshold_mb=row["data_alert_threshold_mb"],
            session_status=SessionStatus(row["session_status"]),
            last_error=row["last_error"],
            last_sync_at=row["last_sync_at"],
            last_keep_alive_at=row["last_keep_alive_at"],
            last_notified_at=row["last_notified_at"],
            consecutive_failures=row["consecutive_failures"] or 0,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            has_cookie=bool(row["s_cookie_enc"]),
            has_token=bool(row["s_token_enc"]),
            has_refresh_token=bool(row["s_refresh_token_enc"]),
            has_open_id=bool(row["s_open_id_enc"]),
            device_id=row["s_device_id"] or "",
            session_updated_at=row["s_updated_at"],
            latest_usage=latest,
        )
