"""HTTP 取数：SSRF 防护 + 超时上限 + 可选缓存。

只允许 http/https；域名解析出的 IP 命中私网 / 回环 / 链路本地 / 保留 / 组播一律拒绝。
本地调试可用 ALLOW_PRIVATE_URLS=1 显式放开（线上绝对不要开）。
"""
import ipaddress
import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import config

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


def _open_read(req, t):
    with _opener.open(req, timeout=t) as resp:
        return resp.read(config.MAX_FETCH_BYTES + 1)


def fetch_json(url, method="GET", headers=None, timeout=None, body=None,
               cache_ttl=0, user_agent=None):
    method = (method or "GET").upper()
    ttl = int(cache_ttl or 0)
    key = (method, url)
    if ttl > 0:
        with _cache_lock:
            item = _cache.get(key)
            if item and item[0] > time.time():
                return item[1]

    data = None
    req_headers = dict(headers or {})
    if user_agent:
        req_headers.setdefault("User-Agent", user_agent)
    if method in ("POST", "PUT", "PATCH"):
        payload = body if isinstance(body, str) else json.dumps(body or {}, ensure_ascii=False)
        data = payload.encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(encode_url(url), data=data, headers=req_headers, method=method)
    t = config.clamp_timeout(timeout)

    # socket 超时只管单次读写，DNS + 连接 + TLS + 分段读加起来会远超它，
    # 所以整段放进线程里跑，用 join 卡一个总预算，防止踩穿微信 5 秒红线。
    box = {}

    def work():
        try:
            check_url(url)
            box["raw"] = _open_read(req, t)
        except BaseException as e:          # noqa: BLE001 - 原样带回调用方
            box["err"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(t + 0.15)
    if th.is_alive():
        raise FetchError("接口超时")
    err = box.get("err")
    if isinstance(err, urllib.error.HTTPError):
        raise FetchError(f"接口返回 {err.code}") from err
    if isinstance(err, urllib.error.URLError):
        raise FetchError(f"请求失败：{err.reason}") from err
    if isinstance(err, socket.timeout):
        raise FetchError("接口超时") from err
    if isinstance(err, FetchError):
        raise err
    if err is not None:
        raise FetchError(f"请求失败：{err}") from err
    raw = box.get("raw") or b""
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
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise FetchError("接口返回的不是 JSON") from e
    if ttl > 0:
        with _cache_lock:
            _cache[key] = (time.time() + ttl, parsed)
    return parsed


def clear_cache():
    with _cache_lock:
        _cache.clear()
