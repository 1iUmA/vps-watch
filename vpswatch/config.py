"""配置加载：config.json + 环境变量覆盖（凭证不写进文件也行）。"""
from __future__ import annotations

import json
import os
from copy import deepcopy

DEFAULTS: dict = {
    "sources": {
        "vpsding_pages": ["https://vpsding.com/jp/"],
        "restock_feed": "https://vpsding.com/restock/",
        "fetch_restock_feed": True,
        "strip_affiliate": True,
        "extra_pages": [],
    },
    "filters": {
        "regions": ["日本", "东京", "大阪", "北海道", "JP", "Tokyo", "Osaka"],
        "min_annual_cny": 100,
        "max_annual_cny": 250,
        "exclude_keywords": [],
        "require_price": True,
    },
    "always_alert_plans": ["JP.OSA.IIJ.Basic", "JP.TKY.IIJ.Basic", "JP.TKY.BGP.Basic"],
    "notify": {
        "email": {
            "enabled": False,
            "smtp_host": "smtp.qq.com",
            "smtp_port": 465,
            "use_ssl": True,
            "username": "",
            "password": "",
            "from_addr": "",
            "to_addrs": [],
            "subject_prefix": "[VPS补货]",
        },
        "webhook": {"enabled": False, "type": "generic", "url": ""},
        "cooldown_minutes": {"restock": 45, "restock_missed": 60, "new": 720, "price_drop": 720},
        "send_initial_digest": True,
        "max_items_per_mail": 25,
    },
    "schedule": {"interval_seconds": 300},
    "fx": {
        "providers": [
            "https://api.frankfurter.dev/v1/latest?base=CNY",
            "https://open.er-api.com/v6/latest/CNY",
        ],
        "ttl_hours": 12,
        "fallback": {"USD": 7.10, "CAD": 5.15, "EUR": 8.20, "GBP": 9.50, "HKD": 0.91, "JPY": 0.047},
    },
    "storage": {
        "db": "data/vpswatch.db",
        "report_html": "data/deals.html",
        "report_csv": "data/deals.csv",
        "latest_json": "data/latest.json",
    },
}

_ENV_EMAIL = {
    "smtp_host": "VPSWATCH_SMTP_HOST",
    "smtp_port": "VPSWATCH_SMTP_PORT",
    "username": "VPSWATCH_SMTP_USER",
    "password": "VPSWATCH_SMTP_PASS",
    "from_addr": "VPSWATCH_MAIL_FROM",
}
_ENV_TO = "VPSWATCH_MAIL_TO"
_ENV_WEBHOOK = "VPSWATCH_WEBHOOK_URL"


def deep_merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str = "config.json") -> dict:
    cfg = deepcopy(DEFAULTS)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            cfg = deep_merge(cfg, json.load(fh))

    email = cfg["notify"]["email"]
    for field, env in _ENV_EMAIL.items():
        if os.environ.get(env):
            email[field] = os.environ[env]
    if os.environ.get("VPSWATCH_SMTP_PORT"):
        try:
            email["smtp_port"] = int(email["smtp_port"])
        except (TypeError, ValueError):
            email["smtp_port"] = 465
    if os.environ.get(_ENV_TO):
        email["to_addrs"] = [x.strip() for x in os.environ[_ENV_TO].replace(";", ",").split(",") if x.strip()]
    if os.environ.get(_ENV_WEBHOOK):
        cfg["notify"]["webhook"]["url"] = os.environ[_ENV_WEBHOOK]
        cfg["notify"]["webhook"]["enabled"] = True
    if os.environ.get("VPSWATCH_WEBHOOK_TYPE"):
        cfg["notify"]["webhook"]["type"] = os.environ["VPSWATCH_WEBHOOK_TYPE"].strip().lower()

    if email.get("username") and not email.get("from_addr"):
        email["from_addr"] = email["username"]

    # 授权码单独放 secret.json（已在 .gitignore 里），config.json 里可以不写密码
    secret_path = os.path.join(os.path.dirname(os.path.abspath(path)), "secret.json")
    if not email.get("password") and os.path.exists(secret_path):
        try:
            with open(secret_path, "r", encoding="utf-8") as fh:
                secret = json.load(fh)
            email["password"] = str(secret.get("smtp_password") or "")
            if not email.get("username") and secret.get("smtp_username"):
                email["username"] = str(secret["smtp_username"])
                email["from_addr"] = email.get("from_addr") or email["username"]
        except (OSError, ValueError):
            pass

    cfg["_root"] = os.path.dirname(os.path.abspath(path))
    return cfg


def save_secret(path: str, username: str, password: str) -> str:
    """把授权码写进单独的文件，并尽量收紧权限。返回文件路径。"""
    secret_path = os.path.join(os.path.dirname(os.path.abspath(path)), "secret.json")
    os.makedirs(os.path.dirname(secret_path) or ".", exist_ok=True)
    with open(secret_path, "w", encoding="utf-8") as fh:
        json.dump({"smtp_username": username, "smtp_password": password}, fh, ensure_ascii=False, indent=2)
    try:
        os.chmod(secret_path, 0o600)
    except OSError:
        pass
    return secret_path


def resolve(cfg: dict, rel: str) -> str:
    if os.path.isabs(rel):
        return rel
    return os.path.join(cfg.get("_root", "."), rel)

def save_config(cfg: dict, path: str = "config.json") -> None:
    clean = {k: v for k, v in cfg.items() if not k.startswith("_")}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=2)
