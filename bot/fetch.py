"""HTTP 取数：SSRF 防护、超时上限、缓存、双源竞速。

只允许 http/https；解析出的 IP 命中私网 / 回环 / 链路本地 / 保留 / 组播一律拒绝。
本地调试用 ALLOW_PRIVATE_URLS=1 显式放开。
"""
import ipaddress
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

_cache = {}
_cache_lock = threading.Lock()


class FetchError(Exception):
    pass


def check_url(url):
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme not in ("http", "https"):
        raise FetchError("只允许 http/https 地址")
    host = parts.hostname
    if not host:
        raise FetchError("地址缺少主机名")
    if config.ALLOW_PRIVATE_URLS:
        return
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise FetchError(f"域名解析失败：{host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            raise FetchError(f"拒绝访问内网地址 {ip}")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SafeRedirect)


def encode_url(url):
    """把中文 / 空格编码掉，保留 URL 结构。"""
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%")


def fetch_json(url, method="GET", headers=None, timeout=None, body=None, cache_ttl=0):
    ttl = int(cache_ttl or 0)
    key = (method.upper(), url)
    if ttl > 0:
        with _cache_lock:
            item = _cache.get(key)
            if item and item[0] > time.time():
                return item[1]

    check_url(url)
    final_url = encode_url(url)
    data = None
    req_headers = dict(headers or {})
    if method.upper() == "POST":
        payload = json.dumps(body or {}, ensure_ascii=False).encode()
        data = payload
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(final_url, data=data, headers=req_headers, method=method.upper())
    t = config.clamp_timeout(timeout)
    try:
        with _opener.open(req, timeout=t) as resp:
            raw = resp.read(config.MAX_FETCH_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise FetchError(f"接口返回 {e.code}") from e
    except urllib.error.URLError as e:
        raise FetchError(f"请求失败：{e.reason}") from e
    except socket.timeout as e:
        raise FetchError("接口超时") from e
    if len(raw) > config.MAX_FETCH_BYTES:
        raise FetchError("响应体过大")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise FetchError("接口返回的不是 JSON") from e
    if ttl > 0:
        with _cache_lock:
            _cache[key] = (time.time() + ttl, parsed)
    return parsed


def race_json(urls, **kwargs):
    """双源竞速：两个地址同时请求，先成功返回的先用。"""
    urls = [u for u in urls if u]
    if len(urls) == 1:
        return fetch_json(urls[0], **kwargs)

    results = {}
    lock = threading.Lock()
    done = threading.Event()

    def worker(i, u):
        try:
            data = fetch_json(u, **kwargs)
        except Exception as e:  # 单个源失败不影响另一个
            data = e
        with lock:
            results[i] = data
        done.set()

    threads = [threading.Thread(target=worker, args=(i, u), daemon=True) for i, u in enumerate(urls)]
    for th in threads:
        th.start()
    done.wait(config.clamp_timeout(kwargs.get("timeout")) + 0.5)

    for i in range(len(urls)):
        value = results.get(i)
        if value is not None and not isinstance(value, Exception):
            return value
    for i in range(len(urls)):
        value = results.get(i)
        if isinstance(value, Exception):
            raise value
    raise FetchError("接口超时")


def clear_cache():
    with _cache_lock:
        _cache.clear()
