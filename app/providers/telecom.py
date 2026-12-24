from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from app.models import AccountRecord, DataPackageItem, SessionCredentials, UsageSnapshot
from app.providers.base import (
    BaseCarrierProvider,
    ProviderError,
    SessionExpiredError,
    merge_response_cookies,
)


def _to_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _kb_to_mb(value: Any) -> Optional[float]:
    f = _to_float(value)
    if f is None:
        return None
    return round(f / 1024.0, 2)


class ChinaTelecomProvider(BaseCarrierProvider):
    """中国电信适配器。

    设计原则：
    1. 优先复用持久化保存的 Cookie / Token 与固定 device_id，避免频繁登录触发风控。
    2. 每次请求自动合并响应 Set-Cookie 并回写持久化存储，尽量延长登录态有效期。
    3. 检测到登录失效立即抛出 SessionExpiredError，停止自动重试并触发推送提醒。
    """

    BALANCE_URL = "https://e.189.cn/store/user/balance_new.do"
    PACKAGE_URL = "https://e.189.cn/store/user/package_detail.do"
    KEEP_ALIVE_URL = "https://e.189.cn/store/user/getUserInfo.do"

    async def fetch_usage(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Tuple[UsageSnapshot, Optional[SessionCredentials]]:
        if not session.cookie and not session.token:
            raise SessionExpiredError("中国电信缺少 Cookie 或 Token，请在 Web 面板中更新登录凭证")

        updated_session = session.model_copy(deep=True)
        cookie_changed = False

        async with self._build_client(updated_session) as client:
            if updated_session.device_id:
                client.headers["X-Device-Id"] = updated_session.device_id
            if updated_session.token:
                client.headers.setdefault("Authorization", f"Bearer {updated_session.token}")

            # 1) 查询话费余额与本月账单
            try:
                bal_resp = await client.get(self.BALANCE_URL)
            except Exception as exc:
                raise ProviderError(f"电信余额接口请求失败: {exc}") from exc

            cookie_changed |= merge_response_cookies(updated_session, bal_resp)
            bal_data = self._parse_json_or_raise_auth(bal_resp, "电信余额")

            # 2) 查询套餐流量与语音明细
            try:
                pkg_resp = await client.get(self.PACKAGE_URL)
            except Exception as exc:
                raise ProviderError(f"电信套餐接口请求失败: {exc}") from exc

            cookie_changed |= merge_response_cookies(updated_session, pkg_resp)
            pkg_data = self._parse_json_or_raise_auth(pkg_resp, "电信套餐")

        snapshot = self._normalize_snapshot(bal_data, pkg_data)
        return snapshot, (updated_session if cookie_changed else None)

    async def keep_alive(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Optional[SessionCredentials]:
        if not session.cookie and not session.token:
            raise SessionExpiredError("中国电信缺少 Cookie/Token，无法保活")

        updated_session = session.model_copy(deep=True)
        async with self._build_client(updated_session) as client:
            if updated_session.device_id:
                client.headers["X-Device-Id"] = updated_session.device_id
            try:
                resp = await client.get(self.KEEP_ALIVE_URL)
            except Exception as exc:
                raise ProviderError(f"电信保活请求失败: {exc}") from exc

            changed = merge_response_cookies(updated_session, resp)
            self._parse_json_or_raise_auth(resp, "电信保活")
            return updated_session if changed else None

    @staticmethod
    def _parse_json_or_raise_auth(resp: Any, label: str) -> Dict[str, Any]:
        if resp.status_code in (401, 403):
            raise SessionExpiredError(f"{label}鉴权失败 (HTTP {resp.status_code})，请更新 Cookie/Token")

        text = (resp.text or "").strip()
        if "login" in str(resp.url).lower() and resp.status_code == 200 and not text.startswith("{"):
            raise SessionExpiredError(f"{label}被重定向到登录页，登录态已失效")

        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"{label}返回非 JSON 响应 (HTTP {resp.status_code}): {text[:120]}") from exc

        code = str(data.get("result", data.get("code", "")))
        msg = str(data.get("msg", data.get("message", "")))
        if code in ("-10001", "10001", "401", "101", "102") or "登录" in msg or "失效" in msg:
            raise SessionExpiredError(f"{label}登录态已失效: {msg or code}")

        return data

    @staticmethod
    def _normalize_snapshot(bal_data: Dict[str, Any], pkg_data: Dict[str, Any]) -> UsageSnapshot:
        # 余额字段兼容多种常见返回结构
        balance = None
        current_bill = None

        if isinstance(bal_data.get("totalBalanceAvailable"), (int, float, str)):
            v = _to_float(bal_data.get("totalBalanceAvailable"))
            if v is not None:
                balance = round(v / 100.0, 2) if v > 1000 else v
        elif isinstance(bal_data.get("balance"), (int, float, str)):
            balance = _to_float(bal_data.get("balance"))

        if isinstance(bal_data.get("realTimeFee"), (int, float, str)):
            v = _to_float(bal_data.get("realTimeFee"))
            if v is not None:
                current_bill = round(v / 100.0, 2) if v > 1000 else v
        elif isinstance(bal_data.get("currentFee"), (int, float, str)):
            current_bill = _to_float(bal_data.get("currentFee"))

        packages: List[DataPackageItem] = []
        general_total = general_used = general_rem = 0.0
        directed_total = directed_used = directed_rem = 0.0
        voice_total = voice_used = voice_rem = 0.0
        has_directed = False
        has_voice = False

        items = pkg_data.get("items") or pkg_data.get("data", {}).get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            offer_name = str(item.get("offerName", item.get("name", "套餐资源")))
            unit = str(item.get("unitTypeId", item.get("unit", ""))).lower()
            total = _to_float(item.get("ratableAmount") or item.get("total"))
            used = _to_float(item.get("usageAmount") or item.get("used"))
            rem = _to_float(item.get("balanceAmount") or item.get("remaining"))

            if "语音" in offer_name or unit in ("1", "min", "分钟"):
                has_voice = True
                voice_total += total or 0.0
                voice_used += used or 0.0
                voice_rem += rem if rem is not None else max(0.0, (total or 0.0) - (used or 0.0))
                continue

            # 默认按 KB -> MB 处理（电信常见单位）
            if unit in ("3", "kb") or (total is not None and total > 1024 * 1024):
                total_mb = _kb_to_mb(total)
                used_mb = _kb_to_mb(used)
                rem_mb = _kb_to_mb(rem) if rem is not None else (
                    round(max(0.0, (total_mb or 0.0) - (used_mb or 0.0)), 2) if total_mb is not None else None
                )
            else:
                total_mb = total
                used_mb = used
                rem_mb = rem if rem is not None else (
                    round(max(0.0, (total_mb or 0.0) - (used_mb or 0.0)), 2) if total_mb is not None else None
                )

            category = "directed" if ("定向" in offer_name or "专属" in offer_name) else "general"
            if category == "directed":
                has_directed = True
                directed_total += total_mb or 0.0
                directed_used += used_mb or 0.0
                directed_rem += rem_mb or 0.0
            else:
                general_total += total_mb or 0.0
                general_used += used_mb or 0.0
                general_rem += rem_mb or 0.0

            packages.append(
                DataPackageItem(
                    name=offer_name,
                    category=category,
                    total_mb=total_mb,
                    used_mb=used_mb,
                    remaining_mb=rem_mb,
                    expire_at=str(item.get("endTime", "")) or None,
                )
            )

        return UsageSnapshot(
            balance=balance,
            current_bill=current_bill,
            general_data_total_mb=round(general_total, 2) if general_total > 0 else None,
            general_data_used_mb=round(general_used, 2) if general_total > 0 else None,
            general_data_remaining_mb=round(general_rem, 2) if general_total > 0 else None,
            directed_data_total_mb=round(directed_total, 2) if has_directed else None,
            directed_data_used_mb=round(directed_used, 2) if has_directed else None,
            directed_data_remaining_mb=round(directed_rem, 2) if has_directed else None,
            voice_total_min=round(voice_total, 1) if has_voice else None,
            voice_used_min=round(voice_used, 1) if has_voice else None,
            voice_remaining_min=round(voice_rem, 1) if has_voice else None,
            packages=packages,
            raw={"balance_resp": bal_data, "package_resp": pkg_data},
        )
