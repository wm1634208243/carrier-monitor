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


class ChinaMobileProvider(BaseCarrierProvider):
    """中国移动适配器。

    设计原则：
    1. 中国移动风控与 Session 失效策略最严格，推荐通过 Cookie / Token 注入维持登录态。
    2. 每次响应自动合并 Set-Cookie，并坚持固定 device_id 与 User-Agent。
    3. 一旦检测到鉴权失效，立即抛出 SessionExpiredError 并停止重试，由推送通知提醒人工续签。
    """

    BALANCE_URL = "https://shop.10086.cn/i/v1/fee/billinfo/{phone}"
    PLAN_URL = "https://shop.10086.cn/i/v1/fee/plan/{phone}"
    KEEP_ALIVE_URL = "https://shop.10086.cn/i/v1/auth/loginfo"

    async def fetch_usage(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Tuple[UsageSnapshot, Optional[SessionCredentials]]:
        if not session.cookie and not session.token:
            raise SessionExpiredError("中国移动缺少 Cookie 或 Token，请在 Web 面板中更新登录凭证")
        if not account.phone:
            raise ProviderError("中国移动查询需要填写手机号")

        updated_session = session.model_copy(deep=True)
        cookie_changed = False

        async with self._build_client(updated_session) as client:
            client.headers.setdefault("Referer", "https://shop.10086.cn/i/")
            if updated_session.token:
                client.headers.setdefault("Authorization", f"Bearer {updated_session.token}")

            # 1) 查询账单与余额
            try:
                bal_resp = await client.get(self.BALANCE_URL.format(phone=account.phone))
            except Exception as exc:
                raise ProviderError(f"移动账单接口请求失败: {exc}") from exc

            cookie_changed |= merge_response_cookies(updated_session, bal_resp)
            bal_data = self._parse_json_or_raise_auth(bal_resp, "移动账单")

            # 2) 查询套餐余量
            try:
                plan_resp = await client.get(self.PLAN_URL.format(phone=account.phone))
            except Exception as exc:
                raise ProviderError(f"移动套餐接口请求失败: {exc}") from exc

            cookie_changed |= merge_response_cookies(updated_session, plan_resp)
            plan_data = self._parse_json_or_raise_auth(plan_resp, "移动套餐")

        snapshot = self._normalize_snapshot(bal_data, plan_data)
        return snapshot, (updated_session if cookie_changed else None)

    async def keep_alive(
        self,
        account: AccountRecord,
        session: SessionCredentials,
    ) -> Optional[SessionCredentials]:
        if not session.cookie and not session.token:
            raise SessionExpiredError("中国移动缺少 Cookie/Token，无法保活")

        updated_session = session.model_copy(deep=True)
        async with self._build_client(updated_session) as client:
            client.headers.setdefault("Referer", "https://shop.10086.cn/i/")
            try:
                resp = await client.get(self.KEEP_ALIVE_URL)
            except Exception as exc:
                raise ProviderError(f"移动保活请求失败: {exc}") from exc

            changed = merge_response_cookies(updated_session, resp)
            self._parse_json_or_raise_auth(resp, "移动保活")
            return updated_session if changed else None

    @staticmethod
    def _parse_json_or_raise_auth(resp: Any, label: str) -> Dict[str, Any]:
        if resp.status_code in (401, 403):
            raise SessionExpiredError(f"{label}鉴权失败 (HTTP {resp.status_code})，请更新 Cookie/Token")

        text = (resp.text or "").strip()
        if "login" in str(resp.url).lower() and not text.startswith("{"):
            raise SessionExpiredError(f"{label}被重定向至登录页，登录态已失效")

        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderError(f"{label}返回非 JSON 响应 (HTTP {resp.status_code}): {text[:120]}") from exc

        ret_code = str(data.get("retCode", data.get("code", "")))
        ret_msg = str(data.get("retMsg", data.get("msg", "")))
        if ret_code in ("400001", "401", "403", "999999") or "未登录" in ret_msg or "超时" in ret_msg or "失效" in ret_msg:
            raise SessionExpiredError(f"{label}登录态已失效: {ret_msg or ret_code}")

        return data

    @staticmethod
    def _normalize_snapshot(bal_data: Dict[str, Any], plan_data: Dict[str, Any]) -> UsageSnapshot:
        inner_bal = bal_data.get("data") if isinstance(bal_data.get("data"), dict) else bal_data
        balance = _to_float(inner_bal.get("curFee") or inner_bal.get("balance") or inner_bal.get("totalBalance"))
        current_bill = _to_float(inner_bal.get("realFee") or inner_bal.get("currentFee"))

        inner_plan = plan_data.get("data") if isinstance(plan_data.get("data"), list) else []
        packages: List[DataPackageItem] = []
        general_total = general_used = general_rem = 0.0
        directed_total = directed_used = directed_rem = 0.0
        voice_total = voice_used = voice_rem = 0.0
        has_general = has_directed = has_voice = False

        for group in inner_plan:
            if not isinstance(group, dict):
                continue
            arr = group.get("arr") or group.get("items") or []
            for item in arr:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("mealName") or item.get("name") or "套餐资源")
                res_list = item.get("resInfos") or [item]
                for res in res_list:
                    if not isinstance(res, dict):
                        continue
                    unit = str(res.get("unit") or "").upper()
                    total = _to_float(res.get("totalMeal"))
                    used = _to_float(res.get("useMeal"))
                    rem = _to_float(res.get("leaveMeal"))

                    if unit in ("分钟", "MIN") or "语音" in name:
                        has_voice = True
                        voice_total += total or 0.0
                        voice_used += used or 0.0
                        voice_rem += rem if rem is not None else max(0.0, (total or 0.0) - (used or 0.0))
                        continue

                    factor = 1024.0 if unit == "GB" else (1.0 / 1024.0 if unit == "KB" else 1.0)
                    total_mb = round((total or 0.0) * factor, 2) if total is not None else None
                    used_mb = round((used or 0.0) * factor, 2) if used is not None else None
                    rem_mb = round((rem or 0.0) * factor, 2) if rem is not None else (
                        round(max(0.0, (total_mb or 0.0) - (used_mb or 0.0)), 2) if total_mb is not None else None
                    )

                    category = "directed" if ("定向" in name or "专属" in name) else "general"
                    if category == "directed":
                        has_directed = True
                        directed_total += total_mb or 0.0
                        directed_used += used_mb or 0.0
                        directed_rem += rem_mb or 0.0
                    else:
                        has_general = True
                        general_total += total_mb or 0.0
                        general_used += used_mb or 0.0
                        general_rem += rem_mb or 0.0

                    packages.append(
                        DataPackageItem(
                            name=name,
                            category=category,
                            total_mb=total_mb,
                            used_mb=used_mb,
                            remaining_mb=rem_mb,
                        )
                    )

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
            raw={"balance_resp": bal_data, "plan_resp": plan_data},
        )
