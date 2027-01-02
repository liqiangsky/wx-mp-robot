"""wx-mp-robot 冒烟测试。

用法：.venv\\Scripts\\python.exe smoke_test.py
全部落在临时数据目录，不碰真实的 rules.json / features.json / admin.json。
"""
import base64
import hashlib
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

APPID = "wx0000000000000000"
TOKEN = "testtoken"
AES_KEY = base64.b64encode(bytes(range(32))).decode().rstrip("=")

TMP = Path(tempfile.mkdtemp(prefix="wxrobot-"))
os.environ["WX_MP_APPID"] = APPID
os.environ["WX_MP_TOKEN"] = TOKEN
os.environ["WX_MP_AES_KEY"] = AES_KEY
os.environ["WXROBOT_DATA_DIR"] = str(TMP)
os.environ["ALLOW_PRIVATE_URLS"] = "1"
os.environ.pop("COOKIE_SECURE", None)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import main  # noqa: E402
from bot import config, session as sess, store as bot_store  # noqa: E402
from wx_crypt.WXBizMsgCrypt3 import Prpcrypt  # noqa: E402

RULES_FILE = TMP / "rules.json"
FEATURES_FILE = TMP / "features.json"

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


# ---------------------------------------------------------------- 假接口

class FakeApi(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parts.path)   # 变量里带中文文件名，要先解码
        qs = urllib.parse.parse_qs(parts.query, encoding="utf-8")
        body = None
        if path == "/books/cats.json":
            body = {"categories": [{"name": "小说"}, {"name": "科技"}, {"name": "历史"}]}
        elif path == "/books.json":
            cat = (qs.get("cat") or [""])[0]
            if cat == "小说":
                body = {"items": [{"title": f"书名{i}", "author": f"作者{i}"} for i in range(1, 26)]}
            elif cat == "科技":
                body = {"items": [{"title": f"科技书{i}", "author": f"专家{i}"} for i in range(1, 13)]}
        elif path == "/catalog/top.json":
            body = {"top": [{"name": "文学"}, {"name": "科技"}]}
        elif path == "/catalog/shelf.json":
            top = (qs.get("top") or [""])[0]
            shelves = [{"name": "小说"}, {"name": "散文"}] if top == "文学" else [{"name": "编程"}]
            body = {"shelves": shelves}
        elif path == "/catalog/detail.json":
            top = (qs.get("top") or [""])[0]
            shelf = (qs.get("shelf") or [""])[0]
            body = {"count": 12 if (top, shelf) == ("文学", "小说") else 34,
                    "location": "A 区 3 排"}
        elif path == "/slow.json":
            time.sleep(2.5)
            body = {"items": []}
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"


# ---------------------------------------------------------------- 造数据

def write_rules(rules, settings=None):
    payload = {"rules": rules, "settings": settings or {
        "help": "帮助文案", "welcome": "欢迎关注", "unknown": "没听懂",
        "stuck": "没听懂。回复「返回」上一层，回复「菜单」回主菜单。", "non_text": "silent"}}
    RULES_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    bot_store._last_good_rules = None


write_rules([
    {"keywords": ["教程"], "match": "exact", "reply": "教程在这里：https://example.com/a?b=1&c=2", "enabled": True},
    {"keywords": ["价格", "报价"], "match": "contains", "reply": "价格请看菜单", "enabled": True},
    {"keywords": ["停用的"], "match": "exact", "reply": "不该出现的回复", "enabled": False},
])

# ---------------------------------------------------------------- 请求工具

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


_seq = [0]


def send(text, user="openid_T1"):
    """模拟用户发一句话，返回 (回复文本, 会话栈路径)。"""
    _seq[0] += 1
    r = post_plain(text_msg(text, msg_id=f"9{_seq[0]:05d}", from_user=user))
    raw = r.data.decode("utf-8", "ignore")
    if raw == "success":
        return "（静默）", "（无会话）"
    node = ET.fromstring(raw)
    body = node.findtext("Content") or ""
    state = sess.get(user)
    path = " → ".join(f["node"] for f in state["stack"]) if state else "（无会话）"
    return body, path


# ================================================================ 1. URL 校验

print("1. URL 校验（明文/兼容/安全三种模式共用签名规则）")
r = client.get(f"/wx_mp_cb?signature={sig(TS, NONCE)}&timestamp={TS}&nonce={NONCE}&echostr=echo_ok")
check("正确签名回 echostr", r.status_code == 200 and r.data == b"echo_ok", (r.status_code, r.data))
r = client.get(f"/wx_mp_cb?signature=deadbeef&timestamp={TS}&nonce={NONCE}&echostr=echo_ok")
check("错误签名 403", r.status_code == 403, r.status_code)
r = client.get("/wx_mp_cb")
check("空参数 403", r.status_code == 403, r.status_code)

print("2. 明文模式消息")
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

s = main.load_store()
s["settings"]["non_text"] = "help"
main.save_store(s)
r = post_plain(image_msg(from_user="openid_K", msg_id="2003"))
check("切成 help 后图片回帮助文案", "帮助文案" in r.data.decode("utf-8", "ignore"), r.data[:120])
s["settings"]["non_text"] = "silent"
main.save_store(s)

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
RULES_FILE.write_text("{ this is not json", encoding="utf-8")
s = main.load_store()
check("坏文件时沿用上一份可用规则", len(s["rules"]) == len(before), (len(s["rules"]), len(before)))
check("坏文件已备份", len(list(TMP.glob("rules.corrupt.*.json"))) == 1, list(TMP.iterdir()))
r = post_plain(text_msg("教程", msg_id="6001", from_user="openid_N"))
check("坏文件期间机器人仍能正常回复", "教程在这里" in r.data.decode("utf-8", "ignore"), r.data[:120])
RULES_FILE.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")

print("7. 导入自动备份")
name = main.backup_rules("import")
check("备份文件生成", name is not None and (TMP / name).exists(), name)
for i in range(13):
    (TMP / f"rules.backup.import.2020010{i % 10}-00000{i % 10}.json").write_text("{}", encoding="utf-8")
main.backup_rules("import")
kept = sorted(p.name for p in TMP.glob("rules.backup.*.json"))
check(f"备份只保留 {main.BACKUP_KEEP} 份", len(kept) <= main.BACKUP_KEEP, kept)


# ================================================================ 8. 功能引擎

print("8. 功能引擎：主菜单、选项、分页、切源")

write_rules([
    {"keywords": ["教程"], "match": "exact", "reply": "教程在这里：https://example.com/a?b=1&c=2", "enabled": True},
    {"keywords": ["价格", "报价"], "match": "contains", "reply": "价格请看菜单", "enabled": True},
    # 关键词直达：正则捕获组喂给节点变量
    {"keywords": ["^(小说|科技)$"], "match": "regex", "action": "goto", "target": "books.result",
     "vars": {"cat": "{1}", "cat_label": "{1}"}, "enabled": True},
    # 命令词即使配了规则也不该被抢
    {"keywords": ["菜单"], "match": "exact", "reply": "不该被命中", "enabled": True},
])

FEATURES_FILE.write_text(json.dumps({
    "root": {"type": "menu", "title": "主菜单", "items": [
        {"key": "1", "label": "图书查询", "next": "books.cat"},
        {"key": "2", "label": "分类浏览", "next": "catalog.top"},
        {"key": "3", "label": "登记手机号", "next": "signin"},
        {"key": "8", "label": "慢接口示例", "next": "slow"},
        {"key": "9", "label": "关于本机器人", "next": "about"},
    ]},
    "nodes": {
        "books.cat": {
            "type": "options", "title": "选择图书分类",
            "url": BASE + "/books/cats.json", "list": "categories",
            "label": "{data.name}", "value": "{data.name}", "save_as": "cat",
            "next": "books.result", "size": 10,
        },
        "books.result": {
            "type": "query", "title": "图书列表",
            "url": BASE + "/books.json?cat={vars.cat}",
            "paging": {
                "list": "items", "size": 10,
                "item": "{index}. 《{data.title}》{data.author}",
                "header": "【{vars.cat_label}】共 {total} 本",
                "footer": "第 {page}/{pages} 页｜回复数字翻页，回复「返回」换分类",
            },
            "fallback": "图书数据暂时拉不到，请稍后再试",
        },
        "catalog.top": {
            "type": "options", "title": "选择大类", "url": BASE + "/catalog/top.json",
            "list": "top", "label": "{data.name}", "value": "{data.name}",
            "save_as": "top", "next": "catalog.shelf",
        },
        "catalog.shelf": {
            "type": "options", "title": "{vars.top}的分类",
            "url": BASE + "/catalog/shelf.json?top={vars.top}", "list": "shelves",
            "label": "{data.name}", "value": "{data.name}", "save_as": "shelf",
            "next": "catalog.detail",
        },
        "catalog.detail": {
            "type": "query",
            "url": BASE + "/catalog/detail.json?top={vars.top}&shelf={vars.shelf}",
            "template": "{vars.top} / {vars.shelf}：在架 {data.count} 本\n位置：{data.location}",
        },
        "signin": {
            "type": "collect", "prompt": "请输入你的手机号",
            "validators": {"regex": "^1\\d{10}$"},
            "error": "手机号格式不对，请重新输入",
            "save_as": "phone", "next": "signin.ok",
        },
        "signin.ok": {"type": "text", "content": "已记录 {vars.phone}"},
        "about": {"type": "text", "content": "这是一个演示机器人。"},
        "slow": {"type": "query", "url": BASE + "/slow.json", "timeout": 1,
                 "template": "不该成功", "fallback": "接口超时的兜底文案"},
    },
}, ensure_ascii=False), encoding="utf-8")

body, path = send("菜单", user="uA")
check("「菜单」出主菜单", "【主菜单】" in body and "1. 图书查询" in body, body[:120])
check("命令词不被关键词规则抢", "不该被命中" not in body, body[:80])

body, path = send("1", user="uA")
check("选 1 进入分类清单", "【选择图书分类】" in body and "1. 小说" in body, body[:160])
check("入栈：root → books.cat", path.endswith("root → books.cat"), path)

body, path = send("小说", user="uA")
check("选分类进入结果第 1 页", "【小说】共 25 本" in body, body[:120])
check("每页 10 条（第 10 条在，第 11 条不在）", "书名10" in body and "书名11" not in body, body[:400])
check("页脚有页码与提示", "第 1/3 页" in body and "回复「返回」换分类" in body, body[:400])

body, path = send("2", user="uA")
check("发 2 翻到第 2 页", "第 2/3 页" in body and "书名11" in body and "书名20" in body, body[:300])
check("翻页没改变栈深度", path.count("→") == 2, path)

body, path = send("3", user="uA")
check("发 3 翻到第 3 页（只剩 5 条）", "第 3/3 页" in body and "书名25" in body and "书名26" not in body, body[:300])

body, path = send("9", user="uA")
check("页码越界给出明确提示", "没有第 9 页，共 3 页" in body, body[:120])

body, path = send("科技", user="uA")
check("在结果页直接发「科技」能切换到新分类第 1 页",
      "【科技】共 12 本" in body and "第 1/2 页" in body and "科技书1" in body, body[:200])
check("换分类时留在原栈上，不把历史清掉",
      path == "root → books.cat → books.result", path)

body, path = send("返回", user="uA")
check("换分类后「返回」回到上一层分类列表", "选择图书分类" in body, body[:80])

print("9. 多级下钻与逐层返回")
body, path = send("菜单", user="uB")
body, path = send("2", user="uB")
check("进入大类清单", "【选择大类】" in body and "1. 文学" in body, body[:160])
body, path = send("文学", user="uB")
check("大类写进下一层标题（{vars.top}）", "【文学的分类】" in body and "1. 小说" in body, body[:160])
body, path = send("小说", user="uB")
check("明细里带上变量", "文学 / 小说：在架 12 本" in body and "A 区 3 排" in body, body[:160])
check("栈深 4：root → catalog.top → catalog.shelf → catalog.detail", path.count("→") == 3, path)

body, path = send("返回", user="uB")
check("返回上一层回到分类选择", "【文学的分类】" in body, body[:120])
body, path = send("返回", user="uB")
check("再返回到大类选择", "【选择大类】" in body, body[:120])
body, path = send("返回", user="uB")
check("返回到主菜单", "【主菜单】" in body, body[:120])
body, path = send("返回", user="uB")
check("主菜单再返回即退出", "已退出功能" in body and path == "（无会话）", (body[:80], path))

print("10. 收集输入与校验")
body, path = send("菜单", user="uC")
body, path = send("3", user="uC")
check("collect 出提示语", "请输入你的手机号" in body, body[:80])
body, path = send("123", user="uC")
check("校验不通过给错误提示且留在原地", "手机号格式不对" in body and path.endswith("signin"), (body[:80], path))
body, path = send("13800138000", user="uC")
check("校验通过后用变量回填模板", "已记录 13800138000" in body, body[:80])

print("11. 文本节点与粘性策略")
body, path = send("菜单", user="uD")
body, path = send("9", user="uD")
check("text 节点回固定文案", body == "这是一个演示机器人。", body[:80])
body, path = send("菜单", user="uD")
body, path = send("教程", user="uD")
check("主菜单是浮层：认不出的输入仍走关键词", "教程在这里" in body, body[:120])
body, path = send("菜单", user="uD")
body, path = send("1", user="uD")
body, path = send("教程", user="uD")
check("选项页是粘性的：发错给提示不误触发关键词", "没听懂" in body and "教程在这里" not in body, body[:120])

print("12. 配置校验与安全边界")
problems = main.admin.validate_features({"root": None, "nodes": {
    "a": {"type": "menu", "items": [{"key": "1", "label": "x", "next": "nope"}]},
    "b": {"type": "options"},
    "c": {"type": "bogus"},
}})
text = " | ".join(problems)
check("校验拦下指向不存在节点", "a 的菜单项 1 指向不存在的节点 nope" in text, text)
check("校验拦下 options 缺 next", "b 是 options 但没配 next" in text, text)
check("校验拦下未知节点类型", "c 的 type=bogus 不支持" in text, text)

config.ALLOW_PRIVATE_URLS = False
try:
    main.fetch.check_url("http://127.0.0.1/x")
    blocked = False
except Exception as e:
    blocked = "内网" in str(e)
check("SSRF 防护拦内网地址", blocked, "")
try:
    main.fetch.check_url("file:///etc/passwd")
    scheme_ok = False
except Exception:
    scheme_ok = True
check("只允许 http/https", scheme_ok, "")
config.ALLOW_PRIVATE_URLS = True

body, path = send("菜单", user="uE")
body, path = send("8", user="uE")
check("接口超时走兜底文案，不抛 500", body == "接口超时的兜底文案", body[:120])

sess.clear_all()
check("会话可整体清空", sess.count() == 0, sess.count())


# ================================================================ 13. 后台

print("13. 后台登录与占位符注入")
r = client.post("/admin", data={"password": "testpass123"}, follow_redirects=False)
check("首次设置密码后 302", r.status_code == 302, r.status_code)
r = client.get("/admin")
page = r.data.decode("utf-8", "ignore")
check("会话 Cookie 在 HTTP 下生效，后台可打开", r.status_code == 200 and "关键词规则" in page, r.status_code)
check("后台能看到功能节点树", "图书查询" in page and "books.result" in page, "")
check("后台提供可视化节点编辑器",
      "可视化配置" in page and "新增节点" in page and "nodeModal" in page and "featuresForm" in page, "")
check("编辑器已内嵌功能 JSON 数据", "FEATURES = " in page and "books.cat" in page, "")
check("后台能看到配置校验结果", "配置校验通过" in page or "不支持" in page, "")
leaked = sorted(set(re.findall(r"__[A-Z][A-Z0-9_]+__", page)))
check("后台模板占位符全部替换", not leaked, leaked)

r = client.post("/admin", data={"csrf": "x", "action": "add", "keywords": "注入测试",
                                "match": "exact", "reply": "__HELP__ __CSRF__ 原样保留"})
check("缺 csrf 被拒", r.status_code == 400, r.status_code)

with client.session_transaction() as st:
    csrf = st.get("csrf")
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

r = client.post("/admin", data={"csrf": csrf, "action": "features_save",
                                "features_json": json.dumps({"root": None, "nodes": {
                                    "x": {"type": "menu", "items": [{"key": "1", "label": "a", "next": "ghost"}]}}})})
check("后台保存坏节点被校验拦下", "不存在的节点 ghost" in r.data.decode("utf-8", "ignore"), "")

r = client.post("/admin", data={"csrf": csrf, "action": "features_save",
                                "features_json": json.dumps({"root": None, "nodes": {
                                    "ok": {"type": "text", "content": "hi"}}})})
check("后台保存合法节点成功", "已保存" in r.data.decode("utf-8", "ignore"), "")

r = client.post("/admin", data={"csrf": csrf, "action": "test", "test_in": "帮助"})
check("后台测试对话能跑通并显示会话栈", "会话栈" in r.data.decode("utf-8", "ignore"), "")

# 测试对话要保留会话：连着发「菜单」→「1」应进入子节点（而不是每次从干净状态开始）
client.post("/admin", data={"csrf": csrf, "action": "test_reset"})
client.post("/admin", data={"csrf": csrf, "action": "test", "test_in": "菜单"})
r = client.post("/admin", data={"csrf": csrf, "action": "test", "test_in": "1"})
_body = r.data.decode("utf-8", "ignore")
check("测试对话保留会话，可连续下钻",
      "会话栈：root → books.cat" in _body or "选择图书分类" in _body,
      _body[:200])
r = client.post("/admin", data={"csrf": csrf, "action": "test_reset"})
check("重置会话生效", "已重置测试会话" in r.data.decode("utf-8", "ignore"), "")

r = client.post("/admin", data={"csrf": csrf, "action": "features_fetch_sample",
                                "url": BASE + "/books/cats.json", "method": "GET"})
sj = r.get_json()
check("拉取示例：识别数组路径、条数与首行字段",
      r.status_code == 200 and sj and sj.get("ok") and
      any(p.get("path") == "categories" and p.get("count") == 3 and "name" in p.get("fields", [])
          for p in sj.get("paths", [])), str(sj)[:200])

r = client.post("/admin", data={"csrf": csrf, "action": "features_fetch_sample",
                                "url": BASE + "/books.json?cat={vars.cat}",
                                "sample_vars": json.dumps({"cat": "小说"})})
sj = r.get_json()
check("拉取示例：支持 {vars.x} 渲染并返回裁剪后的数据",
      sj and sj.get("ok") and sj["data"]["items"][0]["title"] == "书名1"
      and len(sj["data"]["items"]) == 3, str(sj)[:200])

r = client.post("/admin", data={"csrf": csrf, "action": "features_fetch_sample",
                                "url": "file:///etc/passwd"})
sj = r.get_json()
check("拉取示例：非 http(s) 地址被拦截",
      sj and sj.get("ok") is False and "http" in sj.get("error", ""), str(sj)[:200])

r = client.post("/admin", data={"csrf": "bad", "action": "features_fetch_sample",
                                "url": BASE + "/books.json"})
check("拉取示例：同样校验 CSRF", r.status_code == 400, r.status_code)

print("14. 健康检查")
r = client.get("/health")
data = r.get_json() or {}
check("/health 返回 JSON 且含规则数与节点数",
      r.status_code == 200 and data.get("ok") is True and "rules" in data and "features" in data, data)

print("15. 边界：没配功能、0 当关键词、超长截断、会话隔离")
FEATURES_FILE.write_text(json.dumps({"root": None, "nodes": {}}), encoding="utf-8")
body, path = send("菜单", user="uF")
check("没配主菜单时给明确提示", "还没配置主菜单" in body, body[:80])
body, path = send("新", user="uF")
check("没有功能流程时关键词照常回复", "新回复" in body, body[:120])

write_rules([{"keywords": ["0"], "match": "exact", "reply": "零号关键词", "enabled": True}])
body, path = send("0", user="uG")
check("无会话时「0」可以当普通关键词用", "零号关键词" in body, body[:80])

long_text = "长" * 3000
FEATURES_FILE.write_text(json.dumps({
    "root": {"type": "menu", "items": [{"key": "1", "label": "看长文", "next": "long"}]},
    "nodes": {"long": {"type": "text", "content": long_text}},
}, ensure_ascii=False), encoding="utf-8")
body, path = send("菜单", user="uH")
body, path = send("1", user="uH")
check("超长文案被截断到微信上限内", body.endswith("已截断）") and len(body.encode()) <= 1930,
      (len(body.encode()), body[-20:]))

FEATURES_FILE.write_text(json.dumps({
    "root": {"type": "menu", "items": [{"key": "1", "label": "A", "next": "a"},
                                       {"key": "2", "label": "B", "next": "b"}]},
    "nodes": {"a": {"type": "text", "content": "进了 A"},
              "b": {"type": "text", "content": "进了 B"}},
}, ensure_ascii=False), encoding="utf-8")
sess.clear_all()
body, _ = send("菜单", user="uI")
send("1", user="uI")
body_j, _ = send("菜单", user="uJ")
body_j, _ = send("2", user="uJ")
body_i, path_i = send("1", user="uI")
check("两个用户的会话互不干扰", body_i == "进了 A" and body_j == "进了 B", (body_i, body_j))

server.shutdown()
print()
print(f"通过 {passed} 项，失败 {failed} 项。临时目录：{TMP}")
sys.exit(1 if failed else 0)
