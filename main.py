"""微信公众号自动回复机器人（通用版）

- 关键词回复规则存 rules.json（全匹配/模糊匹配、启用/停用）
- 后台管理页 /admin：首次访问设置管理密码，之后登录管理规则与文案，
  支持搜索过滤、测试回复、导出/导入 JSON（导入前自动备份）
- 新关注欢迎语、帮助文案、未知输入回复均可在后台修改
- 回调 /wx_mp_cb：同时兼容明文模式、兼容模式、安全模式（加密）
- 重复推送按 MsgId 去重，重试请求返回同一条回复，不会连发
- 探活 /health 返回 JSON

环境变量（不写死密钥）：
  WX_MP_APPID     公众号 AppID（安全模式下也作为 ReceiveId 校验）
  WX_MP_TOKEN     服务器配置 Token（必填）
  WX_MP_AES_KEY   EncodingAESKey 43 位（不填＝只支持明文/兼容模式）
  SERVER_PORT / PORT   监听端口，默认 5001
  COOKIE_SECURE   设为 1 时后台 Cookie 只走 HTTPS；默认 0，HTTP 也能登录

监听 0.0.0.0。
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, redirect, request, session, url_for

# 修复 wx-crypt 0.0.3 在 Python3 下加密报错：Prpcrypt.encrypt 里
# `if text is bytes` 判断写错，str 明文与 bytes 拼接直接 TypeError。
from wx_crypt import WXBizMsgCrypt, WxChannel_Mp
from wx_crypt.WXBizMsgCrypt3 import Prpcrypt as _Prpcrypt

_orig_encrypt = _Prpcrypt.encrypt


def _encrypt(self, text, receiveid):
    if isinstance(text, str):
        text = text.encode()
    return _orig_encrypt(self, text, receiveid)


_Prpcrypt.encrypt = _encrypt

VERSION = "0.2.0"

BASE_DIR = Path(__file__).resolve().parent
RULES_FILE = BASE_DIR / "rules.json"
ADMIN_FILE = BASE_DIR / "admin.json"
BACKUP_KEEP = 10

APPID = os.environ.get("WX_MP_APPID", "")
TOKEN = os.environ.get("WX_MP_TOKEN", "")
AES_KEY = os.environ.get("WX_MP_AES_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")

app = Flask(__name__)
app.secret_key = hashlib.sha256(f"{TOKEN}:{AES_KEY}:admin".encode()).hexdigest()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=COOKIE_SECURE, PERMANENT_SESSION_LIFETIME=timedelta(days=7))

START_TS = time.time()

DEFAULT_HELP = "发送关键词获取对应回复，发送「帮助」查看说明。"
DEFAULT_SETTINGS = {
    "help": DEFAULT_HELP,
    "welcome": "欢迎关注！\n" + DEFAULT_HELP,
    "unknown": "暂时不能理解你说的这个内容",
    # 图片/语音/位置等非文字消息：silent=不回复，help=回复帮助文案
    "non_text": "silent",
}
HELP_TRIGGERS = ("帮助", "help", "?", "？", "菜单")

_store_lock = threading.RLock()
_last_good_store = None

# ---------------------------------------------------------------- 规则存储


def _normalize_store(data):
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(data.get("settings"), dict):
        settings.update({k: v for k, v in data["settings"].items() if k in DEFAULT_SETTINGS})
    if settings.get("non_text") not in ("silent", "help"):
        settings["non_text"] = "silent"
    return {"rules": data["rules"], "settings": settings}


def load_store():
    """读 rules.json；文件损坏时备份原文件并回退到上一份可用数据，避免整个机器人失忆。"""
    global _last_good_store
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            raise ValueError("rules 字段缺失或不是列表")
        store = _normalize_store(data)
        _last_good_store = store
        return store
    except FileNotFoundError:
        return {"rules": [], "settings": dict(DEFAULT_SETTINGS)}
    except Exception as e:
        print(f"rules.json 读取失败：{e}", flush=True)
        try:
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copyfile(RULES_FILE, BASE_DIR / f"rules.corrupt.{ts}.json")
            print("已备份损坏文件为 rules.corrupt.*.json", flush=True)
        except Exception:
            pass
        if _last_good_store is not None:
            return _last_good_store
        return {"rules": [], "settings": dict(DEFAULT_SETTINGS)}


def save_store(store):
    with _store_lock:
        tmp = RULES_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(RULES_FILE)


def backup_rules(tag="import"):
    """把当前 rules.json 复制成 rules.backup.<tag>.<时间>.json，只保留最近 BACKUP_KEEP 份。"""
    if not RULES_FILE.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = BASE_DIR / f"rules.backup.{tag}.{ts}.json"
    try:
        shutil.copyfile(RULES_FILE, dest)
    except Exception as e:
        print(f"备份 rules.json 失败：{e}", flush=True)
        return None
    backups = sorted(BASE_DIR.glob("rules.backup.*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[BACKUP_KEEP:]:
        try:
            old.unlink()
        except Exception:
            pass
    return dest.name


# ---------------------------------------------------------------- 消息去重

_seen_lock = threading.Lock()
_seen = {}  # key -> (过期时间戳, 明文回复 XML)
SEEN_TTL = 300
SEEN_MAX = 3000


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


# ---------------------------------------------------------------- 规则匹配


def match_custom_reply(store, raw, mode):
    text = re.sub(r"\s+", "", str(raw or ""))
    if not text:
        return None
    lower = text.lower()
    for rule in store["rules"]:
        if rule.get("enabled") is False:
            continue
        match = "contains" if rule.get("match") == "contains" else "exact"
        if match != mode:
            continue
        hit = False
        for k in rule.get("keywords") or []:
            kw = re.sub(r"\s+", "", str(k)).lower()
            if kw and (lower == kw if mode == "exact" else kw in lower):
                hit = True
                break
        if not hit:
            continue
        if isinstance(rule.get("news"), list) and rule["news"]:
            return {"news": rule["news"][:8]}
        if isinstance(rule.get("reply"), str) and rule["reply"]:
            return rule["reply"]
    return None


def handle_text(store, raw):
    settings = store["settings"]
    exact = match_custom_reply(store, raw, "exact")
    if exact is not None:
        return exact
    probe = re.sub(r"\s+", "", str(raw or "").strip())
    if probe.lower() in HELP_TRIGGERS:
        return settings["help"]
    fuzzy = match_custom_reply(store, raw, "contains")
    if fuzzy is not None:
        return fuzzy
    return settings["unknown"]


# ---------------------------------------------------------------- 微信加解密


def crypto():
    return WXBizMsgCrypt(TOKEN, AES_KEY, APPID, WxChannel_Mp)


def calc_signature(timestamp, nonce):
    parts = sorted([TOKEN, timestamp or "", nonce or ""])
    return hashlib.sha1("".join(parts).encode()).hexdigest()


def check_signature(timestamp, nonce, signature):
    if not TOKEN or not signature:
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
    """按请求模式决定是否加密：明文模式直接返回 XML，加密模式用当前 nonce/ts 重新加密。"""
    if not encrypted:
        return plain_xml, 200, {"Content-Type": "application/xml; charset=utf-8"}
    ret, out = crypto().EncryptMsg(plain_xml, nonce, ts)
    if ret != 0:
        print(f"回复加密失败 ret={ret}", flush=True)
        return "success", 200
    return out, 200, {"Content-Type": "application/xml; charset=utf-8"}


OK_RESPONSE = ("success", 200)


# ---------------------------------------------------------------- 回调路由


@app.get("/health")
def health():
    store = load_store()
    return {"ok": True, "version": VERSION, "rules": len(store["rules"]),
            "encrypted_reply": bool(AES_KEY), "uptime_sec": int(time.time() - START_TS)}, 200


@app.get("/wx_mp_cb")
def wx_verify():
    args = request.args
    ts, nonce, sig = args.get("timestamp", ""), args.get("nonce", ""), args.get("signature", "")
    echostr = args.get("echostr", "")
    # 明文/兼容/安全模式：MP 通道的 URL 校验都是 sha1(token,timestamp,nonce) 比对后原样回 echostr
    if check_signature(ts, nonce, sig):
        return echostr, 200
    if AES_KEY:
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


@app.post("/wx_mp_cb")
def wx_callback():
    ts = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    body = request.data or b""
    encrypted = request.args.get("encrypt_type") == "aes" or b"<Encrypt>" in body

    if encrypted:
        if not AES_KEY:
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

    store = load_store()
    settings = store["settings"]
    content = None  # None 表示本次不回，直接回 success
    try:
        if msg_type == "event":
            if event == "subscribe":
                content = settings["welcome"]
            # unsubscribe（取关）、SCAN、CLICK、VIEW 等一律静默，避免打扰
        elif msg_type == "text":
            content = handle_text(store, field("Content"))
        else:
            # 图片/语音/视频/位置/链接/小程序等：默认不回，后台可切成回帮助文案
            content = settings["help"] if settings["non_text"] == "help" else None
    except Exception as e:
        print(f"处理消息失败：{e}", flush=True)
        content = "数据暂时拉取失败，请稍后再发一次"

    if not content:
        return OK_RESPONSE

    plain = reply_xml(from_user, to_user, content)
    seen_put(key, plain)
    return wrap_reply(plain, encrypted, nonce, ts)


# ---------------------------------------------------------------- 后台鉴权

_login_lock = threading.Lock()
_login_state = {}  # ip -> {"fails": n, "until": ts}
LOGIN_MAX_FAILS = 5


def client_ip():
    return request.remote_addr or "-"


def login_wait_seconds(ip):
    with _login_lock:
        st = _login_state.get(ip)
        if not st:
            return 0
        return max(0, int(st["until"] - time.time()))


def login_record_fail(ip):
    with _login_lock:
        st = _login_state.setdefault(ip, {"fails": 0, "until": 0})
        st["fails"] += 1
        if st["fails"] >= LOGIN_MAX_FAILS:
            st["until"] = time.time() + min(300, 30 * (st["fails"] - LOGIN_MAX_FAILS + 1))
        if len(_login_state) > 500:
            now = time.time()
            for k in [k for k, v in _login_state.items() if v["until"] < now and v["fails"] < LOGIN_MAX_FAILS]:
                _login_state.pop(k, None)


def login_reset(ip):
    with _login_lock:
        _login_state.pop(ip, None)


def admin_password_hash():
    try:
        return json.loads(ADMIN_FILE.read_text(encoding="utf-8")).get("password_hash")
    except Exception:
        return None


def set_admin_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    ADMIN_FILE.write_text(json.dumps({"password_hash": f"{salt}${digest.hex()}"}), encoding="utf-8")


def check_admin_password(password):
    stored = admin_password_hash()
    if not stored or "$" not in stored:
        return False
    salt, expect = stored.split("$", 1)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return hmac.compare_digest(digest.hex(), expect)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def csrf_ok():
    return hmac.compare_digest(request.form.get("csrf", ""), session.get("csrf", ""))


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


# ---------------------------------------------------------------- 后台渲染

ADMIN_CSS = """
*{box-sizing:border-box}body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;
background:#f4f6f8;color:#1f2329;margin:0}
.topbar{position:fixed;top:0;left:0;right:0;z-index:50;background:#fff;box-shadow:0 1px 6px rgba(0,0,0,.08);
padding:10px 18px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.topbar h1{font-size:17px;margin:0;white-space:nowrap}
.topbar input[type=text]{flex:1;min-width:180px;max-width:420px;padding:9px 12px;border:1px solid #ddd;border-radius:8px;font-size:14px}
.filters{display:flex;gap:6px;flex-wrap:wrap}
.filters button{background:#eef2f5;color:#444;padding:8px 12px}
.filters button.active{background:#07c160;color:#fff}
.layout{max-width:1440px;margin:0 auto;padding:76px 18px 30px;display:grid;grid-template-columns:minmax(0,1fr) 330px;gap:16px;align-items:start}
@media(max-width:900px){.layout{grid-template-columns:1fr;padding-top:130px}}
.card{background:#fff;border-radius:12px;padding:16px;margin:0 0 14px;box-shadow:0 1px 4px rgba(0,0,0,.06)}
.side{position:sticky;top:76px}
@media(max-width:900px){.side{position:static}}
h2{font-size:15px;margin:0 0 10px}
input[type=text],input[type=password],textarea,select{width:100%;padding:9px 10px;border:1px solid #ddd;
border-radius:8px;font-size:14px;margin:4px 0 10px;background:#fff}
textarea{min-height:76px;resize:vertical}
button{background:#07c160;color:#fff;border:none;border-radius:8px;padding:8px 14px;font-size:13px;cursor:pointer;white-space:nowrap}
button.danger{background:#e5484d}button.ghost{background:#eef7f1;color:#059e4f}button.grey{background:#eef2f5;color:#444}
button:hover{filter:brightness(.96)}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:#888;font-weight:600;padding:8px;border-bottom:1px solid #eee;white-space:nowrap}
td{padding:8px;border-bottom:1px solid #f0f0f0;vertical-align:middle}
tr:hover td{background:#fafcfb}
.kw{font-weight:700;word-break:break-all}
.tag{display:inline-block;padding:2px 8px;border-radius:20px;font-size:12px;white-space:nowrap}
.tag-exact{background:#e8f3ff;color:#1668c4}.tag-contains{background:#fff3e0;color:#b26a00}
.summary{color:#555;max-width:520px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ops{display:flex;gap:6px;justify-content:flex-end}
.switch{position:relative;width:40px;height:22px;flex:none}
.switch input{opacity:0;width:0;height:0}
.slider{position:absolute;inset:0;background:#ccc;border-radius:22px;cursor:pointer;transition:.2s}
.slider:before{content:'';position:absolute;width:16px;height:16px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s}
.switch input:checked + .slider{background:#07c160}
.switch input:checked + .slider:before{transform:translateX(18px)}
.muted{color:#888;font-size:12px}
.modal-bg{display:none;position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:100;align-items:center;justify-content:center;padding:16px}
.modal-bg.open{display:flex}
.modal{background:#fff;border-radius:14px;padding:20px;width:560px;max-width:100%;max-height:90vh;overflow:auto}
.modal h2{font-size:16px}
label{font-size:13px;color:#555}
#toast{position:fixed;top:70px;right:18px;z-index:200;background:#1f2329;color:#fff;padding:11px 16px;
border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:.25s;max-width:70vw}
#toast.show{opacity:.95}
.test-result{white-space:pre-wrap;word-break:break-all;background:#f7f9fa;border-radius:8px;padding:10px;font-size:13px;min-height:44px}
details.card summary{cursor:pointer;font-weight:600;font-size:14px}
.login-wrap{max-width:420px;margin:12vh auto;padding:0 16px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.footer{color:#888;font-size:12px;padding:10px 2px}
"""

_PLACEHOLDER = re.compile(r"__[A-Z][A-Z0-9_]*__")


def render(template, values):
    """单次正则替换占位符；用户内容里出现 __XXX__ 也不会被二次替换。"""
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(0), m.group(0)), template)


def admin_page(body, title="公众号机器人后台"):
    return (f"<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='robots' content='noindex,nofollow'><title>{esc(title)}</title>"
            f"<style>{ADMIN_CSS}</style></head><body>{body}</body></html>")


def login_page(title, extra="", password_hint="管理密码", button="登录"):
    return admin_page(
        f"<div class='login-wrap'><h1>{esc(title)}</h1>{extra}<div class='card'>"
        f"<form method='post'><input type='password' name='password' placeholder='{esc(password_hint)}'>"
        f"<button>{esc(button)}</button></form></div></div>")


def parse_keywords(raw):
    return [k.strip() for k in re.split(r"[,，\n]", raw or "") if k.strip()]


def apply_action(store, action):
    """执行后台提交的动作，返回 (msg, test_result)。调用方需已持有 _store_lock。"""
    msg, test_result = "", ""
    if action == "add":
        keywords = parse_keywords(request.form.get("keywords", ""))
        reply = request.form.get("reply", "").strip()
        if keywords and reply:
            store["rules"].insert(0, {"keywords": keywords,
                                      "match": "contains" if request.form.get("match") == "contains" else "exact",
                                      "reply": reply, "enabled": True,
                                      "created_at": int(time.time())})
            save_store(store)
            msg = "已添加规则"
        else:
            msg = "关键词和回复内容都不能为空"

    elif action in ("update", "delete", "toggle"):
        try:
            idx = int(request.form.get("idx", "-1"))
        except Exception:
            idx = -1
        if not 0 <= idx < len(store["rules"]):
            return "规则不存在（列表可能已刷新，请重试）", ""
        rule = store["rules"][idx]
        if action == "delete":
            store["rules"].pop(idx)
            msg = "已删除规则"
        elif action == "toggle":
            rule["enabled"] = rule.get("enabled") is False
            msg = "已启用规则" if rule["enabled"] else "已停用规则"
        else:
            keywords = parse_keywords(request.form.get("keywords", ""))
            if keywords:
                rule["keywords"] = keywords
            rule["match"] = "contains" if request.form.get("match") == "contains" else "exact"
            if "reply" in request.form:
                rule["reply"] = request.form.get("reply", "")
            msg = "已保存修改"
        save_store(store)

    elif action == "import":
        try:
            data = json.loads(request.form.get("import_json", ""))
            rules = data.get("rules") if isinstance(data, dict) else data
            if not isinstance(rules, list):
                raise ValueError("格式不对")
            clean = []
            for r in rules:
                if not isinstance(r, dict) or not r.get("keywords"):
                    continue
                clean.append({
                    "keywords": [str(k) for k in r["keywords"]],
                    "match": "contains" if r.get("match") == "contains" else "exact",
                    "reply": str(r.get("reply", "")),
                    "enabled": r.get("enabled") is not False,
                    **({"created_at": r["created_at"]} if r.get("created_at") else {}),
                    **({"news": r["news"]} if isinstance(r.get("news"), list) else {}),
                })
        except Exception:
            return "导入失败：JSON 格式不对", ""
        backup = backup_rules("import")
        store["rules"] = clean
        if isinstance(data, dict) and isinstance(data.get("settings"), dict):
            for key in ("help", "welcome", "unknown", "non_text"):
                if key in data["settings"]:
                    store["settings"][key] = str(data["settings"][key])
        _normalize_settings(store)
        save_store(store)
        msg = f"已导入 {len(clean)} 条规则" + (f"，原规则已备份为 {backup}" if backup else "")

    elif action == "settings":
        for key in ("help", "welcome", "unknown", "non_text"):
            if key in request.form:
                store["settings"][key] = request.form[key]
        _normalize_settings(store)
        save_store(store)
        msg = "文案已保存"

    elif action == "password":
        pw = request.form.get("password", "")
        if len(pw) >= 8:
            set_admin_password(pw)
            msg = "管理密码已修改"
        else:
            msg = "密码至少 8 位"

    elif action == "test":
        test_in = request.form.get("test_in", "")
        try:
            result = handle_text(store, test_in)
            if isinstance(result, dict):
                result = json.dumps(result, ensure_ascii=False)
        except Exception as e:
            result = f"（处理失败：{e}）"
        test_result = str(result)

    return msg, test_result


def _normalize_settings(store):
    if store["settings"].get("non_text") not in ("silent", "help"):
        store["settings"]["non_text"] = "silent"


@app.route("/admin", methods=["GET", "POST"])
def admin():
    ip = client_ip()
    if not admin_password_hash():
        if request.method == "POST":
            pw = request.form.get("password", "")
            if len(pw) < 8:
                return login_page("设置管理密码", "<div class='card'>密码至少 8 位。</div>",
                                  "管理密码（至少8位）", "设置并进入")
            set_admin_password(pw)
            session["admin"] = True
            session.permanent = True
            login_reset(ip)
            return redirect(url_for("admin"))
        return login_page("首次设置管理密码",
                          "<p class='muted' style='padding:0 2px'>这是公众号机器人后台，第一次进来先设一个管理密码，之后用它登录。</p>",
                          "管理密码（至少8位）", "设置并进入")

    if not session.get("admin"):
        wait = login_wait_seconds(ip)
        if wait > 0:
            return login_page("机器人后台登录",
                              f"<div class='card'>尝试次数过多，请 {wait} 秒后再试。</div>")
        if request.method == "POST":
            if check_admin_password(request.form.get("password", "")):
                session["admin"] = True
                session.permanent = True
                login_reset(ip)
                return redirect(url_for("admin"))
            login_record_fail(ip)
            time.sleep(0.4)
            return login_page("机器人后台登录", "<div class='card'>密码不对</div>")
        return login_page("机器人后台登录")

    msg, test_result = "", ""
    if request.method == "POST":
        if not csrf_ok():
            return "csrf error", 400
        action = request.form.get("action", "")
        if action == "logout":
            session.clear()
            return redirect(url_for("admin"))
        with _store_lock:  # RLock：save_store 内部再加锁也安全，读改写全程串行
            store = load_store()
            msg, test_result = apply_action(store, action)
            store = load_store() if action == "import" else store

    store = load_store()
    csrf = csrf_token()
    rows = ""
    for i, rule in enumerate(store["rules"]):
        kws = ", ".join(rule.get("keywords") or [])
        enabled = rule.get("enabled") is not False
        match = "contains" if rule.get("match") == "contains" else "exact"
        summary = str(rule.get("reply", "")).replace("\n", " ")
        rows += (
            f"<tr class='rule-row' data-idx='{i}' data-match='{match}' "
            f"data-enabled='{'1' if enabled else '0'}' data-created='{rule.get('created_at') or 0}' "
            f"data-search='{esc((kws + ' ' + summary).lower())}'>"
            f"<td class='kw'>{esc(kws)}</td>"
            f"<td><span class='tag tag-{match}'>{'模糊匹配' if match == 'contains' else '全匹配'}</span></td>"
            f"<td><form method='post' style='margin:0'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='idx' value='{i}'>"
            f"<label class='switch' title='{'已启用，点击停用' if enabled else '已停用，点击启用'}'>"
            f"<input type='checkbox' {'checked' if enabled else ''} onchange=\"this.form.querySelector('[name=action]').click()\">"
            f"<span class='slider'></span></label>"
            f"<button name='action' value='toggle' style='display:none'></button></form></td>"
            f"<td><div class='summary' title='{esc(summary)}'>{esc(summary)}</div></td>"
            f"<td><div class='ops'>"
            f"<button type='button' class='ghost' onclick='openEdit({i})'>编辑</button>"
            f"<button type='button' class='grey' onclick='copyReply({i})'>复制</button>"
            f"<button type='button' class='danger' onclick='openDelete({i})'>删除</button>"
            f"</div></td></tr>"
        )
    s = store["settings"]
    rules_json = json.dumps(store["rules"], ensure_ascii=False).replace("</", "<\\/")
    export_json = json.dumps(store, ensure_ascii=False).replace("</", "<\\/")
    non_text_opts = "".join(
        f"<option value='{v}'{' selected' if s['non_text'] == v else ''}>{label}</option>"
        for v, label in (("silent", "不回复（推荐）"), ("help", "回复帮助文案"))
    )
    body = """
<div class='topbar'>
  <h1>公众号机器人后台</h1>
  <input type='text' id='search' placeholder='搜索关键词或回复内容…' oninput='applyFilter()'>
  <div class='filters' id='filters'>
    <button type='button' class='active' data-f='all' onclick='setFilter(this)'>全部</button>
    <button type='button' data-f='exact' onclick='setFilter(this)'>全匹配</button>
    <button type='button' data-f='contains' onclick='setFilter(this)'>模糊匹配</button>
    <button type='button' data-f='on' onclick='setFilter(this)'>已启用</button>
    <button type='button' data-f='off' onclick='setFilter(this)'>已停用</button>
  </div>
  <button type='button' onclick='openAdd()'>+ 添加规则</button>
  <form method='post' style='margin:0'><input type='hidden' name='csrf' value='__CSRF__'>
  <button class='grey' name='action' value='logout'>退出登录</button></form>
</div>
<div id='toast'></div>
<div class='layout'>
  <main>
    <div class='card'>
      <div class='row' style='justify-content:space-between'>
        <h2 style='margin:0'>关键词规则</h2>
        <div class='row'>
          <select id='sort' onchange='applySort()' style='width:auto;margin:0;padding:7px'>
            <option value='default'>默认排序</option>
            <option value='match'>按匹配方式</option>
            <option value='created'>按创建时间</option>
          </select>
          <button type='button' class='grey' onclick='exportJson()'>导出 JSON</button>
          <button type='button' class='grey' onclick="document.getElementById('importFile').click()">导入 JSON</button>
          <input type='file' id='importFile' accept='.json,application/json' style='display:none' onchange='importJson(this)'>
        </div>
      </div>
      <p class='muted'>发「帮助」回复帮助文案；其余回复由下面的关键词规则决定。导入会覆盖现有规则，但覆盖前会自动备份一份。</p>
      <div style='overflow-x:auto'><table>
        <thead><tr><th>关键词</th><th>匹配</th><th>状态</th><th>回复摘要</th><th style='text-align:right'>操作</th></tr></thead>
        <tbody id='ruleBody'>__ROWS__</tbody>
      </table></div>
      <div class='footer' id='countLine'></div>
    </div>
  </main>
  <aside class='side'>
    <div class='card'>
      <h2>测试回复</h2>
      <form method='post'>
        <input type='hidden' name='csrf' value='__CSRF__'>
        <input type='text' name='test_in' placeholder='模拟用户发送，如：某个关键词 / 帮助' value='__TEST_IN__'>
        <button name='action' value='test' style='width:100%'>测试</button>
      </form>
      <p class='muted'>回复效果：</p>
      <div class='test-result'>__TEST_RESULT__</div>
    </div>
    <details class='card'>
      <summary>文案设置</summary>
      <form method='post' style='margin-top:10px'>
        <input type='hidden' name='csrf' value='__CSRF__'>
        <label>帮助文案（发「帮助」时回复）</label><textarea name='help'>__HELP__</textarea>
        <label>新关注欢迎语</label><textarea name='welcome' style='min-height:120px'>__WELCOME__</textarea>
        <label>听不懂时回复</label><input type='text' name='unknown' value='__UNKNOWN__'>
        <label>收到图片/语音等非文字消息</label>
        <select name='non_text'>__NON_TEXT_OPTIONS__</select>
        <button name='action' value='settings'>保存文案</button>
      </form>
    </details>
    <details class='card'>
      <summary>修改管理密码</summary>
      <form method='post' style='margin-top:10px'>
        <input type='hidden' name='csrf' value='__CSRF__'>
        <input type='password' name='password' placeholder='新密码（至少8位）'>
        <button name='action' value='password'>修改密码</button>
      </form>
    </details>
    <div class='footer'>v__VERSION__ · 规则文件 rules.json</div>
  </aside>
</div>

<div class='modal-bg' id='ruleModal'>
  <div class='modal'>
    <h2 id='modalTitle'>添加规则</h2>
    <form method='post' id='ruleForm'>
      <input type='hidden' name='csrf' value='__CSRF__'>
      <input type='hidden' name='idx' id='fIdx' value=''>
      <label>关键词（多个用逗号分隔）</label>
      <input type='text' name='keywords' id='fKeywords' placeholder='如：教程'>
      <label>匹配方式</label>
      <select name='match' id='fMatch'>
        <option value='exact'>全匹配（发的一模一样才回）</option>
        <option value='contains'>模糊匹配（包含关键词就回）</option>
      </select>
      <label>回复内容</label>
      <textarea name='reply' id='fReply' style='min-height:110px' placeholder='回复文字，链接直接贴'></textarea>
      <div class='row' style='justify-content:flex-end'>
        <button type='button' class='grey' onclick='closeModal()'>取消</button>
        <button name='action' id='fAction' value='add'>保存</button>
      </div>
    </form>
  </div>
</div>

<div class='modal-bg' id='deleteModal'>
  <div class='modal' style='width:420px'>
    <h2>删除规则</h2>
    <p id='deleteText' style='font-size:14px'></p>
    <form method='post'>
      <input type='hidden' name='csrf' value='__CSRF__'>
      <input type='hidden' name='idx' id='dIdx' value=''>
      <div class='row' style='justify-content:flex-end'>
        <button type='button' class='grey' onclick='closeDelete()'>取消</button>
        <button class='danger' name='action' value='delete'>确定删除</button>
      </div>
    </form>
  </div>
</div>

<form method='post' id='importForm' style='display:none'>
  <input type='hidden' name='csrf' value='__CSRF__'>
  <input type='hidden' name='action' value='import'>
  <textarea name='import_json' id='importJson'></textarea>
</form>

<script>
var RULES = __RULES_JSON__;
var EXPORT_DATA = __EXPORT_JSON__;
var TOTAL = __TOTAL__;
var currentFilter = 'all';
function toast(text){
  var t = document.getElementById('toast');
  t.textContent = text; t.classList.add('show');
  setTimeout(function(){ t.classList.remove('show'); }, 2600);
}
function setFilter(btn){
  currentFilter = btn.dataset.f;
  var bs = document.querySelectorAll('#filters button');
  for (var i=0;i<bs.length;i++) bs[i].classList.toggle('active', bs[i]===btn);
  applyFilter();
}
function applyFilter(){
  var q = document.getElementById('search').value.trim().toLowerCase();
  var rows = document.querySelectorAll('.rule-row');
  var shown = 0;
  rows.forEach(function(r){
    var ok = true;
    if (currentFilter==='exact' || currentFilter==='contains') ok = r.dataset.match===currentFilter;
    if (currentFilter==='on') ok = r.dataset.enabled==='1';
    if (currentFilter==='off') ok = r.dataset.enabled==='0';
    if (ok && q) ok = r.dataset.search.indexOf(q) >= 0;
    r.style.display = ok ? '' : 'none';
    if (ok) shown++;
  });
  document.getElementById('countLine').textContent =
    '共 ' + TOTAL + ' 条规则' + (shown!==TOTAL ? '，当前显示 ' + shown + ' 条' : '');
}
function applySort(){
  var mode = document.getElementById('sort').value;
  var body = document.getElementById('ruleBody');
  var rows = Array.prototype.slice.call(body.querySelectorAll('.rule-row'));
  rows.sort(function(a,b){
    if (mode==='match') return a.dataset.match < b.dataset.match ? -1 : 1;
    if (mode==='created') return (Number(b.dataset.created)||0) - (Number(a.dataset.created)||0);
    return Number(a.dataset.idx) - Number(b.dataset.idx);
  });
  rows.forEach(function(r){ body.appendChild(r); });
}
function openAdd(){
  document.getElementById('modalTitle').textContent = '添加规则';
  document.getElementById('fIdx').value = '';
  document.getElementById('fKeywords').value = '';
  document.getElementById('fMatch').value = 'exact';
  document.getElementById('fReply').value = '';
  document.getElementById('fAction').value = 'add';
  document.getElementById('ruleModal').classList.add('open');
  document.getElementById('fKeywords').focus();
}
function openEdit(i){
  var r = RULES[i];
  document.getElementById('modalTitle').textContent = '编辑规则';
  document.getElementById('fIdx').value = i;
  document.getElementById('fKeywords').value = (r.keywords||[]).join(', ');
  document.getElementById('fMatch').value = r.match==='contains' ? 'contains' : 'exact';
  document.getElementById('fReply').value = r.reply || '';
  document.getElementById('fAction').value = 'update';
  document.getElementById('ruleModal').classList.add('open');
}
function closeModal(){ document.getElementById('ruleModal').classList.remove('open'); }
function openDelete(i){
  document.getElementById('dIdx').value = i;
  document.getElementById('deleteText').textContent =
    '确定删除关键词「' + (RULES[i].keywords||[]).join(', ') + '」这条规则吗？';
  document.getElementById('deleteModal').classList.add('open');
}
function closeDelete(){ document.getElementById('deleteModal').classList.remove('open'); }
function copyReply(i){
  var text = RULES[i].reply || '';
  function done(){ toast('回复内容已复制'); }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, function(){ fallbackCopy(text); done(); });
  } else { fallbackCopy(text); done(); }
}
function fallbackCopy(text){
  var ta = document.createElement('textarea');
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch(e) {}
  document.body.removeChild(ta);
}
function exportJson(){
  var blob = new Blob([JSON.stringify(EXPORT_DATA, null, 2)], {type:'application/json'});
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'wx-robot-rules.json';
  a.click();
  URL.revokeObjectURL(a.href);
  toast('已导出 ' + TOTAL + ' 条规则');
}
function importJson(input){
  var file = input.files[0];
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function(){
    try {
      var data = JSON.parse(reader.result);
      var rules = Array.isArray(data) ? data : data.rules;
      if (!Array.isArray(rules)) throw new Error('bad');
      if (!confirm('导入将覆盖现有 ' + TOTAL + ' 条规则（会先自动备份），确定导入 ' + rules.length + ' 条吗？')) return;
      document.getElementById('importJson').value = reader.result;
      document.getElementById('importForm').submit();
    } catch(e) { toast('导入失败：JSON 格式不对'); }
  };
  reader.readAsText(file);
  input.value = '';
}
document.querySelectorAll('.modal-bg').forEach(function(m){
  m.addEventListener('click', function(e){ if (e.target===m) m.classList.remove('open'); });
});
applyFilter();
var MSG = __MSG_JSON__;
if (MSG) toast(MSG);
</script>
"""
    values = {
        "__CSRF__": csrf,
        "__ROWS__": rows,
        "__TEST_IN__": esc(request.form.get("test_in", "") if request.method == "POST" else ""),
        "__TEST_RESULT__": esc(test_result),
        "__HELP__": esc(s["help"]),
        "__WELCOME__": esc(s["welcome"]),
        "__UNKNOWN__": esc(s["unknown"]),
        "__NON_TEXT_OPTIONS__": non_text_opts,
        "__RULES_JSON__": rules_json,
        "__EXPORT_JSON__": export_json,
        "__TOTAL__": str(len(store["rules"])),
        "__MSG_JSON__": json.dumps(msg, ensure_ascii=False),
        "__VERSION__": VERSION,
    }
    return admin_page(render(body, values))


def main():
    missing = [k for k, v in [("WX_MP_APPID", APPID), ("WX_MP_TOKEN", TOKEN)] if not v]
    if missing:
        raise SystemExit(f"缺少环境变量: {', '.join(missing)}")
    port = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or 5001)
    mode = "安全/兼容模式（含加密）" if AES_KEY else "仅明文模式（未配置 WX_MP_AES_KEY，加密消息将被忽略）"
    print(f"wx-mp-robot v{VERSION} listening on 0.0.0.0:{port} "
          f"path=/wx_mp_cb admin=/admin health=/health cookie_secure={COOKIE_SECURE}", flush=True)
    print(f"消息模式：{mode}", flush=True)
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
