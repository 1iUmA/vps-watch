"""筛选与告警判定：哪些算「便宜好用的日本 VPS」，什么时候该吵醒你。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Iterable

from .model import Offer, STOCK_IN

KIND_LABEL = {
    "restock": "补货",
    "restock_missed": "刚补过·已售罄",
    "new": "新收录",
    "price_drop": "降价",
    "soldout": "售罄",
    "price_up": "涨价",
    "digest": "在售",
    "waiting": "等补货",
}


def region_match(off: Offer, cfg: dict) -> bool:
    regions = [r.lower() for r in (cfg.get("filters", {}).get("regions") or [])]
    if not regions:
        return True
    hay = off.searchable()
    return any(r in hay for r in regions)


def match_filter(off: Offer, cfg: dict) -> tuple[bool, str]:
    """是否命中用户的选品条件（地区 + 价格带 + 排除词）。"""
    f = cfg.get("filters", {})

    if not region_match(off, cfg):
        return False, "地区不符"

    for kw in f.get("exclude_keywords") or []:
        if kw and kw.lower() in hay:
            return False, f"含排除词 {kw}"

    if off.annual_cny is None:
        if f.get("require_price", True):
            return False, "价格未知"
        return True, ""

    lo = f.get("min_annual_cny")
    hi = f.get("max_annual_cny")
    if lo is not None and off.annual_cny < float(lo):
        return False, f"低于 ¥{lo}/年"
    if hi is not None and off.annual_cny > float(hi):
        return False, f"高于 ¥{hi}/年"
    return True, ""


def in_budget_text(cfg: dict) -> str:
    f = cfg.get("filters", {})
    lo, hi = f.get("min_annual_cny"), f.get("max_annual_cny")
    if lo is None and hi is None:
        return "不限预算"
    return f"¥{lo or 0}–¥{hi or '∞'}/年"


def is_watched_plan(off: Offer, cfg: dict) -> bool:
    """always_alert_plans：即使价格超预算也盯着（比如 Vmiss 的 JP.*.Basic）。"""
    name = f"{off.merchant} {off.plan} {off.datacenter}".lower()
    return any(p.lower() in name for p in (cfg.get("always_alert_plans") or []))


def decide_alerts(changes: Iterable[dict], cfg: dict, store, verbose: bool = False) -> list[dict]:
    """把状态变化过滤成「值得发消息」的清单。"""
    ncfg = cfg.get("notify", {})
    cooldowns = ncfg.get("cooldown_minutes", {})
    out: list[dict] = []
    for ch in changes:
        kind = ch["kind"]
        off: Offer = ch["offer"]
        if kind not in ("restock", "price_drop", "new", "restock_missed"):
            continue

        matched, reason = match_filter(off, cfg)
        watched = is_watched_plan(off, cfg)
        if not matched and not watched:
            if verbose:
                print(f"  · 跳过 {off.merchant} {off.plan}：{reason}")
            continue
        # 缺货的东西通知了也没用，统一要求「现在是有的」；
        # 但「刚补过又卖完」这种，本来就是缺货状态，要放行
        if kind != "restock_missed" and off.stock != STOCK_IN:
            if verbose:
                print(f"  · 跳过 {off.merchant} {off.plan}：当前无货")
            continue

        minutes = float(cooldowns.get(kind, 60))
        last = store.last_alert_ts(kind, off.key)
        if last:
            try:
                last_dt = datetime.fromisoformat(last)
                if datetime.now().astimezone() - last_dt < timedelta(minutes=minutes):
                    if verbose:
                        print(f"  · 冷却中，跳过 {off.merchant} {off.plan}")
                    continue
            except ValueError:
                pass

        out.append({"kind": kind, "offer": off, "prev": ch, "watched_only": not matched})
    return out
