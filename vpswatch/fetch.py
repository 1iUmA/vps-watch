"""HTTP 抓取：只用标准库，带重试 / gzip / 友好 UA。"""
from __future__ import annotations

import gzip
import io
import time
import urllib.error
import urllib.request
import zlib

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
}


class FetchError(RuntimeError):
    pass


def http_get(
    url: str,
    timeout: int = 30,
    retries: int = 3,
    headers: dict | None = None,
    backoff: float = 2.5,
) -> str:
    """抓一个 URL 并返回解码后的文本。失败按退避重试，最终抛 FetchError。"""
    hdrs = dict(DEFAULT_HEADERS)
    if headers:
        hdrs.update(headers)

    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in encoding:
                raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
            elif "deflate" in encoding:
                try:
                    raw = zlib.decompress(raw)
                except zlib.error:
                    raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            charset = "utf-8"
            head = raw[:2048].decode("ascii", "ignore").lower()
            if "gb2312" in head or "gbk" in head:
                charset = "gb18030"
            return raw.decode(charset, "replace")
        except urllib.error.HTTPError as exc:
            last_err = exc
            # 4xx 大多是被反爬/Cloudflare 拦了，重试意义不大，但 429 要退避
            if exc.code in (403, 404, 410):
                raise FetchError(f"{url} -> HTTP {exc.code}（被拦截或页面不存在）") from exc
        except Exception as exc:  # noqa: BLE001 - 网络层什么都可能抛
            last_err = exc
        if attempt < retries:
            time.sleep(backoff * attempt)

    raise FetchError(f"{url} 抓取失败：{type(last_err).__name__}: {last_err}")
