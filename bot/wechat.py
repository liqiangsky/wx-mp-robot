"""微信侧：签名、加解密、去重、XML 组装、回调路由。

两个已踩过的坑，不要「按文档改」：
1. wx-crypt 0.0.3 的 MP 通道用明文 signature（sha1(token,timestamp,nonce)）验签，
   不是公众号文档里的 msg_signature。
2. Prpcrypt.encrypt 里 `if text is bytes` 判断写错，str 明文会直接 TypeError，
   必须在入口层 monkey patch，把 str 转成 bytes。
"""
import hashlib
import hmac
import re
import threading
import time
import xml.etree.ElementTree as ET

from flask import Blueprint, request

from . import config, dispatch, session, store

# 修复 wx-crypt 0.0.3 在 Python3 下加密报错
from wx_crypt import WXBizMsgCrypt, WxChannel_Mp
from wx_crypt.WXBizMsgCrypt3 import Prpcrypt as _Prpcrypt

if not getattr(_Prpcrypt, "_patched", False):
    _orig_encrypt = _Prpcrypt.encrypt

    def _encrypt(self, text, receiveid):
        if isinstance(text, str):
            text = text.encode()
        return _orig_encrypt(self, text, receiveid)

    _Prpcrypt.encrypt = _encrypt
    _Prpcrypt._patched = True

bp = Blueprint("wx", __name__)

START_TS = time.time()

# ---------------------------------------------------------------- 去重

_seen_lock = threading.Lock()
_seen = {}
SEEN_TTL = config.SEEN_TTL
SEEN_MAX = config.SEEN_MAX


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
        if len(_seen) >= SEEN_MAX:
            for k in [k for k, v in _seen.items() if v[0] < now]:
                _seen.pop(k, None)
            while len(_seen) >= SEEN_MAX:
                _seen.pop(next(iter(_seen)), None)
        _seen[key] = (now + SEEN_TTL, plain_xml)


# ---------------------------------------------------------------- 加解密

def crypto():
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
    if isinstance(content, dict) and not isinstance(content.get("news"), list):
        content = content.get("text") or ""
    if isinstance(content, dict) and isinstance(content.get("news"), list):
        items = "".join(
            f"<item><Title><![CDATA[{esc_xml(a.get('title', ''))}]]></Title>"
            f"<Description><![CDATA[{esc_xml(a.get('description', ''))}]]></Description>"
            f"<PicUrl><![CDATA[{esc_xml(a.get('picUrl', ''))}]]></PicUrl>"
            f"<Url><![CDATA[{esc_xml(a.get('url', ''))}]]></Url></item>"
            for a in content["news"]
        )
        return (head + "<MsgType><![CDATA[news]]></MsgType>"
                f"<ArticleCount>{len(content['news'])}</ArticleCount>"
                f"<Articles>{items}</Articles></xml>")
    return (head + "<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{esc_xml(content)}]]></Content></xml>")


def wrap_reply(plain_xml, encrypted, nonce, ts):
    if not encrypted:
        return plain_xml, 200, {"Content-Type": "application/xml; charset=utf-8"}
    ret, out = crypto().EncryptMsg(plain_xml, nonce, ts)
    if ret != 0:
        print(f"回复加密失败 ret={ret}", flush=True)
        return "success", 200
    return out, 200, {"Content-Type": "application/xml; charset=utf-8"}


OK_RESPONSE = ("success", 200)


# ---------------------------------------------------------------- 路由

@bp.get("/health")
def health():
    rules = store.load_store()
    features = store.load_features()
    return {
        "ok": True,
        "version": config.VERSION,
        "rules": len(rules["rules"]),
        "features": len(features["nodes"]) + (1 if features.get("root") else 0),
        "sessions": session.count(),
        "encrypted_reply": bool(config.AES_KEY),
        "uptime_sec": int(time.time() - START_TS),
    }, 200


@bp.get("/wx_mp_cb")
def verify():
    args = request.args
    ts = args.get("timestamp", "")
    nonce = args.get("nonce", "")
    sig = args.get("signature", "")
    echostr = args.get("echostr", "")
    if check_signature(ts, nonce, sig):
        return echostr, 200
    if config.AES_KEY:
        try:
            ret, echo = crypto().VerifyURL(sig, ts, nonce, echostr)
            if ret == 0:
                return echo, 200
        except Exception as e:
            print(f"VerifyURL 异常：{e}", flush=True)
    print(f"URL 校验失败 ts={ts} nonce={nonce} sig={sig or '(空)'}", flush=True)
    return "invalid signature", 403


def _msg_key(root, from_user, msg_type, event):
    msg_id = root.findtext("MsgId") or ""
    if msg_id:
        return f"id:{from_user}:{msg_id}"
    parts = [from_user, msg_type, event or "", root.findtext("CreateTime") or "",
             root.findtext("Content") or "", root.findtext("EventKey") or "",
             root.findtext("MediaId") or ""]
    return "h:" + hashlib.sha1("|".join(parts).encode()).hexdigest()


@bp.post("/wx_mp_cb")
def callback():
    ts = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    body = request.data or b""
    encrypted = request.args.get("encrypt_type") == "aes" or b"<Encrypt>" in body

    if encrypted:
        if not config.AES_KEY:
            print("收到加密消息，但没有配置 WX_MP_AES_KEY，已忽略", flush=True)
            return OK_RESPONSE
        try:
            ret, xml_content = crypto().DecryptMsg(body, request.args.get("signature", ""), ts, nonce)
        except Exception as e:
            print(f"DecryptMsg 异常：{e}", flush=True)
            return OK_RESPONSE
        if ret != 0:
            print(f"消息解密/验签失败 ret={ret}（检查 AppID、Token、EncodingAESKey 是否一致）", flush=True)
            return "invalid signature", 403
    else:
        if not check_signature(ts, nonce, request.args.get("signature", "")):
            print("明文消息验签失败（检查 WX_MP_TOKEN 是否与后台一致）", flush=True)
            return "invalid signature", 403
        try:
            xml_content = body.decode("utf-8")
        except Exception:
            return OK_RESPONSE

    try:
        root = ET.fromstring(xml_content)
    except Exception as e:
        print(f"消息 XML 解析失败：{e}", flush=True)
        return OK_RESPONSE

    def field(tag):
        el = root.find(tag)
        return el.text if el is not None and el.text else ""

    from_user, to_user = field("FromUserName"), field("ToUserName")
    msg_type, event = field("MsgType"), field("Event")

    key = _msg_key(root, from_user, msg_type, event)
    cached = seen_get(key)
    if cached is not None:
        return wrap_reply(cached, encrypted, nonce, ts)

    rules = store.load_store()
    features = store.load_features()
    settings = rules["settings"]
    content = None  # None = 本次不回，直接 success
    try:
        if msg_type == "event":
            if event in ("subscribe", "unsubscribe"):
                content = dispatch.handle_event(rules, features, from_user, event)
            # SCAN / CLICK / VIEW 等一律静默
        elif msg_type == "text":
            content = dispatch.handle_message(rules, features, from_user, field("Content"))
        else:
            content = {"text": settings["help"]} if settings["non_text"] == "help" else None
    except Exception as e:
        print(f"处理消息失败：{e}", flush=True)
        content = {"text": "数据暂时拉取失败，请稍后再发一次"}

    if not content:
        return OK_RESPONSE

    plain = reply_xml(from_user, to_user, content)
    seen_put(key, plain)
    return wrap_reply(plain, encrypted, nonce, ts)
