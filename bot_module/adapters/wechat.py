"""渠道适配层：微信验签 / 加解密 / 去重 / XML 封装。

两个老坑（上一版踩过，别按文档「改回去」）：
1. wx-crypt 0.0.3 的公众号通道用明文 signature（sha1(token,timestamp,nonce)）验签，
   不是文档里的 msg_signature。
2. Prpcrypt.encrypt 的 `if isinstance(text, bytes)` 判断写错，str 会 TypeError，
   入口层统一 monkey patch 成 bytes。

引擎不依赖微信：这里只把 XML 转成 (user_id, text)，再把回复封装回 XML。
"""
import hashlib
import hmac
import re
import threading
import time
import xml.etree.ElementTree as ET

from flask import Blueprint, current_app, request

from .. import config
from ..db import models as db
from ..engine import core

try:  # 没装 wx-crypt 也能跑明文模式
    from wx_crypt import WXBizMsgCrypt, WxChannel_Mp
    from wx_crypt.WXBizMsgCrypt3 import Prpcrypt as _Prpcrypt
except Exception:  # pragma: no cover
    WXBizMsgCrypt = None
    WxChannel_Mp = None
    _Prpcrypt = None

if _Prpcrypt is not None and not getattr(_Prpcrypt, "_patched", False):
    _orig_encrypt = _Prpcrypt.encrypt

    def _encrypt(self, text, receiveid):
        if isinstance(text, str):
            text = text.encode()
        return _orig_encrypt(self, text, receiveid)

    _Prpcrypt.encrypt = _encrypt
    _Prpcrypt._patched = True

bp = Blueprint("wx", __name__)
START_TS = time.time()

_seen_lock = threading.Lock()
_seen = {}


def seen_get(key):
    with _seen_lock:
        item = _seen.get(key)
        if not item:
            return None
        if item[0] < time.time():
            _seen.pop(key, None)
            return None
        return item[1]


def seen_put(key, plain_xml):
    now = time.time()
    with _seen_lock:
        if len(_seen) >= config.SEEN_MAX:
            for k in [k for k, v in _seen.items() if v[0] < now]:
                _seen.pop(k, None)
            while len(_seen) >= config.SEEN_MAX:
                _seen.pop(next(iter(_seen)), None)
        _seen[key] = (now + config.SEEN_TTL, plain_xml)


def crypto():
    if WXBizMsgCrypt is None:
        raise RuntimeError("没装 wx-crypt，只能用明文模式")
    return WXBizMsgCrypt(config.TOKEN, config.AES_KEY, config.APPID, WxChannel_Mp)


def calc_signature(timestamp, nonce):
    parts = sorted([config.TOKEN, timestamp or "", nonce or ""])
    return hashlib.sha1("".join(parts).encode()).hexdigest()


def check_signature(timestamp, nonce, signature):
    if not config.TOKEN or not signature:
        return False
    return hmac.compare_digest(calc_signature(timestamp, nonce), signature)


_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def esc_xml(s):
    s = _ILLEGAL_XML.sub("", str(s))
    return s.replace("]]>", "]]]]><![CDATA[>")


def reply_xml(to_user, from_user, content):
    head = (f"<xml><ToUserName><![CDATA[{esc_xml(to_user)}]]></ToUserName>"
            f"<FromUserName><![CDATA[{esc_xml(from_user)}]]></FromUserName>"
            f"<CreateTime>{int(time.time())}</CreateTime>")
    return (head + "<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{esc_xml(content)}]]></Content></xml>")


def wrap_reply(plain_xml, encrypted, nonce, ts):
    if not encrypted:
        return plain_xml, 200, {"Content-Type": "application/xml; charset=utf-8"}
    try:
        ret, out = crypto().EncryptMsg(plain_xml, nonce, ts)
    except Exception as e:  # pragma: no cover
        current_app.logger.warning("回复加密异常：%s", e)
        return "success", 200
    if ret != 0:  # pragma: no cover
        return "success", 200
    return out, 200, {"Content-Type": "application/xml; charset=utf-8"}


OK_RESPONSE = ("success", 200)


@bp.get("/health")
def health():
    flows = db.list_flows()
    return {
        "ok": True,
        "version": config.VERSION,
        "flows": len(flows),
        "enabled_flows": len([f for f in flows if f["is_enabled"]]),
        "sessions": db.count_sessions(),
        "encrypted_reply": bool(config.AES_KEY),
        "uptime_sec": int(time.time() - START_TS),
    }, 200


def _verify(ts, nonce, sig, echostr):
    if check_signature(ts, nonce, sig):
        return echostr, 200
    if config.AES_KEY:
        try:
            ret, echo = crypto().VerifyURL(sig, ts, nonce, echostr)
            if ret == 0:
                return echo, 200
        except Exception as e:  # pragma: no cover
            current_app.logger.warning("VerifyURL 异常：%s", e)
    return "invalid signature", 403


@bp.get("/wechat")
@bp.get("/wx_mp_cb")
def verify():
    a = request.args
    return _verify(a.get("timestamp", ""), a.get("nonce", ""),
                   a.get("signature", ""), a.get("echostr", ""))


@bp.post("/wechat")
@bp.post("/wx_mp_cb")
def callback():
    ts = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    body = request.data or b""
    encrypted = request.args.get("encrypt_type") == "aes" or b"<Encrypt>" in body

    if encrypted:
        if not config.AES_KEY:
            return OK_RESPONSE
        try:
            ret, xml_content = crypto().DecryptMsg(body, request.args.get("signature", ""), ts, nonce)
        except Exception as e:
            current_app.logger.warning("DecryptMsg 异常：%s", e)
            return OK_RESPONSE
        if ret != 0:
            return "invalid signature", 403
    else:
        if not check_signature(ts, nonce, request.args.get("signature", "")):
            return "invalid signature", 403
        try:
            xml_content = body.decode("utf-8")
        except Exception:
            return OK_RESPONSE

    try:
        root = ET.fromstring(xml_content)
    except Exception:
        return OK_RESPONSE

    def field(tag):
        el = root.find(tag)
        return el.text if el is not None and el.text else ""

    from_user, to_user = field("FromUserName"), field("ToUserName")
    msg_type, event = field("MsgType"), field("Event")

    key = field("MsgId") or "h:" + hashlib.sha1(
        "|".join([from_user, msg_type, event, field("CreateTime"),
                  field("Content"), field("EventKey")]).encode()).hexdigest()
    cached = seen_get(key)
    if cached is not None:
        return wrap_reply(cached, encrypted, nonce, ts)

    settings = db.get_settings()
    try:
        if msg_type == "event":
            result = core.handle_event(from_user, event, settings) if event in ("subscribe", "unsubscribe") else {"reply": ""}
        elif msg_type == "text":
            result = core.handle_message(from_user, field("Content"))
        else:
            result = {"reply": (settings.get("help") or settings.get("unknown") or "")
                      if settings.get("non_text") == "help" else ""}
    except Exception as e:  # pragma: no cover
        current_app.logger.exception("处理消息失败：%s", e)
        result = {"reply": "服务暂时出了点问题，请稍后再发一次。"}

    reply = (result or {}).get("reply") or ""
    if not reply:
        return OK_RESPONSE
    plain = reply_xml(from_user, to_user, reply)
    seen_put(key, plain)
    return wrap_reply(plain, encrypted, nonce, ts)
