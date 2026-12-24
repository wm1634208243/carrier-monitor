from __future__ import annotations

import hashlib
import random
from datetime import datetime
from typing import Optional, Tuple

from app.models import AccountRecord, DataPackageItem, SessionCredentials, UsageSnapshot
from app.providers.base import BaseCarrierProvider


class MockCarrierProvider(BaseCarrierProvider):
    """Built-in mock provider for local demo, UI preview, and API integration testing."""

    async def fetch_usage(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Tuple[UsageSnapshot, Optional[SessionCredentials]]:
        seed = int(hashlib.md5(f"{account.id}-{datetime.now().strftime('%Y-%m-%d-%H')}".encode()).hexdigest()[:8], 16)
        rng = random.Random(seed)

        balance = round(rng.uniform(25.0, 260.0), 2)
        current_bill = round(rng.uniform(29.0, 148.0), 2)

        general_total = rng.choice([30720.0, 51200.0, 81920.0, 102400.0])
        general_used = round(rng.uniform(general_total * 0.15, general_total * 0.85), 1)
        general_remaining = round(max(0.0, general_total - general_used), 1)

        directed_total = rng.choice([0.0, 30720.0, 40960.0])
        directed_used = round(rng.uniform(0.0, directed_total * 0.6), 1) if directed_total > 0 else 0.0
        directed_remaining = round(max(0.0, directed_total - directed_used), 1)

        voice_total = rng.choice([100.0, 300.0, 500.0, 1000.0])
        voice_used = round(rng.uniform(0.0, voice_total * 0.5), 0)
        voice_remaining = round(max(0.0, voice_total - voice_used), 0)

        packages = [
            DataPackageItem(
                name="主套餐通用流量",
                category="general",
                total_mb=general_total,
                used_mb=general_used,
                remaining_mb=general_remaining,
                expire_at="当月月底",
            )
        ]
        if directed_total > 0:
            packages.append(
                DataPackageItem(
                    name="热门App定向流量",
                    category="directed",
                    total_mb=directed_total,
                    used_mb=directed_used,
                    remaining_mb=directed_remaining,
                    expire_at="当月月底",
                )
            )

        snapshot = UsageSnapshot(
            balance=balance,
            current_bill=current_bill,
            general_data_total_mb=general_total,
            general_data_used_mb=general_used,
            general_data_remaining_mb=general_remaining,
            directed_data_total_mb=directed_total if directed_total > 0 else None,
            directed_data_used_mb=directed_used if directed_total > 0 else None,
            directed_data_remaining_mb=directed_remaining if directed_total > 0 else None,
            voice_total_min=voice_total,
            voice_used_min=voice_used,
            voice_remaining_min=voice_remaining,
            packages=packages,
            raw={"source": "mock", "note": "演示数据，请添加真实运营商 Cookie/Token 后使用"},
        )
        return snapshot, None

    async def keep_alive(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Optional[SessionCredentials]:
        return None
