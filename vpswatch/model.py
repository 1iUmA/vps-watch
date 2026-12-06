"""数据模型：统一的 VPS 报价记录。"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional

# ---------------------------------------------------------------- 货币 / 周期

# 顺序敏感：C$ / HK$ 必须先于 $
_CURRENCY_RULES = [
    (re.compile(r"C\$|CA\$|CAD"), "CAD"),
    (re.compile(r"HK\$|HKD"), "HKD"),
    (re.compile(r"€|EUR"), "EUR"),
    (re.compile(r"£|GBP"), "GBP"),
    (re.compile(r"¥|￥|RMB|CNY|元"), "CNY"),
    (re.compile(r"\$|USD"), "USD"),
]

_AMOUNT_RE = re.compile(r"(?:C\$|CA\$|HK\$|[$€£¥￥])\s*([0-9][0-9,]*(?:\.[0-9]+)?)")

# 计费周期 -> 折算成一年的倍数
_CYCLE_MULTIPLIER = {
    "monthly": 12.0,
    "quarterly": 4.0,
    "semiannually": 2.0,
    "annually": 1.0,
    "biennially": 0.5,
    "triennially": 1.0 / 3.0,
}

_CYCLE_ZH = {
    "月付": "monthly",
    "季付": "quarterly",
    "半年付": "semiannually",
    "年付": "annually",
    "两年付": "biennially",
    "三年付": "triennially",
}

CYCLE_ZH_LABEL = {
    "monthly": "月付",
    "quarterly": "季付",
    "semiannually": "半年付",
    "annually": "年付",
    "biennially": "两年付",
    "triennially": "三年付",
}

STOCK_IN = "in"
STOCK_OUT = "out"
STOCK_UNKNOWN = "unknown"

STOCK_LABEL = {STOCK_IN: "有货", STOCK_OUT: "缺货", STOCK_UNKNOWN: "待核实"}


def detect_currency(text: str) -> Optional[str]:
    if not text:
        return None
    for pattern, code in _CURRENCY_RULES:
        if pattern.search(text):
            return code
    return None


def detect_cycle(text: str) -> Optional[str]:
    """从 "年付 C$50" / "Monthly" / "$3.99/月" 之类文本里识别周期。"""
    if not text:
        return None
    for zh, cyc in _CYCLE_ZH.items():
        if zh in text:
            return cyc
    low = text.lower()
    for cyc in ("monthly", "quarterly", "semiannually", "annually", "biennially", "triennially"):
        if cyc in low:
            return cyc
    if "/月" in text or "每月" in text:
        return "monthly"
    if "/年" in text:
        return "annually"
    return None


def detect_amount(text: str) -> Optional[float]:
    if not text:
        return None
    m = _AMOUNT_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def parse_mmdd_hhmm(text: str, now: Optional[datetime] = None) -> Optional[str]:
    """把 "12-06 18:50" 解析成 ISO 时间（自动补年份、处理跨年）。"""
    if not text:
        return None
    m = re.search(r"(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", text)
    if not m:
        return None
    now = now or datetime.now().astimezone()
    month, day, hour, minute = (int(x) for x in m.groups())
    try:
        dt = now.replace(month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return None
    # 页面上只写月日；如果算出来的时间比现在还晚一天以上，说明是去年
    if (dt - now).total_seconds() > 86400:
        try:
            dt = dt.replace(year=dt.year - 1)
        except ValueError:
            pass
    return dt.isoformat(timespec="seconds")


# ---------------------------------------------------------------- 记录本体


@dataclass
class Offer:
    merchant: str
    plan: str
    datacenter: str = ""
    region: str = ""
    specs: str = ""
    line: str = ""
    price_display: str = ""          # 原样展示，如 "$2.93/月"
    cycle: str = ""                  # monthly / annually ...
    amount: Optional[float] = None   # 该周期总价（原币）
    currency: str = ""               # USD / CAD / CNY ...
    annual_cny: Optional[float] = None
    monthly_cny: Optional[float] = None
    annualized: bool = False         # 年付价是否为按月价推算出来的
    stock: str = STOCK_UNKNOWN
    restock_count_30d: int = 0
    last_restock: Optional[str] = None
    sellout_hint: str = ""
    buy_url: str = ""
    merchant_slug: str = ""
    source: str = ""
    variant: str = ""
    seen_at: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        raw = f"{self.merchant_slug or self.merchant}|{self.plan}|{self.datacenter}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    def to_row(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        d.pop("extra", None)
        d.pop("seen_at", None)  # 入库时用 last_seen 表示
        return d

    # --- 展示辅助 ---
    @property
    def annual_cny_text(self) -> str:
        if self.annual_cny is None:
            return "—"
        prefix = "≈" if self.annualized else ""
        return f"{prefix}¥{self.annual_cny:,.0f}"

    @property
    def original_text(self) -> str:
        if self.amount is None:
            return self.price_display or "—"
        sym = {"USD": "$", "CAD": "C$", "HKD": "HK$", "EUR": "€", "GBP": "£", "CNY": "¥"}.get(
            self.currency, ""
        )
        cyc = CYCLE_ZH_LABEL.get(self.cycle, "")
        amt = f"{self.amount:,.2f}".rstrip("0").rstrip(".")
        return f"{cyc} {sym}{amt}".strip() if cyc else f"{sym}{amt}"

    def searchable(self) -> str:
        return " ".join(
            [self.merchant, self.plan, self.datacenter, self.region, self.specs, self.line, self.variant]
        ).lower()
