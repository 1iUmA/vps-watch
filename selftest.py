"""自检脚本：不联网，验证解析 / 汇率 / 状态变化 / 通知判定。

运行：python selftest.py
"""
from __future__ import annotations

import sys
import traceback

from vpswatch.config import deep_merge, DEFAULTS
from vpswatch.fx import enrich, to_cny
from vpswatch.model import Offer, detect_amount, detect_cycle, detect_currency, parse_mmdd_hhmm
from vpswatch.parse_vpsding import parse_coupons, parse_offers, parse_restock_feed, strip_affiliate
from vpswatch.rules import decide_alerts, match_filter
from vpswatch.store import Store

PASS, FAIL = 0, 0


def check(name: str, actual, expected) -> None:
    global PASS, FAIL
    if actual == expected:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}\n       期望: {expected!r}\n       实际: {actual!r}")


FIXTURE = """
<table><tbody>
<tr><td class="n"><a href="/vmiss/">Vmiss</a> · JP.TKY.IIJ.Basic<br><small>JP.TKY.IIJ</small>
    <br><small class="h">近 30 天补货 1 次 · 上次 11-09 00:27 · 一般 2 天卖完</small></td>
    <td>日本 · 东京</td><td>1核 / 1GB / 10GB / 500GB</td><td>IIJ</td>
    <td class="p">$2.93/月<small>年付 C$50 · ≈¥20/月</small></td>
    <td class="s"><span class="st out">缺货</span></td>
    <td class="b"><a class="buy" href="https://app.vmiss.com/aff.php?aff=7151&amp;gid=10"
        data-m="vmiss" data-pn="JP.TKY.IIJ.Basic" data-cyc="Annually" data-pt="年付 C$50">官网查看</a></td></tr>
<tr><td class="n"><a href="/greencloud/">绿云</a> · BudgetKVMJP-2<br><small>Tokyo, JP IIJ Line</small></td>
    <td>日本 · 东京</td><td>2核 / 4GB / 35GB / 750GB · 10Gbps</td><td>普通线路</td>
    <td class="p">$2.08/月<small>年付 $25 · ≈¥14/月</small></td>
    <td class="s"><span class="st in">有货</span></td>
    <td class="b"><a class="buy" href="https://greencloudvps.com/billing/cart.php?a=add&amp;pid=1513&amp;aff=10387"
        data-cyc="Annually" data-pt="年付 $25">购买</a></td></tr>
</tbody></table>
<script>window.VD_COUPONS={"vmiss":[{"code":"10%OFF","note":"全场通用 9 折","expires":null,
"posted":"2026-10-23","sourceUrl":"https://t.me/vmisscom","plans":null}]}</script>
<ul class="ev"><li>12-06 18:50 · <a href="/vps/">V.PS</a> NRT Starter（日本，$6.31/月）补货，3 分钟后卖完</li></ul>
"""


def test_parsing() -> None:
    print("\n[1] 币种 / 周期 / 金额识别")
    check("年付 C$50 -> CAD", detect_currency("年付 C$50"), "CAD")
    check("年付 C$50 -> annually", detect_cycle("年付 C$50"), "annually")
    check("年付 C$50 -> 50", detect_amount("年付 C$50"), 50.0)
    check("月付 $3.99 -> USD/monthly", (detect_currency("月付 $3.99"), detect_cycle("月付 $3.99")),
          ("USD", "monthly"))
    check("年付 ¥499 -> CNY", detect_currency("年付 ¥499"), "CNY")
    check("年付 €179.5 -> EUR", detect_currency("年付 €179.5"), "EUR")
    check("HK$ 优先于 $", detect_currency("HK$120/月"), "HKD")
    check("Annually 大小写", detect_cycle("Annually"), "annually")
    check("千分位 1,234", detect_amount("$1,234.50"), 1234.5)
    check("跨年补货时间", parse_mmdd_hhmm("01-02 03:04").startswith("2026-01-02") or
          parse_mmdd_hhmm("01-02 03:04").startswith("2025-01-02"), True)

    print("\n[2] VPS叮 页面解析")
    offers = parse_offers(FIXTURE, "test")
    check("解析出 2 条", len(offers), 2)
    vmiss, green = offers
    check("商家名", (vmiss.merchant, green.merchant), ("Vmiss", "绿云"))
    check("套餐名", vmiss.plan, "JP.TKY.IIJ.Basic")
    check("变体名", green.variant, "Tokyo, JP IIJ Line")
    check("周期总价", (vmiss.cycle, vmiss.amount, vmiss.currency), ("annually", 50.0, "CAD"))
    check("库存状态", (vmiss.stock, green.stock), ("out", "in"))
    check("补货次数", vmiss.restock_count_30d, 1)
    check("卖完提示", vmiss.sellout_hint, "2 天卖完")
    check("补货时间(月日)", (vmiss.last_restock or "")[5:10], "11-09")
    check("购买链接带 gid", "gid=10" in vmiss.buy_url, True)

    coupons = parse_coupons(FIXTURE)
    check("优惠码解析", (coupons[0]["merchant_slug"], coupons[0]["code"]), ("vmiss", "10%OFF"))
    feed = parse_restock_feed(FIXTURE)
    check("补货时间线解析", (feed[0]["merchant"], feed[0]["region"]), ("V.PS", "日本"))
    check("秒没标记", feed[0]["sold_out_fast"], True)

    print("\n[3] 推广参数清理")
    check("aff.php?gid 改写成 cart.php?gid",
          strip_affiliate("https://app.vmiss.com/aff.php?aff=7151&gid=10"),
          "https://app.vmiss.com/cart.php?gid=10")
    check("只去掉 aff，保留 pid",
          strip_affiliate("https://greencloudvps.com/billing/cart.php?a=add&pid=1513&aff=10387"),
          "https://greencloudvps.com/billing/cart.php?a=add&pid=1513")
    check("只有 pid 的推广链接原样保留",
          strip_affiliate("https://www.dmit.io/aff.php?pid=228"),
          "https://www.dmit.io/aff.php?pid=228")


def make_offer(**kw) -> Offer:
    base = dict(
        merchant="Vmiss", plan="JP.TKY.IIJ.Basic", datacenter="日本 · 东京",
        specs="1核 / 1GB / 10GB / 500GB", line="IIJ", cycle="annually",
        amount=50.0, currency="CAD", annual_cny=235.0, monthly_cny=19.6,
        stock="out", buy_url="https://app.vmiss.com/cart.php?gid=10",
        merchant_slug="vmiss",
    )
    base.update(kw)
    return Offer(**base)


def test_fx() -> None:
    print("\n[4] 汇率折算")
    rates = {"CNY": 1.0, "USD": 7.0, "CAD": 5.0}
    check("USD->CNY", to_cny(25, "USD", rates), 175.0)
    check("未知币种退人民币", to_cny(100, "XYZ", rates), 100.0)
    o = make_offer(stock="in")
    enrich([o], rates)
    check("年付不乘 12", o.annual_cny, 250.0)
    o2 = make_offer(cycle="monthly", amount=5.0, currency="USD")
    enrich([o2], rates)
    check("月付乘 12 并标记推算", (o2.annual_cny, o2.annualized), (420.0, True))


def test_state_and_alerts() -> None:
    print("\n[5] 状态变化 + 通知判定")
    cfg = deep_merge(DEFAULTS, {
        "filters": {"regions": ["日本"], "min_annual_cny": 100, "max_annual_cny": 250},
        "notify": {"cooldown_minutes": {"restock": 45, "new": 720, "price_drop": 720}},
    })
    store = Store(":memory:")

    o = make_offer(stock="in")
    ch = store.apply_snapshot([o])
    check("首次出现 = new", [c["kind"] for c in ch], ["new"])
    alerts = decide_alerts(ch, cfg, store)
    check("有货且命中预算 -> 发通知", [(a["kind"], a["offer"].plan) for a in alerts],
          [("new", "JP.TKY.IIJ.Basic")])

    ch = store.apply_snapshot([make_offer(stock="in")])
    check("价格库存都没变 -> 无变化", ch, [])

    ch = store.apply_snapshot([make_offer(stock="out")])
    check("有货->缺货 = soldout", [c["kind"] for c in ch], ["soldout"])
    check("售罄不打扰", decide_alerts(ch, cfg, store), [])

    ch = store.apply_snapshot([make_offer(stock="in")])
    check("缺货->有货 = restock", [c["kind"] for c in ch], ["restock"])
    alerts = decide_alerts(ch, cfg, store)
    check("补货要通知", [a["kind"] for a in alerts], ["restock"])
    for a in alerts:  # 模拟发送成功
        store.log_alert(a["kind"], a["offer"].key, "test", True)

    ch = store.apply_snapshot([make_offer(stock="out")])
    ch = store.apply_snapshot([make_offer(stock="in", annual_cny=200.0)])
    alerts = decide_alerts(ch, cfg, store)
    check("冷却期内不再重复发 restock", [a["kind"] for a in alerts if a["kind"] == "restock"], [])

    # 冷却外：清掉告警记录再测
    store.conn.execute("DELETE FROM alerts")
    store.conn.commit()
    ch = store.apply_snapshot([make_offer(stock="out")])
    ch = store.apply_snapshot([make_offer(stock="in", annual_cny=200.0)])
    check("降价被识别", sorted({c["kind"] for c in ch}), ["price_drop", "restock"])
    alerts = decide_alerts(ch, cfg, store)
    check("降价 + 补货都通知", len(alerts), 2)

    print("\n[6] 选品规则")
    cheap_ok, _ = match_filter(make_offer(annual_cny=200.0), cfg)
    too_cheap, r1 = match_filter(make_offer(annual_cny=60.0), cfg)
    too_pricey, r2 = match_filter(make_offer(annual_cny=900.0), cfg)
    us, _ = match_filter(make_offer(datacenter="美国 · 洛杉矶", region="美国 · 洛杉矶"), cfg)
    check("¥200 命中", cheap_ok, True)
    check("¥60 不命中", (too_cheap, r1), (False, "低于 ¥100/年"))
    check("¥900 不命中", (too_pricey, r2), (False, "高于 ¥250/年"))
    check("美国机房不命中", us, False)
    check("套餐名里带「日本」也算命中", match_filter(make_offer(plan="日本云-标准型",
                                                     datacenter="", region=""), cfg)[0], True)
    store.close()


def main() -> int:
    for fn in (test_parsing, test_fx, test_state_and_alerts):
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            print(f"  {fn.__name__} 抛异常")
            return 1
    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
