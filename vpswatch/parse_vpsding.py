"""解析 VPS叮（vpsding.com）的库存页 / 补货时间线 / 优惠码。

页面结构（2026-12 版）：每款套餐一行 <tr>，7 个 <td>：
  0 套餐名（含商家链接、变体、补货统计）  1 机房  2 配置  3 线路
  4 价格（月均价 + 周期总价）  5 库存  6 购买链接（data-* 属性里带周期和总价）
"""
from __future__ import annotations

import html as html_lib
import json
import re
from typing import Iterable

from .model import (
    Offer,
    STOCK_IN,
    STOCK_OUT,
    STOCK_UNKNOWN,
    detect_amount,
    detect_currency,
    detect_cycle,
    parse_mmdd_hhmm,
)

_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_SMALL_H_RE = re.compile(r'<small class="h">(.*?)</small>', re.S)
_SMALL_RE = re.compile(r"<small[^>]*>(.*?)</small>", re.S)
_LINK_RE = re.compile(r'<a href="/([a-z0-9][a-z0-9._-]*)/"[^>]*>([^<]+)</a>', re.S)
_ATTR_RE = re.compile(r'data-(m|n|pn|cyc|pt)="([^"]*)"')


def _text(fragment: str) -> str:
    txt = re.sub(r"<[^>]+>", "", fragment or "")
    txt = html_lib.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _stock_from_cell(cell: str) -> str:
    if "有货" in cell:
        return STOCK_IN
    if "缺货" in cell or "售罄" in cell or "无货" in cell:
        return STOCK_OUT
    return STOCK_UNKNOWN


def _parse_restock_note(note: str) -> tuple[int, str | None, str]:
    """'近 30 天补货 1 次 · 上次 11-09 00:12 · 一般 4 天卖完' -> (1, iso, '4 天')"""
    count = 0
    m = re.search(r"补货\s*(\d+)\s*次", note)
    if m:
        count = int(m.group(1))
    last = None
    m = re.search(r"上次\s*([0-9]{1,2}-[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2})", note)
    if m:
        last = parse_mmdd_hhmm(m.group(1))
    sellout = ""
    m = re.search(r"一般\s*([^·]*?卖完[^·]*)", note)
    if m:
        sellout = m.group(1).strip()
    return count, last, sellout


def parse_offers(page_html: str, source_url: str = "") -> list[Offer]:
    """从库存页面 HTML 中解析出所有套餐。"""
    offers: list[Offer] = []
    for row in _ROW_RE.findall(page_html):
        tds = _TD_RE.findall(row)
        if len(tds) < 7:
            continue
        name_cell, region_cell, spec_cell, line_cell, price_cell, stock_cell, buy_cell = tds[:7]

        link = _LINK_RE.search(name_cell)
        merchant_slug = link.group(1) if link else ""
        merchant = _text(link.group(2)) if link else _text(name_cell).split(" · ")[0]

        smalls = _SMALL_RE.findall(name_cell)
        variant = _text(smalls[0]) if smalls and "补货" not in _text(smalls[0]) else ""
        note_m = _SMALL_H_RE.search(name_cell)
        note = _text(note_m.group(1)) if note_m else ""

        plain = _SMALL_H_RE.sub("", name_cell)
        plain = _SMALL_RE.sub("", plain)
        plain = re.sub(r"<a [^>]*>.*?</a>", "", plain, flags=re.S)
        plan = _text(plain).lstrip("· ").strip()
        if not plan:
            plan = variant or "(未命名套餐)"

        # --- 价格：优先用购买链接上的 data-pt / data-cyc（最准） ---
        attrs = {k: html_lib.unescape(v) for k, v in _ATTR_RE.findall(buy_cell)}
        price_small = _text(_SMALL_RE.search(price_cell).group(1)) if _SMALL_RE.search(price_cell) else ""
        price_display = _text(_SMALL_RE.sub("", price_cell))

        cycle_total_text = attrs.get("pt") or price_small
        cycle = detect_cycle(attrs.get("cyc", "")) or detect_cycle(cycle_total_text) or detect_cycle(
            price_display
        )
        amount = detect_amount(cycle_total_text)
        currency = detect_currency(cycle_total_text)
        if amount is None or currency is None:
            amount = detect_amount(price_display)
            currency = detect_currency(price_display) or currency
        # 月付展示价（"$3.99/月"）优先级低，只在没有周期总价时兜底
        if amount is None:
            amount = detect_amount(price_display)

        buy_url = ""
        m = re.search(r'href="([^"]+)"', buy_cell)
        if m:
            buy_url = html_lib.unescape(m.group(1))

        restock_count, last_restock, sellout = _parse_restock_note(note)

        offers.append(
            Offer(
                merchant=merchant,
                plan=plan,
                datacenter=_text(region_cell),
                region=_text(region_cell),
                specs=_text(spec_cell),
                line=_text(line_cell),
                price_display=price_display,
                cycle=cycle or "",
                amount=amount,
                currency=currency or "",
                stock=_stock_from_cell(stock_cell),
                restock_count_30d=restock_count,
                last_restock=last_restock,
                sellout_hint=sellout,
                buy_url=buy_url,
                merchant_slug=merchant_slug,
                source=source_url,
                variant=variant,
            )
        )
    return offers


def parse_coupons(page_html: str) -> list[dict]:
    """页面内嵌的 window.VD_COUPONS：{商家: [{code,note,expires,posted,sourceUrl,plans...}]}"""
    m = re.search(r"window\.VD_COUPONS=(\{.*?\})</script>", page_html, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []

    out: list[dict] = []
    for slug, items in data.items():
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict) or not it.get("code"):
                continue
            out.append(
                {
                    "merchant_slug": slug,
                    "code": str(it.get("code", "")).strip(),
                    "note": re.sub(r"\s+", " ", str(it.get("note", ""))).strip(),
                    "expires": it.get("expires"),
                    "expires_guessed": bool(it.get("expiresGuessed")),
                    "posted": it.get("posted"),
                    "plans_regex": it.get("plans"),
                    "source_url": it.get("sourceUrl") or it.get("claim") or "",
                    "claim_url": it.get("claim") or "",
                }
            )
    return out


_LI_RE = re.compile(r"<li>(.*?)</li>", re.S)
_FEED_RE = re.compile(
    r"([0-9]{1,2}-[0-9]{1,2}\s+[0-9]{1,2}:[0-9]{2})\s*·\s*"
    r'<a href="/([a-z0-9][a-z0-9._-]*)/"[^>]*>([^<]+)</a>\s*(.*)$',
    re.S,
)


def parse_restock_feed(page_html: str) -> list[dict]:
    """解析「补货时间线」：时间 / 商家 / 套餐 / 地区 / 卖完速度。"""
    out: list[dict] = []
    for li in _LI_RE.findall(page_html):
        m = _FEED_RE.search(li)
        if not m:
            continue
        when, slug, merchant, rest = m.groups()
        rest_txt = _text(rest)
        region = ""
        rm = re.search(r"（([^，）]+)，", rest_txt)
        if rm:
            region = rm.group(1).strip()
        plan = re.split(r"（", rest_txt, 1)[0].strip()
        note = ""
        nm = re.search(r"补货[，,]\s*(.*)$", rest_txt)
        if nm:
            note = nm.group(1).strip()
        price = ""
        pm = re.search(r"([$€£¥C]{1,2}[\d.,]+/月)", rest_txt)
        if pm:
            price = pm.group(1)
        out.append(
            {
                "when": parse_mmdd_hhmm(when),
                "when_raw": when,
                "merchant_slug": slug,
                "merchant": _text(merchant),
                "plan": plan,
                "region": region,
                "price": price,
                "note": note,
                "sold_out_fast": "分钟" in note or "秒" in note,
            }
        )
    return out


def merge_offers(offers: Iterable[Offer]) -> list[Offer]:
    """多个页面可能重复收录同一款，保留信息更全的那条。"""
    best: dict[str, Offer] = {}
    for off in offers:
        k = off.key
        if k not in best:
            best[k] = off
            continue
        cur = best[k]
        if _score(off) > _score(cur):
            best[k] = off
        else:
            # 互补信息
            if not cur.last_restock and off.last_restock:
                cur.last_restock = off.last_restock
                cur.restock_count_30d = max(cur.restock_count_30d, off.restock_count_30d)
            if not cur.sellout_hint and off.sellout_hint:
                cur.sellout_hint = off.sellout_hint
    return list(best.values())


def _score(off: Offer) -> int:
    s = 0
    if off.amount is not None:
        s += 2
    if off.cycle:
        s += 2
    if off.currency:
        s += 1
    if off.stock != STOCK_UNKNOWN:
        s += 1
    if off.buy_url:
        s += 1
    return s


_AFF_KEYS = {"aff", "affs", "affid", "ref", "referral_code", "clickid", "affiliate"}


def _clean_query(query: str) -> str:
    parts = []
    for piece in query.split("&"):
        if not piece:
            continue
        key = piece.split("=", 1)[0].lower()
        if key in _AFF_KEYS:
            continue
        parts.append(piece)
    return "&".join(parts)


def strip_affiliate(url: str) -> str:
    """去掉购买链接里的推广参数，保留 gid/pid 这些必需的参数。

    WHMCS 的 aff.php?aff=xxx&gid=N 是推广跳转，去掉 aff 会失效，
    所以带 gid 的统一改写成 cart.php?gid=N；只有 pid 的猜不出目标地址，原样保留。
    """
    if not url:
        return url
    path, _sep, query = url.partition("?")
    if path.lower().endswith("aff.php"):
        if "gid=" in query:
            new_path = path[: -len("aff.php")] + "cart.php"
            cleaned = _clean_query(query)
            return f"{new_path}?{cleaned}" if cleaned else new_path
        return url
    cleaned = _clean_query(query)
    return f"{path}?{cleaned}" if cleaned else path
