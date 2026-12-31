"""wx-mp-robot 冒烟测试：本地起 Flask test_client，把回调与后台的关键路径跑一遍。

用法：.venv\\Scripts\\python.exe smoke_test.py
不读写真实的 rules.json / admin.json，全部落在临时目录。
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

APPID = "wx0000000000000000"
TOKEN = "testtoken"
AES_KEY = base64.b64encode(bytes(range(32))).decode().rstrip("=")

os.environ["WX_MP_APPID"] = APPID
os.environ["WX_MP_TOKEN"] = TOKEN
os.environ["WX_MP_AES_KEY"] = AES_KEY
os.environ.pop("COOKIE_SECURE", None)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import main  # noqa: E402
from wx_crypt.WXBizMsgCrypt3 import Prpcrypt  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="wxrobot-"))
main.BASE_DIR = TMP
main.RULES_FILE = TMP / "rules.json"
main.ADMIN_FILE = TMP / "admin.json"
main.RULES_FILE.write_text(json.dumps({
    "rules": [
        {"keywords": ["教程"], "match": "exact", "reply": "教程在这里：https://example.com/a?b=1&c=2", "enabled": True},
        {"keywords": ["价格", "报价"], "match": "contains", "reply": "价格请看菜单", "enabled": True},
        {"keywords": ["停用的"], "match": "exact", "reply": "不该出现的回复", "enabled": False},
    ],
    "settings": {"help": "帮助文案", "welcome": "欢迎关注", "unknown": "没听懂"},
}, ensure_ascii=False), encoding="utf-8")

client = main.app.test_client()
passed = failed = 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  [OK] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {extra}")


def sig(ts, nonce):
    return hashlib.sha1("".join(sorted([TOKEN, ts, nonce])).encode()).hexdigest()


def text_msg(content, msg_id="1001", from_user="openid_A"):
    return (f"<xml><ToUserName><![CDATA[{APPID}]]></ToUserName>"
            f"<FromUserName><![CDATA[{from_user}]]></FromUserName>"
            f"<CreateTime>1700000001</CreateTime>"
            f"<MsgType><![CDATA[text]]></MsgType>"
            f"<Content><![CDATA[{content}]]></Content>"
            f"<MsgId>{msg_id}</MsgId></xml>")


def event_msg(event, from_user="openid_A"):
    return (f"<xml><ToUserName><![CDATA[{APPID}]]></ToUserName>"
            f"<FromUserName><![CDATA[{from_user}]]></FromUserName>"
            f"<CreateTime>1700000002</CreateTime>"
            f"<MsgType><![CDATA[event]]></MsgType>"
            f"<Event><![CDATA[{event}]]></Event></xml>")


def image_msg(from_user="openid_A", msg_id="2002"):
    return (f"<xml><ToUserName><![CDATA[{APPID}]]></ToUserName>"
            f"<FromUserName><![CDATA[{from_user}]]></FromUserName>"
            f"<CreateTime>1700000003</CreateTime>"
            f"<MsgType><![CDATA[image]]></MsgType>"
            f"<PicUrl><![CDATA[http://x/y.jpg]]></PicUrl>"
            f"<MediaId><![CDATA[media_1]]></MediaId>"
            f"<MsgId>{msg_id}</MsgId></xml>")


TS, NONCE = "1700000100", "nonce123"


def post_plain(xml, ts=TS, nonce=NONCE, s=None):
    s = s if s is not None else sig(ts, nonce)
    return client.post(f"/wx_mp_cb?signature={s}&timestamp={ts}&nonce={nonce}&openid=o1",
                       data=xml.encode("utf-8"), content_type="text/xml")


def post_encrypted(xml, ts=TS, nonce=NONCE):
    ret, body = main.crypto().EncryptMsg(xml, nonce, ts)
    assert ret == 0, ret
    return client.post(
        f"/wx_mp_cb?signature={sig(ts, nonce)}&timestamp={ts}&nonce={nonce}&encrypt_type=aes&openid=o1",
        data=body.encode("utf-8"), content_type="text/xml")


def decrypt_reply(raw):
    root = ET.fromstring(raw)
    enc = root.findtext("Encrypt")
    pc = Prpcrypt(base64.b64decode(AES_KEY + "="))
    ret, plain = pc.decrypt(enc, APPID)
    assert ret == 0, ret
    return plain.decode("utf-8")


print("1. URL 校验（明文/兼容/安全三种模式共用签名规则）")
r = client.get(f"/wx_mp_cb?signature={sig(TS, NONCE)}&timestamp={TS}&nonce={NONCE}&echostr=echo_ok")
check("正确签名回 echostr", r.status_code == 200 and r.data == b"echo_ok", (r.status_code, r.data))
r = client.get(f"/wx_mp_cb?signature=deadbeef&timestamp={TS}&nonce={NONCE}&echostr=echo_ok")
check("错误签名 403", r.status_code == 403, r.status_code)
r = client.get("/wx_mp_cb")
check("空参数 403", r.status_code == 403, r.status_code)

print("2. 明文模式消息（老代码在明文模式下完全失效）")
r = post_plain(text_msg("教程", msg_id="3001"))
body = r.data.decode("utf-8", "ignore")
check("全匹配命中且是明文 XML", r.status_code == 200 and "<Content><![CDATA[教程在这里" in body, body[:200])
check("& 未被破坏", "a?b=1&amp;c=2" not in body and "b=1&c=2" in body, body[:300])
check("返回给发消息的人", "<ToUserName><![CDATA[openid_A]]>" in body, body[:200])

r = post_plain(text_msg("这个价格多少", msg_id="3002", from_user="openid_B"))
check("模糊匹配命中", "价格请看菜单" in r.data.decode("utf-8", "ignore"), r.data[:200])

r = post_plain(text_msg("帮助", msg_id="3003", from_user="openid_C"))
check("帮助触发帮助文案", "帮助文案" in r.data.decode("utf-8", "ignore"), r.data[:200])

r = post_plain(text_msg("随便说点", msg_id="3004", from_user="openid_D"))
check("未知输入回兜底文案", "没听懂" in r.data.decode("utf-8", "ignore"), r.data[:200])

r = post_plain(text_msg("停用的", msg_id="3005", from_user="openid_E"))
check("停用规则不回复", "不该出现的回复" not in r.data.decode("utf-8", "ignore"), r.data[:200])

print("3. 签名校验与重放")
r = post_plain(text_msg("教程", msg_id="3006", from_user="openid_F"), s="badbadbad")
check("明文消息签名错 403", r.status_code == 403, r.status_code)

r1 = post_plain(text_msg("教程", msg_id="4001", from_user="openid_G"))
r2 = post_plain(text_msg("教程", msg_id="4001", from_user="openid_G"))
r3 = post_plain(text_msg("教程", msg_id="4001", from_user="openid_G"))
check("同一 MsgId 重试三次返回同一条回复（不连发）",
      r1.data == r2.data == r3.data and b"\xe6\x95\x99\xe7\xa8\x8b" in r1.data, r1.data[:120])
r4 = post_plain(text_msg("教程", msg_id="4002", from_user="openid_G"))
check("新 MsgId 正常回复", "教程在这里" in r4.data.decode("utf-8", "ignore"), r4.data[:120])

print("4. 非文字消息与事件")
r = post_plain(image_msg())
check("图片消息默认静默", r.data == b"success", r.data[:80])
r = post_plain(event_msg("subscribe", from_user="openid_H"))
check("新关注回欢迎语", "欢迎关注" in r.data.decode("utf-8", "ignore"), r.data[:120])
r = post_plain(event_msg("unsubscribe", from_user="openid_I"))
check("取关静默", r.data == b"success", r.data[:80])
r = post_plain(event_msg("SCAN", from_user="openid_J"))
check("扫码事件静默", r.data == b"success", r.data[:80])

store = main.load_store()
store["settings"]["non_text"] = "help"
main.save_store(store)
r = post_plain(image_msg(from_user="openid_K", msg_id="2003"))
check("切成 help 后图片回帮助文案", "帮助文案" in r.data.decode("utf-8", "ignore"), r.data[:120])
store["settings"]["non_text"] = "silent"
main.save_store(store)

print("5. 加密模式（安全/兼容模式）")
r = post_encrypted(text_msg("教程", msg_id="5001", from_user="openid_L"))
check("加密请求 200 且返回密文", r.status_code == 200 and b"<Encrypt>" in r.data, (r.status_code, r.data[:120]))
plain = decrypt_reply(r.data)
check("解出正确回复", "教程在这里" in plain, plain[:160])
check("回复里 ToUserName 正确", "<ToUserName><![CDATA[openid_L]]>" in plain, plain[:200])

r = post_encrypted(image_msg(from_user="openid_M", msg_id="2004"))
check("加密模式下图片静默 success", r.data == b"success", r.data[:80])

r = client.post(f"/wx_mp_cb?signature=wrong&timestamp={TS}&nonce={NONCE}&encrypt_type=aes",
                data=b"<xml><Encrypt><![CDATA[AAAA]]></Encrypt></xml>", content_type="text/xml")
check("加密消息验签失败返回 403", r.status_code == 403, r.status_code)

r = client.post(f"/wx_mp_cb?signature={sig(TS, NONCE)}&timestamp={TS}&nonce={NONCE}&encrypt_type=aes",
                data=b"<xml>not encrypted</xml>", content_type="text/xml")
check("encrypt_type=aes 但无 Encrypt 字段不至于 500", r.status_code in (200, 403), r.status_code)

print("6. rules.json 损坏时的自愈")
before = [r["keywords"] for r in main.load_store()["rules"]]
main.RULES_FILE.write_text("{ this is not json", encoding="utf-8")
store = main.load_store()
check("坏文件时沿用上一份可用规则", len(store["rules"]) == len(before), (len(store["rules"]), len(before)))
check("坏文件已备份", len(list(TMP.glob("rules.corrupt.*.json"))) == 1, list(TMP.iterdir()))
r = post_plain(text_msg("教程", msg_id="6001", from_user="openid_N"))
check("坏文件期间机器人仍能正常回复", "教程在这里" in r.data.decode("utf-8", "ignore"), r.data[:120])
main.RULES_FILE.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")

print("7. 导入自动备份")
name = main.backup_rules("import")
check("备份文件生成", name is not None and (TMP / name).exists(), name)
for i in range(13):
    (TMP / f"rules.backup.import.2020010{i % 10}-00000{i % 10}.json").write_text("{}", encoding="utf-8")
main.backup_rules("import")
kept = sorted(p.name for p in TMP.glob("rules.backup.*.json"))
check(f"备份只保留 {main.BACKUP_KEEP} 份", len(kept) <= main.BACKUP_KEEP, kept)

print("8. 后台登录与占位符注入（原代码 Secure Cookie 会导致 HTTP 下登录失败）")
r = client.post("/admin", data={"password": "testpass123"}, follow_redirects=False)
check("首次设置密码后 302", r.status_code == 302, r.status_code)
r = client.get("/admin")
check("会话 Cookie 在 HTTP 下生效，后台可打开", r.status_code == 200 and "关键词规则" in r.data.decode(), r.status_code)
r = client.post("/admin", data={"csrf": "x", "action": "add", "keywords": "注入测试",
                                "match": "exact", "reply": "__HELP__ __CSRF__ 原样保留"})
check("缺 csrf 被拒", r.status_code == 400, r.status_code)
csrf = None
with client.session_transaction() as sess:
    csrf = sess.get("csrf")
r = client.post("/admin", data={"csrf": csrf, "action": "add", "keywords": "注入测试",
                                "match": "exact", "reply": "__HELP__ 原样保留"})
html = r.data.decode("utf-8", "ignore")
check("规则含 __HELP__ 时页面不被二次替换", "__HELP__ 原样保留" in html and "帮助文案 __" not in html, "")
r = client.post("/admin", data={"csrf": csrf, "action": "update", "idx": "-1", "keywords": "x"})
check("负索引被拒绝", "规则不存在" in r.data.decode("utf-8", "ignore"), "")
r = client.post("/admin", data={"csrf": csrf, "action": "toggle", "idx": "999"})
check("越界索引被拒绝", "规则不存在" in r.data.decode("utf-8", "ignore"), "")
r = client.post("/admin", data={"csrf": csrf, "action": "import",
                                "import_json": json.dumps({"rules": [{"keywords": ["新"], "reply": "新回复"}]})})
check("导入成功并提示已备份", "已导入 1 条规则" in r.data.decode("utf-8", "ignore"), "")

print("9. 健康检查")
r = client.get("/health")
data = r.get_json() or {}
check("/health 返回 JSON 且含规则数", r.status_code == 200 and data.get("ok") is True and "rules" in data, data)

print()
print(f"通过 {passed} 项，失败 {failed} 项。临时目录：{TMP}")
sys.exit(1 if failed else 0)
