"""SQLite 存储：报价快照、状态变化、优惠码、补货时间线、汇率缓存。"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from typing import Iterable, Optional

from .model import Offer, STOCK_IN

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    key             TEXT PRIMARY KEY,
    merchant        TEXT, merchant_slug TEXT, plan TEXT, datacenter TEXT, region TEXT,
    specs           TEXT, line TEXT, price_display TEXT, cycle TEXT, amount REAL,
    currency        TEXT, annual_cny REAL, monthly_cny REAL, annualized INTEGER,
    stock           TEXT, restock_count_30d INTEGER, last_restock TEXT, sellout_hint TEXT,
    buy_url         TEXT, source TEXT, variant TEXT,
    first_seen      TEXT, last_seen TEXT, last_stock TEXT,
    min_annual_cny  REAL, price_changed_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT, kind TEXT, key TEXT, message TEXT, payload TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT, kind TEXT, key TEXT, subject TEXT, ok INTEGER, error TEXT
);
CREATE TABLE IF NOT EXISTS coupons (
    merchant_slug TEXT, code TEXT, note TEXT, expires TEXT, expires_guessed INTEGER,
    posted TEXT, plans_regex TEXT, source_url TEXT, claim_url TEXT,
    first_seen TEXT, PRIMARY KEY (merchant_slug, code)
);
CREATE TABLE IF NOT EXISTS restock_feed (
    when_iso TEXT, merchant TEXT, merchant_slug TEXT, plan TEXT, region TEXT,
    price TEXT, note TEXT, PRIMARY KEY (when_iso, merchant, plan)
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=15)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---------------------------------------------------------------- kv
    def kv_get(self, k: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else default

    def kv_set(self, k: str, v: str) -> None:
        self.conn.execute(
            "INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v)
        )
        self.conn.commit()

    # ---------------------------------------------------------------- offers
    def apply_snapshot(self, offers: Iterable[Offer], ts: str | None = None) -> list[dict]:
        """写入本轮快照，返回状态变化列表。

        kind: new（首次见到） / restock（缺->有） / soldout（有->缺）
              / price_drop（年付价跌了>=5%） / price_up
        """
        ts = ts or now_iso()
        changes: list[dict] = []
        for off in offers:
            off.seen_at = ts
            prev = self.conn.execute(
                "SELECT stock, annual_cny, min_annual_cny, first_seen, last_restock FROM offers WHERE key=?",
                (off.key,),
            ).fetchone()

            min_price = off.annual_cny
            if prev:
                if prev["min_annual_cny"] is not None:
                    min_price = min(prev["min_annual_cny"], off.annual_cny or prev["min_annual_cny"])
                prev_stock = prev["stock"]
                if prev_stock != STOCK_IN and off.stock == STOCK_IN:
                    changes.append({"kind": "restock", "offer": off, "prev_stock": prev_stock})
                elif prev_stock == STOCK_IN and off.stock != STOCK_IN:
                    changes.append({"kind": "soldout", "offer": off, "prev_stock": prev_stock})
                if (
                    prev["annual_cny"]
                    and off.annual_cny
                    and off.annual_cny < prev["annual_cny"] * 0.95
                ):
                    changes.append(
                        {"kind": "price_drop", "offer": off, "prev_price": prev["annual_cny"]}
                    )
                elif (
                    prev["annual_cny"]
                    and off.annual_cny
                    and off.annual_cny > prev["annual_cny"] * 1.05
                ):
                    changes.append(
                        {"kind": "price_up", "offer": off, "prev_price": prev["annual_cny"]}
                    )
                # 漏报兜底：定时任务跑晚了，货已经卖完，但页面上「上次补货」的时间变了。
                # 这种情况也告诉你「刚补过、已售罄」，而不是一片安静。
                if (
                    prev["last_restock"]
                    and off.last_restock
                    and prev["last_restock"] != off.last_restock
                    and off.stock != STOCK_IN
                ):
                    changes.append(
                        {"kind": "restock_missed", "offer": off, "prev_last": prev["last_restock"]}
                    )
            else:
                changes.append({"kind": "new", "offer": off, "prev_stock": None})

            row = off.to_row()
            row.update(
                {
                    "last_seen": ts,
                    "last_stock": off.stock,
                    "first_seen": prev["first_seen"] if prev else ts,
                    "min_annual_cny": min_price,
                    "price_changed_at": ts,
                }
            )
            cols = list(row.keys())
            placeholders = ",".join("?" for _ in cols)
            updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != "key")
            self.conn.execute(
                f"INSERT INTO offers({','.join(cols)}) VALUES({placeholders}) "
                f"ON CONFLICT(key) DO UPDATE SET {updates}",
                [row[c] for c in cols],
            )
        self.conn.commit()
        for ch in changes:
            self.add_event(ch["kind"], ch["offer"].key, self._describe(ch))
        return changes

    @staticmethod
    def _describe(ch: dict) -> str:
        off: Offer = ch["offer"]
        base = f"{off.merchant} {off.plan}（{off.datacenter or '—'}）{off.annual_cny_text}/年"
        if ch["kind"] == "restock":
            return f"{base} 补货了！"
        if ch["kind"] == "soldout":
            return f"{base} 已售罄"
        if ch["kind"] == "price_drop":
            return f"{base} 降价（原 ≈¥{ch['prev_price']:.0f}）"
        if ch["kind"] == "price_up":
            return f"{base} 涨价（原 ≈¥{ch['prev_price']:.0f}）"
        if ch["kind"] == "restock_missed":
            return f"{base} 刚补过货但已售罄（上次补货 {ch['prev_last'][5:16].replace('T', ' ')} → 现在）"
        return f"{base} 新收录"

    def add_event(self, kind: str, key: str, message: str, payload: dict | None = None, ts: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO events(ts,kind,key,message,payload) VALUES(?,?,?,?,?)",
            (ts or now_iso(), kind, key, message, json.dumps(payload or {}, ensure_ascii=False)),
        )
        self.conn.commit()

    def recent_events(self, limit: int = 40, kinds: tuple[str, ...] = ("restock", "price_drop", "new")) -> list[dict]:
        q = "SELECT * FROM events WHERE kind IN (%s) ORDER BY id DESC LIMIT ?" % ",".join("?" for _ in kinds)
        rows = self.conn.execute(q, (*kinds, limit)).fetchall()
        return [dict(r) for r in rows]

    def all_offers(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM offers").fetchall()]

    def get_offer(self, key: str) -> Optional[dict]:
        row = self.conn.execute("SELECT * FROM offers WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def offer_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) c FROM offers").fetchone()["c"]

    def prune_offers(self, days: int = 60) -> int:
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        cur = self.conn.execute("DELETE FROM offers WHERE last_seen < ?", (cutoff,))
        self.conn.commit()
        return cur.rowcount

    # ---------------------------------------------------------------- coupons
    def upsert_coupons(self, coupons: list[dict]) -> list[dict]:
        """返回本轮新出现的优惠码。"""
        fresh: list[dict] = []
        for c in coupons:
            exists = self.conn.execute(
                "SELECT 1 FROM coupons WHERE merchant_slug=? AND code=?",
                (c["merchant_slug"], c["code"]),
            ).fetchone()
            if not exists:
                fresh.append(c)
            self.conn.execute(
                """INSERT INTO coupons(merchant_slug,code,note,expires,expires_guessed,posted,
                       plans_regex,source_url,claim_url,first_seen)
                   VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(merchant_slug,code) DO UPDATE SET
                       note=excluded.note, expires=excluded.expires, posted=excluded.posted,
                       source_url=excluded.source_url, claim_url=excluded.claim_url""",
                (
                    c["merchant_slug"], c["code"], c.get("note", ""), c.get("expires"),
                    1 if c.get("expires_guessed") else 0, c.get("posted", ""),
                    c.get("plans_regex", ""), c.get("source_url", ""), c.get("claim_url", ""),
                    now_iso(),
                ),
            )
        self.conn.commit()
        return fresh

    def all_coupons(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM coupons ORDER BY merchant_slug, code")]

    # ---------------------------------------------------------------- restock feed
    def replace_restock_feed(self, items: list[dict]) -> None:
        self.conn.execute("DELETE FROM restock_feed")
        for it in items:
            self.conn.execute(
                """INSERT OR IGNORE INTO restock_feed(when_iso,merchant,merchant_slug,plan,region,price,note)
                   VALUES(?,?,?,?,?,?,?)""",
                (
                    it.get("when") or "", it.get("merchant", ""), it.get("merchant_slug", ""),
                    it.get("plan", ""), it.get("region", ""), it.get("price", ""), it.get("note", ""),
                ),
            )
        self.conn.commit()

    def restock_feed(self, limit: int = 60) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM restock_feed ORDER BY when_iso DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- alerts
    def log_alert(self, kind: str, key: str, subject: str, ok: bool, error: str = "") -> None:
        self.conn.execute(
            "INSERT INTO alerts(ts,kind,key,subject,ok,error) VALUES(?,?,?,?,?,?)",
            (now_iso(), kind, key, subject, 1 if ok else 0, error),
        )
        self.conn.commit()

    def last_alert_ts(self, kind: str, key: str) -> Optional[str]:
        row = self.conn.execute(
            "SELECT ts FROM alerts WHERE kind=? AND key=? AND ok=1 ORDER BY id DESC LIMIT 1",
            (kind, key),
        ).fetchone()
        return row["ts"] if row else None

    def alerts_since(self, ts: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM alerts WHERE ts>=? ORDER BY id DESC", (ts,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        self.conn.close()
