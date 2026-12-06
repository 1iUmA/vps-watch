"""生成可视化面板（单文件 HTML）、CSV 和控制台表格。"""
from __future__ import annotations

import csv
import html as html_lib
import json
import os
import unicodedata
from datetime import datetime

from .model import Offer, STOCK_IN, STOCK_LABEL
from .rules import in_budget_text, match_filter, is_watched_plan, region_match

CSS = """
:root{--bg:#f6f5fb;--card:#fff;--ink:#16131f;--ink2:#4a4659;--ink3:#7b7690;--line:#e4e2ee;
--brand:#6547d9;--ok:#0e8f61;--okbg:#e3f6ee;--no:#8a8597;--nobg:#efeef4;--warn:#b26a00;--warnbg:#fff3e0}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:0 16px}
header{background:var(--card);border-bottom:1px solid var(--line)}
header .wrap{display:flex;align-items:center;gap:14px;min-height:58px;flex-wrap:wrap;padding:8px 16px}
.logo{font-weight:800;font-size:18px;letter-spacing:.3px}.logo b{color:var(--brand)}
.meta{margin-left:auto;color:var(--ink3);font-size:12.5px;text-align:right;line-height:1.5}
h1{font-size:23px;margin:18px 0 4px}h2{font-size:17px;margin:26px 0 10px}
.lead{color:var(--ink2);margin:0 0 6px;font-size:14px}
.stats{display:flex;flex-wrap:wrap;gap:10px;margin:14px 0}
.stats div{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:9px 15px;min-width:112px}
.stats b{display:block;font-size:21px;line-height:1.25}.stats small{color:var(--ink3);font-size:12px}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:16px 0 10px}
.chip{border:1px solid var(--line);background:var(--card);color:var(--ink2);border-radius:999px;
padding:6px 14px;font-size:13.5px;cursor:pointer;user-select:none}
.chip.on{background:var(--brand);border-color:var(--brand);color:#fff;font-weight:600}
input#q{border:1px solid var(--line);border-radius:10px;padding:7px 12px;font-size:13.5px;min-width:200px;
background:var(--card);color:var(--ink)}
.spacer{flex:1}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:12px;overflow:hidden;font-size:13.5px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{background:var(--bg);font-size:12.5px;color:var(--ink3);font-weight:600;white-space:nowrap;cursor:pointer}
th:hover{color:var(--brand)}
tr.hit td:first-child{box-shadow:inset 3px 0 0 var(--brand)}
tr.out{opacity:.62}
td.price{white-space:nowrap;font-weight:700}
td.price small{display:block;font-weight:400;color:var(--ink3);font-size:11.5px}
.m{font-weight:700}.p{font-weight:600}
.sub{color:var(--ink3);font-size:12px;display:block}
.st{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap}
.st.in{background:var(--okbg);color:var(--ok)}.st.out,.st.unknown{background:var(--nobg);color:var(--no)}
.buy{white-space:nowrap}
.buy a{display:inline-block;padding:5px 11px;border-radius:8px;background:var(--brand);color:#fff;
text-decoration:none;font-size:12.5px;font-weight:600}
.buy a.alt{background:transparent;color:var(--brand);border:1px solid var(--brand)}
.star{color:#d9a300;font-size:12px}
ul.tl{list-style:none;padding:0;margin:0;background:var(--card);border:1px solid var(--line);border-radius:12px}
ul.tl li{padding:8px 14px;border-bottom:1px solid var(--line);font-size:13px}
ul.tl li:last-child{border-bottom:0}
ul.tl .t{color:var(--ink3);font-variant-numeric:tabular-nums;margin-right:8px}
ul.tl .fast{color:var(--warn);background:var(--warnbg);border-radius:6px;padding:0 6px;font-size:12px}
.coupons{display:flex;flex-wrap:wrap;gap:10px}
.coupon{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--brand);
border-radius:10px;padding:10px 14px;min-width:290px;flex:1 1 320px}
.coupon code{font:700 13px ui-monospace,Consolas,monospace;color:var(--brand);background:#f2eeff;
padding:1px 7px;border-radius:6px}
.coupon .note{color:var(--ink2);font-size:12.5px;margin-top:5px}
.coupon .exp{color:var(--warn);font-size:12px;margin-top:4px}
footer{color:var(--ink3);font-size:12.5px;border-top:1px solid var(--line);margin-top:34px;padding:16px 0 40px}
.empty{padding:26px;text-align:center;color:var(--ink3)}
@media(max-width:720px){
thead{display:none}
tr{display:block;border-bottom:1px solid var(--line);padding:10px 12px}
td{display:block;border:0;padding:2px 0}
td.buy{margin-top:6px}
}
"""

JS = """
(function(){
  var rowBox=document.getElementById('rows');
  var rows=[].slice.call(rowBox.querySelectorAll('tr'));
  var state={filter:'all',q:''};
  function apply(){
    var shown=0;
    rows.forEach(function(tr){
      var ok=state.filter==='all'||tr.dataset[state.filter]==='1';
      if(ok&&state.q){ok=(tr.dataset.text||'').indexOf(state.q)>=0;}
      tr.style.display=ok?'':'none';
      if(ok)shown++;
    });
    var c=document.getElementById('shown');
    if(c)c.textContent=shown;
  }
  document.querySelectorAll('.chip').forEach(function(ch){
    ch.addEventListener('click',function(){
      document.querySelectorAll('.chip').forEach(function(x){x.classList.remove('on')});
      ch.classList.add('on');state.filter=ch.dataset.filter;apply();
    });
  });
  var q=document.getElementById('q');
  if(q)q.addEventListener('input',function(){state.q=q.value.trim().toLowerCase();apply();});
  var dir={};
  document.querySelectorAll('th[data-key]').forEach(function(th){
    th.addEventListener('click',function(){
      var k=th.dataset.key;dir[k]=!dir[k];
      rows.sort(function(a,b){
        var av=a.dataset[k]||'',bv=b.dataset[k]||'';
        var an=parseFloat(av),bn=parseFloat(bv);
        if(!isNaN(an)&&!isNaN(bn)){return dir[k]?an-bn:bn-an;}
        return dir[k]?av.localeCompare(bv):bv.localeCompare(av);
      });
      rows.forEach(function(r){rowBox.appendChild(r)});
      apply();
    });
  });
  apply();
  if(location.protocol==='http:'){
    setInterval(function(){if(state.filter==='all'&&!state.q)location.reload();},180000);
  }
})();
"""


def _fmt_dt(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%m-%d %H:%M")
    except ValueError:
        return iso


def build_rows(offers: list[Offer], cfg: dict) -> list[dict]:
    rows = []
    for off in offers:
        ok, _reason = match_filter(off, cfg)
        rows.append(
            {
                "offer": off,
                "in_budget": ok,
                "watched": is_watched_plan(off, cfg),
            }
        )
    rows.sort(
        key=lambda r: (
            0 if r["in_budget"] and r["offer"].stock == STOCK_IN else
            1 if r["in_budget"] else
            2 if r["offer"].stock == STOCK_IN else 3,
            r["offer"].annual_cny if r["offer"].annual_cny is not None else 9e9,
        )
    )
    return rows


def _row_html(item: dict) -> str:
    off: Offer = item["offer"]
    stock = off.stock
    cls = "hit " if item["in_budget"] else ""
    if stock != STOCK_IN:
        cls += "out"
    restock = ""
    if off.restock_count_30d:
        restock = f"30天补货 {off.restock_count_30d} 次"
        if off.last_restock:
            restock += f" · 上次 {_fmt_dt(off.last_restock)}"
        if off.sellout_hint:
            restock += f" · {off.sellout_hint}"
    elif off.last_restock:
        restock = f"上次 {_fmt_dt(off.last_restock)}"
    star = '<span class="star" title="重点关注款">★</span> ' if item["watched"] else ""
    price = f"{off.annual_cny:,.0f}" if off.annual_cny is not None else ""
    month = f"¥{off.monthly_cny:,.1f}/月" if off.monthly_cny is not None else ""
    alt = ' class="alt"' if stock != STOCK_IN else ""
    label = "购买" if stock == STOCK_IN else "官网查看"
    return f"""<tr class="{cls}"
    data-stock="{1 if stock == STOCK_IN else 0}" data-budget="{1 if item['in_budget'] else 0}"
    data-price="{price or 999999}" data-text="{html_lib.escape(off.searchable())}"
    data-merchant="{html_lib.escape(off.merchant)}">
  <td><span class="m">{star}{html_lib.escape(off.merchant)}</span>
      <span class="sub">{html_lib.escape(off.plan)}</span></td>
  <td>{html_lib.escape(off.datacenter)}
      {f'<span class="sub">{html_lib.escape(off.variant)}</span>' if off.variant else ''}</td>
  <td>{html_lib.escape(off.specs)}</td>
  <td>{html_lib.escape(off.line)}</td>
  <td class="price">{('¥' + price + '/年') if price else '—'}
      <small>{html_lib.escape(off.original_text)} {f'· {month}' if month else ''}</small></td>
  <td><span class="st {stock}">{STOCK_LABEL.get(stock, stock)}</span>
      {f'<span class="sub">{html_lib.escape(restock)}</span>' if restock else ''}</td>
  <td class="buy"><a{alt} href="{html_lib.escape(off.buy_url)}" target="_blank" rel="noopener nofollow">{label}</a></td>
</tr>"""


def build_html(
    offers: list[Offer],
    cfg: dict,
    coupons: list[dict],
    feed: list[dict],
    events: list[dict],
    generated_at: str | None = None,
    fx_rates: dict | None = None,
) -> str:
    generated_at = generated_at or datetime.now().astimezone().isoformat(timespec="seconds")
    all_rows = build_rows(offers, cfg)
    rows = [r for r in all_rows if region_match(r["offer"], cfg)]
    if not rows:  # 配置了地区但一个都没匹配上时，退回显示全部，避免空白面板
        rows = all_rows
    total = len(rows)
    in_stock = sum(1 for r in rows if r["offer"].stock == STOCK_IN)
    budget = sum(1 for r in rows if r["in_budget"])
    budget_in = sum(1 for r in rows if r["in_budget"] and r["offer"].stock == STOCK_IN)
    cheapest = next((r for r in rows if r["offer"].stock == STOCK_IN and r["offer"].annual_cny), None)

    region_kw = "、".join((cfg.get("filters", {}).get("regions") or [])[:3])
    fx_txt = ""
    if fx_rates:
        fx_txt = " · 汇率 USD %.2f / CAD %.2f" % (
            fx_rates.get("USD", 0),
            fx_rates.get("CAD", 0),
        )

    stats = f"""<div class="stats">
  <div><b>{total}</b><small>收录套餐</small></div>
  <div><b>{in_stock}</b><small>现在有货</small></div>
  <div><b>{budget}</b><small>命中预算 {html_lib.escape(in_budget_text(cfg))}</small></div>
  <div><b>{budget_in}</b><small>既命中又有货</small></div>
  <div><b>{html_lib.escape(cheapest['offer'].annual_cny_text) if cheapest else '—'}</b>
       <small>最便宜有货款/年</small></div>
</div>"""

    body_rows = "\n".join(_row_html(r) for r in rows) or '<tr><td colspan="7" class="empty">暂无数据</td></tr>'

    tl_items = [f for f in feed if "日本" in (f.get("region") or "")]
    tl_html = "".join(
        f"""<li><span class="t">{html_lib.escape((f.get('when_iso') or '')[5:16].replace('T', ' '))}</span>
        <b>{html_lib.escape(f.get('merchant', ''))}</b> {html_lib.escape(f.get('plan', ''))}
        <span class="sub" style="display:inline">（{html_lib.escape(f.get('region', ''))}）
        {html_lib.escape(f.get('note', ''))}</span>
        {'<span class="fast">秒没</span>' if f.get('sold_out_fast') else ''}</li>"""
        for f in tl_items[:25]
    ) or '<li class="empty">暂无补货记录（数据源最近 7 天没有日本机房补货）</li>'

    coupon_html = ""
    for c in coupons:
        exp = c.get("expires")
        exp_txt = f'截止 {html_lib.escape(str(exp))}{"（推测）" if c.get("expires_guessed") else ""}' if exp else "未标注截止日期"
        posted = f'发布 {html_lib.escape(str(c.get("posted")))}' if c.get("posted") else ""
        src = c.get("source_url") or ""
        coupon_html += f"""<div class="coupon">
  <div><b>{html_lib.escape(c.get('merchant_slug', ''))}</b> <code>{html_lib.escape(c.get('code', ''))}</code></div>
  <div class="note">{html_lib.escape((c.get('note') or '')[:150])}</div>
  <div class="exp">{exp_txt} {('· ' + posted) if posted else ''}
    {f'· <a href="{html_lib.escape(src)}" target="_blank" rel="noopener nofollow">来源</a>' if src else ''}</div>
</div>"""
    if not coupon_html:
        coupon_html = '<div class="empty">本轮没有抓到优惠码（只在商家页面标注活动时才有）</div>'

    ev_html = "".join(
        f"<li><span class='t'>{_fmt_dt(e.get('ts'))}</span>{html_lib.escape(e.get('message', ''))}</li>"
        for e in events[:20]
    ) or "<li class='empty'>工具刚启动，还没记录到状态变化</li>"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>日本便宜 VPS 监控台 · {html_lib.escape(in_budget_text(cfg))}</title>
<style>{CSS}</style></head>
<body>
<header><div class="wrap">
  <div class="logo">VPS<b>监控台</b></div>
  <div class="meta">更新于 {html_lib.escape(generated_at.replace('T', ' ')[:19])}<br>
    数据源 vpsding.com（商家官网库存）{html_lib.escape(fx_txt)}</div>
</div></header>
<main class="wrap">
  <h1>日本便宜 VPS · 补货 / 降价监控</h1>
  <p class="lead">目标：{html_lib.escape(region_kw)}机房，年付
    <b>{html_lib.escape(in_budget_text(cfg))}</b>。有货的排前面，命中预算的行左侧有紫色标记，
    ★ 是你指定的重点关注套餐（超预算也会提醒）。</p>
  {stats}
  <div class="toolbar">
    <span class="chip on" data-filter="all">全部</span>
    <span class="chip" data-filter="stock">只看有货</span>
    <span class="chip" data-filter="budget">只看命中预算</span>
    <span class="chip" data-filter="hit">命中有货</span>
    <input id="q" placeholder="搜商家 / 套餐 / 线路，如 IIJ、Vmiss">
    <span class="spacer"></span>
    <span class="sub">显示 <b id="shown">{total}</b> / {total} 款 · 点表头可排序</span>
  </div>
  <table>
    <thead><tr>
      <th data-key="merchant">商家 / 套餐</th>
      <th>机房</th><th>配置</th><th>线路</th>
      <th data-key="price">年付价（人民币）</th><th>库存 / 补货</th><th>下单</th>
    </tr></thead>
    <tbody id="rows">
{body_rows}
    </tbody>
  </table>

  <h2>最近 7 天日本机房补货时间线</h2>
  <p class="lead">看这个就知道哪家补得勤、卖得多快——「秒没」的款必须靠通知抢。</p>
  <ul class="tl">{tl_html}</ul>

  <h2>在售优惠码（含截止时间）</h2>
  <div class="coupons">{coupon_html}</div>

  <h2>本工具记录到的状态变化</h2>
  <ul class="tl">{ev_html}</ul>

  <footer>
    数据来自 <a href="https://vpsding.com/jp/" target="_blank" rel="noopener">vpsding.com</a> 对各家官网的库存监控，
    价格与库存以商家结算页为准；购买链接含推广参数部分为聚合站自带，自行判断。<br>
    本文件由 vps-watch 自动生成，重新抓取：<code>python -m vpswatch scan</code>
  </footer>
</main>
<script>{JS}</script>
</body></html>"""


def write_csv(offers: list[Offer], cfg: dict, path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            ["商家", "套餐", "机房", "配置", "线路", "周期", "周期总价", "币种",
             "年付人民币", "月均人民币", "库存", "30天补货次数", "上次补货", "卖完速度", "购买链接"]
        )
        for off in sorted(offers, key=lambda o: (o.annual_cny if o.annual_cny is not None else 9e9)):
            w.writerow(
                [
                    off.merchant, off.plan, off.datacenter, off.specs, off.line,
                    off.cycle, off.amount if off.amount is not None else "", off.currency,
                    off.annual_cny if off.annual_cny is not None else "",
                    off.monthly_cny if off.monthly_cny is not None else "",
                    STOCK_LABEL.get(off.stock, off.stock), off.restock_count_30d,
                    off.last_restock or "", off.sellout_hint, off.buy_url,
                ]
            )


def write_json(offers: list[Offer], path: str, meta: dict | None = None) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "meta": meta or {},
        "offers": [o.to_row() for o in offers],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)


def _dwidth(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _cut(text: str, width: int) -> str:
    out, w = "", 0
    for ch in text:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width:
            return out + "…"
        out += ch
        w += cw
    return out


def _pad(text: str, width: int) -> str:
    text = _cut(text, width)
    return text + " " * max(0, width - _dwidth(text))


def console_table(offers: list[Offer], cfg: dict, only_stock: bool = False,
                  region_only: bool = True) -> str:
    rows = build_rows(offers, cfg)
    if region_only:
        rows = [r for r in rows if region_match(r["offer"], cfg)]
    widths = [13, 32, 12, 8, 7, 18]
    head = ("商家", "套餐", "机房", "年付¥", "库存", "补货")
    lines = ["".join(_pad(h, w) for h, w in zip(head, widths))]
    lines.append("-" * sum(widths))
    n = 0
    for r in rows:
        off: Offer = r["offer"]
        if only_stock and off.stock != STOCK_IN:
            continue
        n += 1
        mark = "★" if r["watched"] else " "
        budget = "✔" if r["in_budget"] else " "
        price = f"{off.annual_cny:,.0f}" if off.annual_cny is not None else "-"
        restock = f"{off.restock_count_30d}次" if off.restock_count_30d else ""
        if off.sellout_hint:
            restock += f"/{off.sellout_hint}"
        lines.append(
            budget + mark
            + _pad(off.merchant, widths[0])
            + _pad(off.plan, widths[1])
            + _pad(off.datacenter, widths[2])
            + _pad(price, widths[3])
            + _pad(STOCK_LABEL.get(off.stock, off.stock), widths[4])
            + _pad(restock, widths[5])
        )
    if n == 0:
        lines.append("（没有符合条件的套餐）")
    return "\n".join(lines)
