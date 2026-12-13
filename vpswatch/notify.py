"""通知：邮件（SMTP）为主，另附通用 Webhook / Server酱 / PushPlus / Bark。"""
from __future__ import annotations

import html as html_lib
import json
import smtplib
import ssl
import urllib.parse
import urllib.request
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate

from .model import Offer
from .rules import KIND_LABEL, in_budget_text


def _offer_line(off: Offer) -> str:
    parts = [f"{off.merchant} · {off.plan}"]
    if off.datacenter:
        parts.append(off.datacenter)
    if off.specs:
        parts.append(off.specs)
    price = f"{off.annual_cny_text}/年"
    if off.original_text:
        price += f"（{off.original_text}）"
    parts.append(price)
    return " | ".join(parts)


BUTTON = {
    "restock": "去下单",
    "new": "去下单",
    "price_drop": "去下单",
    "digest": "去下单",
    "restock_missed": "去看看",
    "waiting": "官网查看",
}


def build_subject(items: list[dict], cfg: dict) -> str:
    prefix = cfg["notify"]["email"].get("subject_prefix") or "[VPS]"
    if not items:
        return f"{prefix} 本轮无变化"
    first = items[0]["offer"]
    kinds = {KIND_LABEL.get(i["kind"], i["kind"]) for i in items}
    head = f"{first.merchant} {first.plan} {first.annual_cny_text}/年" if len(items) == 1 else f"{len(items)} 条变化"
    return f"{prefix} {'/'.join(sorted(kinds))}：{head}"


def build_bodies(items: list[dict], cfg: dict, extra_note: str = "") -> tuple[str, str]:
    budget = in_budget_text(cfg)
    text_lines = [f"筛选条件：日本机房 · 年付 {budget}", ""]
    rows_html = []
    for it in items:
        off: Offer = it["offer"]
        kind = KIND_LABEL.get(it["kind"], it["kind"])
        tag = "（仅关注款，超预算）" if it.get("watched_only") else ""
        restock = ""
        if off.restock_count_30d:
            restock = f"近30天补货 {off.restock_count_30d} 次"
            if off.last_restock:
                restock += f"，上次 {off.last_restock[5:16].replace('T', ' ')}"
            if off.sellout_hint:
                restock += f"，{off.sellout_hint}"
        text_lines.append(f"[{kind}]{tag} {_offer_line(off)}")
        text_lines.append(f"    购买：{off.buy_url or '—'}")
        if restock:
            text_lines.append(f"    补货：{restock}")
        text_lines.append("")

        rows_html.append(
            f"""<tr>
  <td style="padding:10px 12px;border-bottom:1px solid #eee;white-space:nowrap">
    <span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:700;
      background:{'#e3f6ee' if it['kind']=='restock' else '#fff3e0'};
      color:{'#0e8f61' if it['kind']=='restock' else '#b26a00'}">{html_lib.escape(kind)}</span>
  </td>
  <td style="padding:10px 12px;border-bottom:1px solid #eee">
    <b>{html_lib.escape(off.merchant)}</b> · {html_lib.escape(off.plan)}
    {f'<span style="color:#999;font-size:12px">（{html_lib.escape(tag.strip("（）"))}）</span>' if tag else ''}
    <div style="color:#666;font-size:12.5px">{html_lib.escape(off.datacenter)} {html_lib.escape(off.specs)}
      {html_lib.escape(off.line)}</div>
    {f'<div style="color:#999;font-size:12px">{html_lib.escape(restock)}</div>' if restock else ''}
  </td>
  <td style="padding:10px 12px;border-bottom:1px solid #eee;white-space:nowrap;font-weight:700">
    {html_lib.escape(off.annual_cny_text)}<div style="font-weight:400;color:#888;font-size:12px">
    {html_lib.escape(off.original_text)}</div></td>
  <td style="padding:10px 12px;border-bottom:1px solid #eee;white-space:nowrap">
    <a href="{html_lib.escape(off.buy_url or '#')}" style="background:#6547d9;color:#fff;
      padding:6px 12px;border-radius:8px;text-decoration:none;font-size:13px">
      {BUTTON.get(it['kind'], '去下单')}</a></td>
</tr>"""
        )

    note_html = f'<p style="color:#666;font-size:13px">{html_lib.escape(extra_note)}</p>' if extra_note else ""
    html_doc = f"""<!doctype html><html><body style="margin:0;background:#f6f5fb;font:14px/1.6 -apple-system,Segoe UI,Microsoft YaHei,sans-serif;color:#16131f">
<div style="max-width:760px;margin:0 auto;padding:18px">
  <h2 style="margin:6px 0 2px">日本 VPS 补货 / 降价提醒</h2>
  <p style="color:#666;margin:0 0 10px">筛选条件：日本机房 · 年付 {html_lib.escape(budget)} · 生成于
    {formatdate(localtime=True)}</p>
  {note_html}
  <table style="width:100%;border-collapse:collapse;background:#fff;border:1px solid #e4e2ee;border-radius:10px;overflow:hidden">
    <tr style="background:#faf9ff;color:#7b7690;font-size:12px">
      <th style="padding:8px 12px;text-align:left">类型</th>
      <th style="padding:8px 12px;text-align:left">套餐</th>
      <th style="padding:8px 12px;text-align:left">年付价</th>
      <th style="padding:8px 12px;text-align:left">下单</th>
    </tr>
    {''.join(rows_html)}
  </table>
  <p style="color:#999;font-size:12px;margin-top:14px">价格/库存来自商家官网（经 vpsding.com 汇总），下单前请以官网页面为准。
  想卖完前抢到，建议 5 分钟内完成付款。<br>
  看到「刚补过·已售罄」说明定时任务跑晚了、错过了窗口——这条只是提醒你下次盯紧点。</p>
</div></body></html>"""
    return "\n".join(text_lines), html_doc


def send_email(cfg: dict, subject: str, text: str, html_doc: str) -> tuple[bool, str]:
    e = cfg.get("notify", {}).get("email", {})
    if not e.get("enabled"):
        return False, "邮件未启用"
    host = e.get("smtp_host")
    port = int(e.get("smtp_port") or 465)
    user = e.get("username") or ""
    pwd = e.get("password") or ""
    sender = e.get("from_addr") or user
    to_addrs = [x for x in (e.get("to_addrs") or []) if x]
    if not (host and sender and to_addrs):
        return False, "SMTP 配置不完整（host / from_addr / to_addrs）"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr(("VPS 监控", sender))
    msg["To"] = ", ".join(to_addrs)
    msg["Date"] = formatdate(localtime=True)
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html_doc, "html", "utf-8"))

    try:
        use_ssl = bool(e.get("use_ssl", True)) and port != 587
        starttls = bool(e.get("starttls", port == 587))
        if use_ssl:
            ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(host, port, timeout=30, context=ctx) as smtp:
                if user:
                    smtp.login(user, pwd)
                smtp.sendmail(sender, to_addrs, msg.as_string())
        elif starttls:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                if user:
                    smtp.login(user, pwd)
                smtp.sendmail(sender, to_addrs, msg.as_string())
        else:  # 本地无加密中继 / 自建 postfix
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                if user:
                    smtp.login(user, pwd)
                smtp.sendmail(sender, to_addrs, msg.as_string())
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def build_webhook_request(kind: str, url: str, subject: str, text: str) -> tuple[str, bytes | None, dict]:
    """把「推送类型 + 令牌/地址」翻译成一次 HTTP 请求（拆出来方便测试）。

    支持：bark / serverchan / pushplus / generic（自定义 webhook）。
    这些令牌的权限只有「给你发消息」，读不到任何东西，泄露了换个 key 就行。
    """
    kind = (kind or "generic").lower()
    if kind in ("bark", "bark_url"):
        endpoint = url.rstrip("/") + "/" + urllib.parse.quote(subject) + "/" + urllib.parse.quote(text[:400])
        return endpoint, None, {}
    if kind in ("serverchan", "server_chan", "sct"):
        endpoint = url if "sctapi" in url else f"https://sctapi.ftqq.com/{url.strip().split('/')[-1]}.send"
        body = urllib.parse.urlencode({"title": subject, "desp": text}).encode()
        return endpoint, body, {"Content-Type": "application/x-www-form-urlencoded"}
    if kind == "pushplus":
        if url.startswith("http"):
            endpoint = url
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            token = (query.get("token") or [url.rstrip("/").split("/")[-1]])[0]
        else:
            endpoint = "https://www.pushplus.plus/send"
            token = url.strip()
        body = json.dumps(
            {"token": token, "title": subject, "content": text, "template": "markdown"},
            ensure_ascii=False,
        ).encode()
        return endpoint, body, {"Content-Type": "application/json"}
    if kind == "ntfy":
        # ntfy.sh：不用注册、不用手机号。装个 ntfy App，订阅一个够长的 topic 就行
        endpoint = url if url.startswith("http") else f"https://ntfy.sh/{url.strip()}"
        body = (subject + "\n\n" + text).encode("utf-8")
        return endpoint, body, {"Content-Type": "text/plain; charset=utf-8"}
    body = json.dumps(
        {"subject": subject, "title": subject, "text": text, "content": text}, ensure_ascii=False
    ).encode()
    return url, body, {"Content-Type": "application/json"}


def send_webhook(cfg: dict, subject: str, text: str) -> tuple[bool, str]:
    w = cfg.get("notify", {}).get("webhook", {})
    if not w.get("enabled") or not w.get("url"):
        return False, "推送通道未启用"
    kind = (w.get("type") or "generic").lower()
    try:
        endpoint, body, headers = build_webhook_request(kind, w["url"], subject, text)
        req = urllib.request.Request(endpoint, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
        return _interpret_response(kind, raw)
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        token = str(w.get("url") or "")
        if len(token) >= 6 and token in msg:
            msg = msg.replace(token, "***")  # 别把令牌写进日志
        return False, msg


def _interpret_response(kind: str, raw: bytes) -> tuple[bool, str]:
    """很多推送服务 HTTP 返回 200，但 JSON 里 code 表示真实结果，这里读出来。"""
    text = (raw or b"").decode("utf-8", "replace").strip()
    if not text:
        return True, ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return True, ""  # 不是 JSON，按成功处理（自定义 webhook 常见）
    if not isinstance(data, dict):
        return True, ""

    code = data.get("code", data.get("errno", data.get("errcode")))
    msg = str(data.get("msg") or data.get("message") or data.get("errmsg") or data.get("data") or "")
    if code is None:
        return True, ""

    ok_codes = {
        "pushplus": (200, "200", 0, "0"),
        "serverchan": (0, "0"),
        "bark": (200, "200", 0, "0"),
        "ntfy": (200, "200", 0, "0"),
    }.get(kind, (200, "200", 0, "0"))
    if code in ok_codes or str(code) in {str(c) for c in ok_codes}:
        return True, ""
    return False, f"code={code} {msg}".strip()


def dispatch(items: list[dict], cfg: dict, store, note: str = "", subject: str | None = None) -> dict:
    """发送通知并记账。返回 {'email': (ok, err), 'webhook': (ok, err)}"""
    subject = subject or build_subject(items, cfg)
    text, html_doc = build_bodies(items, cfg, note)
    results = {}
    email_cfg = cfg.get("notify", {}).get("email", {})
    if email_cfg.get("enabled"):
        ok, err = send_email(cfg, subject, text, html_doc)
        results["email"] = (ok, err)
        for it in items:
            store.log_alert(it["kind"], it["offer"].key, subject, ok, err)
    webhook_cfg = cfg.get("notify", {}).get("webhook", {})
    if webhook_cfg.get("enabled"):
        ok, err = send_webhook(cfg, subject, text)
        results["webhook"] = (ok, err)
        if not email_cfg.get("enabled"):
            for it in items:
                store.log_alert(it["kind"], it["offer"].key, subject, ok, err)
    return results
