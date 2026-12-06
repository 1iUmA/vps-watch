"""汇率：把 USD / CAD / EUR / GBP / HKD 折算成人民币，带缓存和兜底值。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from .fetch import FetchError, http_get

CACHE_KEY = "fx_rates"


def _cached(store, ttl_hours: float) -> dict[str, float] | None:
    raw = store.kv_get(CACHE_KEY)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    try:
        ts = datetime.fromisoformat(data["ts"])
    except (KeyError, ValueError):
        return None
    if datetime.now().astimezone() - ts > timedelta(hours=ttl_hours):
        return None
    return data.get("rates") or None


def get_rates(cfg: dict, store, force: bool = False) -> dict[str, float]:
    """返回 {币种: 每单位折合人民币}。失败时用 config 里的兜底值。"""
    fx_cfg = cfg.get("fx", {})
    ttl = float(fx_cfg.get("ttl_hours", 12))
    fallback = {k: float(v) for k, v in (fx_cfg.get("fallback") or {}).items()}
    fallback.setdefault("CNY", 1.0)

    if not force:
        cached = _cached(store, ttl)
        if cached:
            cached.setdefault("CNY", 1.0)
            return cached

    providers = fx_cfg.get("providers") or [fx_cfg.get("provider") or "https://api.frankfurter.dev/v1/latest?base=CNY"]
    for url in providers:
        try:
            payload = json.loads(http_get(url, timeout=8, retries=1))
            rates_raw = payload.get("rates") or {}
            if not rates_raw:
                raise ValueError("空汇率")
            # base=CNY：1 CNY = rates[X] 单位的 X  ->  X 折人民币 = 1 / rates[X]
            rates = {"CNY": 1.0}
            for code in ("USD", "CAD", "EUR", "GBP", "HKD", "JPY"):
                if code in rates_raw and float(rates_raw[code]) > 0:
                    rates[code] = round(1.0 / float(rates_raw[code]), 6)
            if len(rates) < 3:
                raise ValueError("汇率数据不完整")
            store.kv_set(
                CACHE_KEY, json.dumps({"ts": datetime.now().astimezone().isoformat(), "rates": rates})
            )
            return rates
        except (FetchError, ValueError, json.JSONDecodeError, TypeError):
            continue

    store.kv_set(
        CACHE_KEY, json.dumps({"ts": datetime.now().astimezone().isoformat(), "rates": fallback})
    )
    return fallback


def to_cny(amount: float | None, currency: str, rates: dict[str, float]) -> float | None:
    if amount is None:
        return None
    rate = rates.get((currency or "CNY").upper(), rates.get("CNY", 1.0))
    return round(amount * rate, 2)


CYCLE_MULT = {
    "monthly": 12.0,
    "quarterly": 4.0,
    "semiannually": 2.0,
    "annually": 1.0,
    "biennially": 0.5,
    "triennially": 1.0 / 3.0,
}


def enrich(offers, rates: dict[str, float]) -> None:
    """给 Offer 补上人民元年付价 / 月均价。"""
    for off in offers:
        if off.amount is None or not off.currency:
            continue
        if off.cycle and off.cycle in CYCLE_MULT:
            annual_original = off.amount * CYCLE_MULT[off.cycle]
            off.annualized = off.cycle != "annually"
        else:
            # 周期未知：按展示价（通常是月付价）推一年
            annual_original = off.amount * 12.0
            off.annualized = True
        annual = to_cny(annual_original, off.currency, rates)
        off.annual_cny = annual
        off.monthly_cny = round(annual / 12.0, 2) if annual is not None else None
