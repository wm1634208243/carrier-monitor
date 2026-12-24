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


class ChinaUnicomProvider(BaseCarrierProvider):
    """中国联通适配器。

    设计原则：
    1. 支持使用持久化 Cookie（或 token_online / open_id 鉴权）。
    2. 支持低频调用 onLine.htm 刷新登录态，配合 Set-Cookie 自动合并延长有效期。
    3. 检测到登录失效时立即抛出 SessionExpiredError，不重复撞风控。
    """

    QUERY_URL = "https://m.client.10010.com/mobileserviceimportant/home/queryUserInfoSeven"
    ONLINE_URL = "https://m.client.10010.com/mobileService/onLine.htm"

    async def fetch_usage(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Tuple[UsageSnapshot, Optional[SessionCredentials]]:
        if not session.cookie and not session.token and not session.open_id:
            raise SessionExpiredError("中国联通缺少 Cookie / Token / OpenID，请在 Web 面板中更新凭证")

        updated_session = session.model_copy(deep=True)
        cookie_changed = False

        async with self._build_client(updated_session) as client:
            if updated_session.device_id:
                client.headers["deviceId"] = updated_session.device_id
            params: Dict[str, Any] = {
                "version": "iphone_c@11.0500",
                "desmobiel": account.phone or "",
                "showType": "0",
            }
            if updated_session.open_id:
                params["openId"] = updated_session.open_id

            try:
                resp = await client.get(self.QUERY_URL, params=params)
            except Exception as exc:
                raise ProviderError(f"联通余量接口请求失败: {exc}") from exc

            cookie_changed |= merge_response_cookies(updated_session, resp)
            data = self._parse_json_or_raise_auth(resp, "联通余量")

        snapshot = self._normalize_snapshot(data)
        return snapshot, (updated_session if cookie_changed else None)

    async def keep_alive(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Optional[SessionCredentials]:
        """使用 token_online 低频刷新联通会话并合并新下发的 Cookie。"""
        if not session.token and not session.cookie:
            raise SessionExpiredError("中国联通缺少 token_online 或 Cookie，无法保活")

        updated_session = session.model_copy(deep=True)
        async with self._build_client(updated_session) as client:
            if updated_session.token:
                payload = {
                    "token_online": updated_session.token,
                    "appId": updated_session.extra_data.get("app_id", ""),
                    "deviceId": updated_session.device_id,
                    "version": "iphone_c@11.0500",
                    "reqtime": "",
                }
                try:
                    resp = await client.post(self.ONLINE_URL, data=payload)
                except Exception as exc:
                    raise ProviderError(f"联通保活请求失败: {exc}") from exc
                changed = merge_response_cookies(updated_session, resp)
                data = self._parse_json_or_raise_auth(resp, "联通保活")
                new_token = data.get("token_online")
                if new_token and new_token != updated_session.token:
                    updated_session.token = str(new_token)
                    changed = True
                return updated_session if changed else None

            # 无 token_online 时，做轻量查询顺便续期 Cookie 窗口
            try:
                resp = await client.get(self.QUERY_URL, params={"showType": "0"})
            except Exception as exc:
                raise ProviderError(f"联通轻量保活失败: {exc}") from exc
            changed = merge_response_cookies(updated_session, resp)
            self._parse_json_or_raise_auth(resp, "联通轻量保活")
            return updated_session if changed else None

    @staticmethod
    def _parse_json_or_raise_auth(resp: Any, label: str) -> Dict[str, Any]:
        if resp.status_code in (401, 403):
            raise SessionExpiredError(f"{label}鉴权失败 (HTTP {resp.status_code})，请更新 Cookie/Token")

        text = (resp.text or "").strip()
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"{label}返回非 JSON 响应 (HTTP {resp.status_code}): {text[:120]}") from exc

        code = str(data.get("code", data.get("rspCode", "")))
        desc = str(data.get("desc", data.get("rspDesc", data.get("msg", ""))))
        if code in ("999999", "0001", "1001", "401") or "未登录" in desc or "失效" in desc or "重新登录" in desc:
            raise SessionExpiredError(f"{label}登录态已失效: {desc or code}")

        return data

    @staticmethod
    def _normalize_snapshot(data: Dict[str, Any]) -> UsageSnapshot:
        balance: Optional[float] = None
        current_bill: Optional[float] = None
        general_total = general_used = general_rem = 0.0
        directed_total = directed_used = directed_rem = 0.0
        voice_total = voice_used = voice_rem = 0.0
        has_general = has_directed = has_voice = False
        packages: List[DataPackageItem] = []

        # 常见 queryUserInfoSeven 返回结构：data.dataList
        data_list = data.get("data", {}).get("dataList") or data.get("feeResource") or []
        for item in data_list:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type", "")).lower()
            title = str(item.get("remainTitle") or item.get("name") or "")
            unit = str(item.get("unit") or "").upper()
            number = _to_float(item.get("number"))
            used = _to_float(item.get("used"))

            if "话费" in title or item_type == "fee":
                balance = number
                if used is not None:
                    current_bill = used
                continue

            if "语音" in title or item_type == "voice" or unit == "分钟":
                has_voice = True
                voice_rem += number or 0.0
                voice_used += used or 0.0
                voice_total += (number or 0.0) + (used or 0.0)
                continue

            if "流量" in title or item_type == "flow" or unit in ("GB", "MB"):
                factor = 1024.0 if unit == "GB" else 1.0
                rem_mb = round((number or 0.0) * factor, 2)
                used_mb = round((used or 0.0) * factor, 2) if used is not None else 0.0
                total_mb = round(rem_mb + used_mb, 2)

                category = "directed" if ("定向" in title or "专属" in title) else "general"
                if category == "directed":
                    has_directed = True
                    directed_rem += rem_mb
                    directed_used += used_mb
                    directed_total += total_mb
                else:
                    has_general = True
                    general_rem += rem_mb
                    general_used += used_mb
                    general_total += total_mb

                packages.append(
                    DataPackageItem(
                        name=title or "流量资源",
                        category=category,
                        total_mb=total_mb,
                        used_mb=used_mb,
                        remaining_mb=rem_mb,
                    )
                )

        # 兼容 feePolicy / balance 顶层字段
        if balance is None:
            balance = _to_float(data.get("balance") or data.get("data", {}).get("balance"))
        if current_bill is None:
            current_bill = _to_float(data.get("currentFee") or data.get("data", {}).get("currentFee"))

        return UsageSnapshot(
            balance=balance,
            current_bill=current_bill,
            general_data_total_mb=round(general_total, 2) if has_general else None,
            general_data_used_mb=round(general_used, 2) if has_general else None,
            general_data_remaining_mb=round(general_rem, 2) if has_general else None,
            directed_data_total_mb=round(directed_total, 2) if has_directed else None,
            directed_data_used_mb=round(directed_used, 2) if has_directed else None,
            directed_data_remaining_mb=round(directed_rem, 2) if has_directed else None,
            voice_total_min=round(voice_total, 1) if has_voice else None,
            voice_used_min=round(voice_used, 1) if has_voice else None,
            voice_remaining_min=round(voice_rem, 1) if has_voice else None,
            packages=packages,
            raw=data,
        )
