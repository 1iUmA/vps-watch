"""命令行入口：scan / run / report / deals / serve / test-email。"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from . import fx
from .config import load_config, resolve
from .fetch import FetchError, http_get
from .model import STOCK_IN, Offer
from .notify import dispatch, send_email
from .parse_vpsding import (
    merge_offers,
    parse_coupons,
    parse_offers,
    parse_restock_feed,
    strip_affiliate,
)
from .report import build_html, console_table, write_csv, write_json
from .rules import decide_alerts, in_budget_text
from .store import Store

__version__ = "1.0.0"


# ------------------------------------------------------------------ 核心流程


def scan_once(cfg: dict, store: Store, send: bool = True, verbose: bool = True,
              dry_run: bool = False, explain: bool = False, digest: bool = False) -> dict:
    started = datetime.now().astimezone()
    rates = fx.get_rates(cfg, store)
    pages = list(cfg["sources"].get("vpsding_pages") or []) + list(
        cfg["sources"].get("extra_pages") or []
    )
    raw_offers: list[Offer] = []
    coupons: list[dict] = []
    errors: list[str] = []

    for url in pages:
        try:
            page = http_get(url)
        except FetchError as exc:
            errors.append(f"{url}: {exc}")
            continue
        page_offers = parse_offers(page, url)
        if not page_offers:
            errors.append(f"{url}: 解析到 0 个套餐（页面结构可能变了）")
        raw_offers.extend(page_offers)
        coupons.extend(parse_coupons(page))

    feed: list[dict] = []
    if cfg["sources"].get("fetch_restock_feed") and cfg["sources"].get("restock_feed"):
        try:
            feed = parse_restock_feed(http_get(cfg["sources"]["restock_feed"]))
        except FetchError as exc:
            errors.append(f"补货时间线: {exc}")

    if not raw_offers:
        raise FetchError("所有数据源都没抓到内容：" + "；".join(errors))

    if cfg["sources"].get("strip_affiliate", True):
        for off in raw_offers:
            off.buy_url = strip_affiliate(off.buy_url)

    fx.enrich(raw_offers, rates)
    offers = merge_offers(raw_offers)

    first_run = store.offer_count() == 0 and not store.kv_get("seeded")
    changes = store.apply_snapshot(offers)
    fresh_coupons = store.upsert_coupons(coupons)
    if feed:
        store.replace_restock_feed(feed)
    store.kv_set("last_scan", datetime.now().astimezone().isoformat(timespec="seconds"))

    alerts = decide_alerts(changes, cfg, store, verbose=explain)
    if first_run:
        store.kv_set("seeded", "1")
    for c in fresh_coupons:
        store.add_event(
            "promo", f"coupon:{c['merchant_slug']}:{c['code']}",
            f"新优惠码 {c['merchant_slug']} {c['code']}（{c.get('note', '')[:40]}）",
        )

    note = ""
    if first_run:
        note = "这是首次运行的初始清单：目前符合你预算且在售的日本 VPS 就这些，之后只在补货/降价时通知你。"

    sent: dict = {}
    if alerts and send and not dry_run:
        max_items = int(cfg["notify"].get("max_items_per_mail", 25))
        sent = dispatch(alerts[:max_items], cfg, store, note=note)
    elif digest and send and not dry_run:
        # 日报模式：这一次没抓到补货，就发一份「当前行情摘要」，保证每天都有一条有用信息
        items, subject = build_digest(offers, cfg)
        if items:
            sent = dispatch(items, cfg, store,
                            note="定时行情摘要：在售的列在下面，没货的告诉你哪些在等。", subject=subject)
        elif verbose:
            print("\n  （行情摘要：预算内一款都没有，不发消息）")

    # ---- 落盘报表
    html_path = resolve(cfg, cfg["storage"]["report_html"])
    csv_path = resolve(cfg, cfg["storage"]["report_csv"])
    json_path = resolve(cfg, cfg["storage"]["latest_json"])
    os.makedirs(os.path.dirname(html_path) or ".", exist_ok=True)
    html_doc = build_html(
        offers, cfg, store.all_coupons(), store.restock_feed(80), store.recent_events(30),
        generated_at=started.isoformat(timespec="seconds"), fx_rates=rates,
    )
    with open(html_path, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    write_csv(offers, cfg, csv_path)
    write_json(offers, json_path, meta={"fx": rates, "errors": errors})

    in_stock = sum(1 for o in offers if o.stock == STOCK_IN)
    stats = {
        "offers": len(offers),
        "in_stock": in_stock,
        "changes": len(changes),
        "alerts": len(alerts),
        "errors": errors,
        "first_run": first_run,
        "sent": sent,
        "html": html_path,
        "csv": csv_path,
        "started": started.isoformat(timespec="seconds"),
    }

    if verbose:
        print(f"\n[{started.strftime('%Y-%m-%d %H:%M:%S')}] 抓取完成："
              f"{len(offers)} 款套餐（{in_stock} 款有货），状态变化 {len(changes)} 条，"
              f"待通知 {len(alerts)} 条")
        print(f"筛选：日本机房 · 年付 {in_budget_text(cfg)}")
        if errors:
            for e in errors:
                print(f"  ! {e}")

        from .report import build_rows

        hits = [r for r in build_rows(offers, cfg) if r["in_budget"] and r["offer"].stock == STOCK_IN]
        print(f"\n命中预算且现在有货：{len(hits)} 款")
        for i, r in enumerate(hits[:12], 1):
            off = r["offer"]
            print(f"  {i}. {off.merchant} {off.plan} | {off.datacenter} | {off.specs} | "
                  f"{off.annual_cny_text}/年")
            print(f"     {off.buy_url}")
        if not hits:
            cheap = [r for r in build_rows(offers, cfg) if r["in_budget"]]
            print("  （暂时没有同时在售的；命中预算但缺货的有 "
                  f"{len(cheap)} 款，补货就会通知你）")

        if alerts:
            print("\n需要通知的变化：")
            for a in alerts:
                off = a["offer"]
                print(f"  → [{a['kind']}] {off.merchant} {off.plan} "
                      f"{off.annual_cny_text}/年 {off.datacenter} {off.buy_url}")
        if sent:
            for ch, (ok, err) in sent.items():
                print(f"  通知通道 {ch}: {'成功' if ok else '失败 ' + err}")
        elif alerts and not cfg["notify"]["email"].get("enabled") and not cfg["notify"]["webhook"].get("enabled"):
            print("\n  （提醒通道还没配置，所以只打印在这里。配置邮件见 README 的「3 分钟配好邮件通知」）")
        print(f"\n全部套餐（✔=命中预算 ★=重点关注）：")
        print(console_table(offers, cfg))
        print(f"\n面板：{html_path}")
    return stats


def build_digest(offers: list[Offer], cfg: dict) -> tuple[list[dict], str]:
    """把「现在有货且在预算内」和「在预算内但缺货」各挑几条，组成一条行情摘要。"""
    from .report import build_rows

    rows = build_rows(offers, cfg)
    in_stock = [r["offer"] for r in rows if r["in_budget"] and r["offer"].stock == STOCK_IN]
    waiting = [r["offer"] for r in rows if r["in_budget"] and r["offer"].stock != STOCK_IN]

    items = [{"kind": "digest", "offer": o, "prev": {}} for o in in_stock[:8]]
    items += [{"kind": "waiting", "offer": o, "prev": {}} for o in waiting[:6]]

    if in_stock:
        cheapest = min(o.annual_cny for o in in_stock if o.annual_cny is not None)
        subject = f"[VPS行情] {len(in_stock)} 款在售，最低 ¥{cheapest:.0f}/年"
    else:
        subject = f"[VPS行情] 暂无在售，{len(waiting)} 款在等补货"
    if not items:  # 连等待的都没有
        items = [{"kind": "waiting", "offer": o, "prev": {}} for o in []]
    return items, subject


def run_loop(cfg: dict, store: Store, interval: int, once: bool = False) -> None:
    while True:
        try:
            scan_once(cfg, store)
        except FetchError as exc:
            print(f"[{datetime.now():%H:%M:%S}] 抓取失败，稍后重试：{exc}", file=sys.stderr)
        except Exception:  # noqa: BLE001 - 常驻进程不能因为一次异常退出
            print(f"[{datetime.now():%H:%M:%S}] 未预期错误：", file=sys.stderr)
            traceback.print_exc()
        if once:
            return
        print(f"…… 休眠 {interval} 秒后重试（Ctrl+C 停止）")
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已停止。")
            return


# ------------------------------------------------------------------ 子命令


def cmd_scan(args, cfg: dict) -> int:
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    try:
        scan_once(cfg, store, send=not args.no_notify, dry_run=args.dry_run,
                  explain=getattr(args, "verbose", False),
                  digest=getattr(args, "digest", False))
    finally:
        store.close()
    return 0


def cmd_run(args, cfg: dict) -> int:
    interval = int(args.interval or cfg["schedule"]["interval_seconds"])
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    print(f"监控启动：每 {interval} 秒抓一次 · 预算 {in_budget_text(cfg)} · Ctrl+C 停止")
    try:
        run_loop(cfg, store, interval, once=args.once)
    finally:
        store.close()
    return 0


def cmd_report(args, cfg: dict) -> int:
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    offers = _offers_from_store(store)
    if not offers:
        print("数据库还是空的，先跑一次：python -m vpswatch scan")
        return 1
    rates = fx.get_rates(cfg, store)
    html_doc = build_html(
        offers, cfg, store.all_coupons(), store.restock_feed(80), store.recent_events(30), fx_rates=rates
    )
    path = resolve(cfg, cfg["storage"]["report_html"])
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    print(f"面板已生成：{path}")
    store.close()
    return 0


def cmd_deals(args, cfg: dict) -> int:
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    offers = _offers_from_store(store)
    if not offers:
        print("数据库还是空的，先跑一次：python -m vpswatch scan")
        return 1
    if args.min is not None:
        cfg["filters"]["min_annual_cny"] = args.min
    if args.max is not None:
        cfg["filters"]["max_annual_cny"] = args.max
    print(console_table(offers, cfg, only_stock=args.in_stock))
    hits = [o for o in build_rows_for(cfg, offers) if o["in_budget"] and (o["offer"].stock == STOCK_IN or not args.in_stock)]
    if hits:
        print(f"\n命中 {in_budget_text(cfg)} 的套餐（共 {len(hits)}）：")
        for h in hits:
            off = h["offer"]
            print(f"  · {off.merchant} {off.plan} | {off.datacenter} | {off.specs} | "
                  f"{off.annual_cny_text}/年 | {off.buy_url}")
    store.close()
    return 0


def build_rows_for(cfg: dict, offers):
    from .report import build_rows

    return build_rows(offers, cfg)


def cmd_test_email(args, cfg: dict) -> int:
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    offers = _offers_from_store(store)
    store.close()
    demo = [o for o in offers if o.stock == STOCK_IN][:3] or offers[:3]
    items = [{"kind": "restock", "offer": o, "prev": {}} for o in demo]
    if not items:
        dummy = Offer(
            merchant="Vmiss", plan="JP.TKY.IIJ.Basic", datacenter="日本 · 东京",
            specs="1核 / 1GB / 10GB / 500GB", line="IIJ", annual_cny=234.0,
            monthly_cny=19.5, buy_url="https://app.vmiss.com/cart.php?gid=10",
            stock=STOCK_IN, restock_count_30d=1,
        )
        items = [{"kind": "restock", "offer": dummy, "prev": {}}]
    from .notify import build_bodies, build_subject

    subject = "测试：" + build_subject(items, cfg)
    text, html_doc = build_bodies(items, cfg, extra_note="这是一封测试邮件，收到说明配置正确。")
    ok, err = send_email(cfg, subject, text, html_doc)
    print("邮件发送成功 ✅" if ok else f"邮件发送失败 ❌ {err}")
    return 0 if ok else 2


def cmd_serve(args, cfg: dict) -> int:
    data_dir = os.path.dirname(resolve(cfg, cfg["storage"]["report_html"]))
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    interval = int(args.interval or cfg["schedule"]["interval_seconds"])

    def worker():
        run_loop(cfg, store, interval)

    if not args.no_scan:
        threading.Thread(target=worker, daemon=True).start()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=data_dir, **kw)

        def do_GET(self):  # noqa: N802
            if self.path in ("/", ""):
                self.path = "/deals.html"
            # 只给看报表，数据库文件不对外（虽然也只监听本机）
            if self.path.lower().endswith((".db", ".sqlite", ".sqlite3")):
                self.send_error(404)
                return
            return super().do_GET()

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            super().end_headers()

        def log_message(self, fmt, *a):  # 安静一点
            pass

    port = int(args.port or 8777)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"面板已启动：http://127.0.0.1:{port}/  （每 {interval} 秒自动刷新数据，Ctrl+C 停止）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        server.server_close()
        store.close()
    return 0


def cmd_test_push(args, cfg: dict) -> int:
    """发一条测试推送，验证 Bark / Server酱 / PushPlus / 自定义 webhook 是否通。"""
    store = Store(resolve(cfg, cfg["storage"]["db"]))
    offers = _offers_from_store(store)
    store.close()
    demo = [o for o in offers if o.stock == STOCK_IN][:3] or offers[:3]
    items = [{"kind": "restock", "offer": o, "prev": {}} for o in demo]
    if not items:
        dummy = Offer(
            merchant="Vmiss", plan="JP.TKY.IIJ.Basic", datacenter="日本 · 东京",
            specs="1核 / 1GB / 10GB / 500GB", line="IIJ", annual_cny=234.0,
            monthly_cny=19.5, buy_url="https://app.vmiss.com/cart.php?gid=10",
            stock=STOCK_IN, restock_count_30d=1,
        )
        items = [{"kind": "restock", "offer": dummy, "prev": {}}]

    from .notify import build_bodies, build_subject, send_webhook

    webhook = cfg.get("notify", {}).get("webhook", {})
    if not webhook.get("enabled") or not webhook.get("url"):
        print("推送通道还没配：先双击 setup_push.bat")
        return 1
    subject = "【测试】" + build_subject(items, cfg)
    text, _html = build_bodies(items, cfg, extra_note="这是一条测试推送，收到说明配置正确。")
    ok, err = send_webhook(cfg, subject, text)
    print(f"推送通道 {webhook.get('type')}：" + ("发送成功 ✅" if ok else f"失败 ❌ {err}"))
    return 0 if ok else 2


def _offers_from_store(store: Store) -> list[Offer]:
    from dataclasses import fields

    names = {f.name for f in fields(Offer)}
    out = []
    for row in store.all_offers():
        kwargs = {k: v for k, v in row.items() if k in names}
        if kwargs.get("annualized") is not None:
            kwargs["annualized"] = bool(kwargs["annualized"])
        try:
            out.append(Offer(**kwargs))
        except TypeError:
            continue
    return out


# ------------------------------------------------------------------ 入口


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="vpswatch", description="便宜日本 VPS 监控 + 补货邮件提醒"
    )
    p.add_argument("--config", default="config.json", help="配置文件路径（默认 config.json）")
    p.add_argument("--version", action="version", version=f"vps-watch {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("scan", help="抓一次，更新数据库和面板，按需发通知")
    s.add_argument("--no-notify", action="store_true", help="只抓不发通知")
    s.add_argument("--dry-run", action="store_true", help="不发通知（等同 --no-notify，兼容用）")
    s.add_argument("-v", "--verbose", action="store_true", help="逐个说明为什么跳过某款套餐")
    s.add_argument("--digest", action="store_true",
                   help="这一次没抓到补货时，也发一份「当前行情摘要」（日报模式）")
    s.set_defaults(func=cmd_scan)

    r = sub.add_parser("run", help="常驻监控（默认每 5 分钟）")
    r.add_argument("--interval", type=int, help="抓取间隔秒数")
    r.add_argument("--once", action="store_true", help="只跑一轮")
    r.set_defaults(func=cmd_run)

    sub.add_parser("report", help="用数据库里的数据重新生成面板").set_defaults(func=cmd_report)

    d = sub.add_parser("deals", help="在终端列出候选套餐")
    d.add_argument("--min", type=float, help="最低年付人民币")
    d.add_argument("--max", type=float, help="最高年付人民币")
    d.add_argument("--in-stock", action="store_true", help="只看有货")
    d.set_defaults(func=cmd_deals)

    sv = sub.add_parser("serve", help="启动本地面板 + 后台监控")
    sv.add_argument("--port", type=int, default=8777)
    sv.add_argument("--interval", type=int, help="抓取间隔秒数")
    sv.add_argument("--no-scan", action="store_true", help="只展示，不抓取")
    sv.set_defaults(func=cmd_serve)

    sub.add_parser("test-email", help="发一封测试邮件").set_defaults(func=cmd_test_email)
    sub.add_parser("test-push", help="发一条测试推送（Bark/Server酱/PushPlus）").set_defaults(func=cmd_test_push)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0
    cfg = load_config(args.config)
    try:
        return args.func(args, cfg)
    except FetchError as exc:
        print(f"抓取失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
