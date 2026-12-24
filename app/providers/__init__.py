from __future__ import annotations

from typing import Dict

from app.models import CarrierType
from app.providers.base import BaseCarrierProvider
from app.providers.mobile import ChinaMobileProvider
from app.providers.mock import MockCarrierProvider
from app.providers.telecom import ChinaTelecomProvider
from app.providers.unicom import ChinaUnicomProvider

_REGISTRY: Dict[CarrierType, BaseCarrierProvider] = {
    CarrierType.TELECOM: ChinaTelecomProvider(),
    CarrierType.UNICOM: ChinaUnicomProvider(),
    CarrierType.MOBILE: ChinaMobileProvider(),
    CarrierType.MOCK: MockCarrierProvider(),
}


def get_provider(carrier: CarrierType) -> BaseCarrierProvider:
    provider = _REGISTRY.get(carrier)
    if not provider:
        raise ValueError(f"Unsupported carrier: {carrier}")
    return provider
