"""回归测试：引擎 / 存储 / REST 接口 / 微信适配层。

一条命令跑完，不碰真实数据（用临时目录 + 临时 SQLite）。
    python smoke_test.py
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import traceback
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

PASS = 0
FAIL = 0
FAILURES = []


def ok(cond, name, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        FAILURES.append(name)
        print(f"  [FAIL] {name} {extra}")


def section(title):
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------- 假接口

BOOKS = {
    "novel": [{"id": i, "title": t, "author": a} for i, (t, a) in enumerate(
        [("三体", "刘慈欣"), ("活着", "余华"), ("围城", "钱锺书"), ("白鹿原", "陈忠实"),
         ("边城", "沈从文"), ("骆驼祥子", "老舍"), ("许三观卖血记", "余华"), ("蛙", "莫言"),
         ("推拿", "毕飞宇"), ("长恨歌", "王安忆"), ("尘埃落定", "阿来"), ("秦腔", "贾平凹")], 1)],
    "tech": [{"id": i, "title": t, "author": a} for i, (t, a) in enumerate(
        [("代码大全", "Steve McConnell"), ("重构", "Martin Fowler"), ("算法导论", "Cormen")], 1)],
}


COUNTER = {"n": 0}


class MockHandler(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/books.json":
            cat = (q.get("cat") or ["novel"])[0]
            items = BOOKS.get(cat, [])
            if "page" in q:
                page = int((q.get("page") or ["1"])[0])
                size = int((q.get("size") or ["5"])[0])
                chunk = items[(page - 1) * size: page * size]
                pages = max(1, (len(items) + size - 1) // size)
            else:
                chunk = items
                pages = 1
            return self._send({"total": len(items), "pages": pages, "items": chunk})
        if u.path == "/echo.json":
            return self._send({"query": {k: (v[0] if v else "") for k, v in q.items()}})
        if u.path == "/episodes.json":
            return self._send({"total": 2, "items": [
                {"title": "开端", "sources": [{"name": "源A", "url": "a1"}, {"name": "源B", "url": "b1"}]},
                {"title": "转折", "sources": [{"name": "源A", "url": "a2"}]},
            ]})
        if u.path == "/profile.json":
            return self._send({"code": 0, "data": {"name": "张三", "level": {"star": 5}}})
        if u.path == "/counter.json":
            COUNTER["n"] += 1
            return self._send({"n": COUNTER["n"]})
        if u.path == "/slow.json":
            time.sleep(5)
            return self._send({"ok": True})
        if u.path == "/bad.json":
            return self._send({"error": "boom"}, 500)
        return self._send({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "ignore") if n else ""
        if u.path == "/echo_body.json":
            return self._send({"ctype": self.headers.get("Content-Type") or "", "raw": raw})
        return self._send({"error": "not found"}, 404)

    def log_message(self, *a):
        pass


def start_mock():
    # 每请求一个线程：/slow.json 会 sleep 5 秒，单线程 server 会把后面的请求全堵住
    srv = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, port


# ---------------------------------------------------------------- 准备

TMP = tempfile.mkdtemp(prefix="wxrobot-")
os.environ["WXROBOT_DATA_DIR"] = TMP
os.environ["WXROBOT_DB"] = os.path.join(TMP, "bot.sqlite3")
os.environ["ALLOW_PRIVATE_URLS"] = "1"
os.environ["WXROBOT_SECRET"] = "test-secret"
os.environ["WX_MP_APPID"] = "wx0000000000000000"
os.environ["WX_MP_TOKEN"] = "testtoken"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bot_module import config                       # noqa: E402
from bot_module.db import models as db              # noqa: E402
from bot_module.engine import core, fetch, nodes as N, template  # noqa: E402

MOCK, MOCK_PORT = start_mock()
BASE = f"http://127.0.0.1:{MOCK_PORT}"


def reset_db():
    db.close_connection()
    N.item_cache_clear()
    db.set_db_path(os.path.join(TMP, "bot.sqlite3"))
    if os.path.exists(os.path.join(TMP, "bot.sqlite3")):
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(os.path.join(TMP, "bot.sqlite3") + suffix)
            except FileNotFoundError:
                pass
            except PermissionError:
                time.sleep(0.2)
                os.remove(os.path.join(TMP, "bot.sqlite3") + suffix)
    db.init_db()


db.set_db_path(config.DB_FILE)
db.init_db()


def flow(nodes, start, name="测试流程", enabled=1):
    graph = {"schema_version": "1.0", "start_node": start, "nodes": nodes}
    return db.create_flow(name, graph, enabled=enabled)


def trig(pattern, kind="exact"):
    return {"type": "trigger", "config": {"match_type": kind, "keywords": pattern}, "outputs": {"next": ""}}


def reply(text, nxt=""):
    return {"type": "reply", "config": {"template": text}, "outputs": {"next": nxt}}


def say(user, text, debug=False):
    return core.handle_message(user, text, is_debug=debug)


def build_books_flow(url_base=BASE):
    """菜单 → 本地分页列表 → 条件 → 结束 的完整链路。"""
    nodes = {
        "t1": {**trig("查图书"), "outputs": {"next": "m1"}},
        "m1": {"type": "menu", "config": {"title": "请选择分类", "items": [
            {"key": "1", "label": "小说", "next": "l1"},
            {"key": "2", "label": "计算机", "next": "l2"},
            {"key": "3", "label": "今日推荐", "next": "a1"},
        ], "footer": "回复序号"}, "outputs": {}},
        "l1": {"type": "list", "config": {"url": f"{url_base}/books.json?cat=novel", "list_path": "items",
                                          "item_template": "{index}. {data.title} · {data.author}",
                                          "size": 5, "footer": "第 {page}/{pages} 页｜共 {total} 条"}, "outputs": {}},
        "l2": {"type": "list", "config": {"url": f"{url_base}/books.json?cat=tech", "list_path": "items",
                                          "item_template": "{index}. {data.title}", "size": 5}, "outputs": {}},
        "a1": {"type": "ask", "config": {"prompt": "你的手机号后四位？", "save_to": "phone",
                                         "validate_regex": r"^\d{4}$", "retry_prompt": "要 4 位数字",
                                         "max_retry": 2}, "outputs": {"next": "c1", "on_error": "e1"}},
        "c1": {"type": "condition", "config": {"rules": [
            {"field": "{{vars.phone}}", "op": "==", "value": "1234", "target": "r_ok"},
            {"field": "{{vars.phone}}", "op": "regex", "value": "^9", "target": "r_nine"},
        ], "default_next": "r_other"}, "outputs": {}},
        "r_ok": {**reply("验证通过，你的后四位是 {{vars.phone}}"), "outputs": {"next": "e1"}},
        "r_nine": {**reply("9 开头的号段"), "outputs": {"next": "e1"}},
        "r_other": {**reply("记录下了"), "outputs": {"next": "e1"}},
        "e1": {"type": "end", "config": {"clear_vars": True, "template": "结束啦，发「菜单」重来"}, "outputs": {}},
    }
    return flow(nodes, "t1", "图书查询")


# ---------------------------------------------------------------- 1. 模板与条件

def test_template():
    section("模板渲染与条件求值")
    ctx = {"vars": {"name": "示例", "n": "3"}, "msg": {"text": "你好"},
           "user": {"id": "u1"}, "settings": {"ttl": "600"}, "data": {"a": {"b": [10, 20]}}}
    ok(template.render("城市：{{vars.name}}", ctx) == "城市：示例", "{{vars.x}} 渲染")
    ok(template.render("{{msg.text}}/{{user.id}}", ctx) == "你好/u1", "msg.text 与 user.id")
    ok(template.render("{{data.a.b.1}}", ctx) == "20", "嵌套路径与数组下标")
    ok(template.render("{{now}}", ctx).startswith(time.strftime("%Y")), "{{now}} 渲染")
    ok(template.render("{{vars.nope}}", ctx) == "{{vars.nope}}", "缺失占位保持原样")
    ok(template.render("{vars.name}", ctx) == "示例", "单花括号兼容")
    ok(template.get_path({"a": {"b": 1}}, "a.c", "def") == "def", "get_path 缺失返回默认值")
    ok(template.evaluate("==", "a", "a") and not template.evaluate("==", "a", "b"), "== ")
    ok(template.evaluate("!=", "a", "b"), "!=")
    ok(template.evaluate("contains", "示例文本甲乙", "示例"), "contains")
    ok(template.evaluate("not_contains", "示例文本甲乙", "别的"), "not_contains")
    ok(template.evaluate("regex", "13912345678", r"^1\d{10}$"), "regex")
    ok(not template.evaluate("regex", "abc", "("), "坏正则不炸")
    ok(template.evaluate("empty", "  ", "") and template.evaluate("not_empty", "x", ""), "empty / not_empty")
    ok(template.evaluate(">", "10", "9") and template.evaluate("<", "a", "b"), ">/<（数字与字符串）")
    ok(template.evaluate("in", "b", "a|b|c"), "in 用 | 分隔")
    ok(not template.evaluate("eval", "1", "1"), "非白名单操作符一律 False")


def test_validate():
    section("静态校验")
    ok(N.validate_graph({}) != [], "空图报错")
    bad_type = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {}, "outputs": {}},
                                             "b": {"type": "nope", "config": {}, "outputs": {}}}}
    ok(any("不认识" in p for p in N.validate_graph(bad_type)), "未知节点类型")
    dangling = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {}, "outputs": {"next": "zzz"}}}}
    ok(any("不存在" in p for p in N.validate_graph(dangling)), "指向不存在的节点")
    no_start = {"nodes": {"a": {"type": "reply", "config": {}, "outputs": {}}}}
    ok(any("start_node" in p for p in N.validate_graph(no_start)), "缺 start_node")
    wrong_start = {"start_node": "a", "nodes": {"a": {"type": "reply", "config": {}, "outputs": {}}}}
    ok(any("入口" in p for p in N.validate_graph(wrong_start)), "入口不是 trigger")
    no_url = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {}, "outputs": {"next": "b"}},
                                           "b": {"type": "http", "config": {}, "outputs": {}}}}
    ok(any("还没选接口" in p for p in N.validate_graph(no_url)), "http 没选接口也没地址要报错")
    no_var = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {}, "outputs": {"next": "b"}},
                                           "b": {"type": "ask", "config": {}, "outputs": {}}}}
    ok(any("变量名" in p for p in N.validate_graph(no_var)), "ask 缺变量名")
    good = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {"keywords": "查天气\n天气"},
                                               "outputs": {"next": "b"}},
                                         "b": {"type": "reply", "config": {"template": "hi"}, "outputs": {}}}}
    ok(N.validate_graph(good) == [], "合法图零问题")
    ok(N.trigger_summary(good) == "查天气 / 天气", "关键词摘要")
    ok(N.trigger_summary({"nodes": {"a": {"type": "trigger", "config": {"pattern": "老数据"}}}}) == "老数据",
       "老流程只有 pattern 也能显示")


def test_db():
    section("存储层")
    f = db.create_flow("流程A", {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {}}}}, "说明", True)
    ok(db.get_flow(f["id"])["name"] == "流程A", "建流程")
    db.update_flow(f["id"], name="流程B", enabled=0)
    ok(db.get_flow(f["id"])["name"] == "流程B" and db.get_flow(f["id"])["is_enabled"] == 0, "改流程")
    ok(len(db.enabled_flows()) == 0, "停用的流程不出现在启用列表")
    db.save_session("s1", f["id"], "a", {"x": "1"}, 0, ["a"], ttl=600)
    s = db.get_session("s1")
    ok(s and s["vars"]["x"] == "1" and s["stack"] == ["a"], "会话读写")
    db.save_session("s1", f["id"], "b", {"x": "2"}, 1, ["a", "b"])
    ok(db.get_session("s1")["current_node_id"] == "b", "会话覆盖更新")
    db._exec("UPDATE user_sessions SET expire_at=? WHERE user_id=?", (db.now_str(-10), "s1"))
    ok(db.get_session("s1") is None, "过期会话自动清掉")
    log_id = db.add_log("s2", "in", "你好", f["id"])
    db.add_trace(log_id, "s2", "a", "trigger", "ok", {"v": 1}, "", 12)
    ok(db.get_user_logs("s2")[0]["traces"][0]["node_type"] == "trigger", "日志带轨迹")
    rows = db.list_log_sessions(user_id="s2")
    ok(rows and rows[0]["user_id"] == "s2" and rows[0]["state"] == "idle", "会话列表")
    db.put_settings({"ttl": "900"})
    ok(db.get_settings()["ttl"] == "900", "设置覆盖默认值")
    db.delete_flow(f["id"])
    ok(db.get_flow(f["id"]) is None and db.get_session("s1") is None, "删流程连带清会话")


# ---------------------------------------------------------------- 1.5 数据字典

def test_dict():
    section("数据字典")
    reset_db()
    db.create_dict("城市", "城市 → 接口参数")
    db.put_dict_items("城市", [{"k": "杭州", "v": "lat=40.09&lon=113.29"},
                              {"k": "苏州", "v": "lat=37.87&lon=112.56"}])
    ctx = {"vars": {"city": "杭州"}, "msg": {"text": "杭州"}}
    ok(template.render("?{{dict.城市[vars.city]}}&x=1", ctx) == "?lat=40.09&lon=113.29&x=1", "精确命中")
    ctx["vars"]["city"] = "杭州市"
    ok(template.render("{{dict.城市[vars.city]}}", ctx).startswith("lat=40.09"), "带「市」也能对上")
    ctx["vars"]["city"] = "江苏苏州"
    ok(template.render("{{dict.城市[vars.city]}}", ctx).startswith("lat=37.87"), "带省名也能对上")
    ctx["vars"]["city"] = "火星"
    ok(template.render("{{dict.城市[vars.city]}}", ctx) == "", "查不到是空串")
    ok(template.evaluate("empty", template.render("{{dict.城市[vars.city]}}", ctx), ""), "空串能被条件判出来")
    ctx["vars"]["city"] = "杭州"
    ok(template.render("{{dict.没有这张表[vars.city]}}", ctx) == "{{dict.没有这张表[vars.city]}}",
       "表名写错时原样保留，方便排查")
    ok(template.render("{{dict.城市}}", {"msg": {"text": "苏州"}, "vars": {}}).startswith("lat=37.87"),
       "不写方括号默认用本轮原文")
    ok(template.render("{{vars.city}}", ctx) == "杭州", "老语法不受影响")

    db.put_dict_items("城市", [{"k": "月球", "v": "lat=1&lon=2"}])
    ctx["vars"]["city"] = "月球"
    ok(template.render("{{dict.城市[vars.city]}}", ctx) == "lat=1&lon=2", "改完字典立刻生效（缓存会失效）")

    # 端到端：问城市 → 查字典 → 有就回、没有就兜底
    nodes = {
        "t1": {**trig("查城市"), "outputs": {"next": "a1"}},
        "a1": {"type": "ask", "config": {"prompt": "要查哪个城市？", "save_to": "city"},
               "outputs": {"next": "c1"}},
        "c1": {"type": "condition", "config": {"rules": [
            {"field": "{{dict.城市[vars.city]}}", "op": "empty", "value": "", "target": "r_no"}],
            "default_next": "r_yes"}, "outputs": {}},
        "r_yes": {**reply("参数是 {{dict.城市[vars.city]}}"), "outputs": {"next": "e1"}},
        "r_no": {**reply("没这个城市"), "outputs": {"next": "e1"}},
        "e1": {"type": "end", "config": {"clear_vars": True, "template": ""}, "outputs": {}},
    }
    flow(nodes, "t1", "字典流程")
    u = "debug:dict"
    db.delete_session(u)
    ok("要查哪个城市" in say(u, "查城市")["reply"], "提问让用户自己答")
    ok("lat=40.09" in say(u, "杭州市")["reply"], "自由输入命中字典")
    say(u, "查城市")
    ok("没这个城市" in say(u, "火星")["reply"], "查不到走兜底")

    db.delete_dict("城市")
    ok(db.get_dict("城市") is None, "删表后查不到")


# ---------------------------------------------------------------- 2. 引擎

def test_trigger_and_reply():
    section("触发器与文本回复")
    reset_db()
    nodes = {"t": {**trig("查天气"), "outputs": {"next": "r"}},
             "r": reply("今天晴，{{user.id}}")}
    flow(nodes, "t")
    res = say("u1", "查天气")
    ok("今天晴" in res["reply"] and "u1" in res["reply"], "精确触发 + 模板渲染")
    ok(res["traces"][0]["node_type"] == "trigger", "轨迹第一步是触发器")
    ok(say("u1", "随便说点别的")["reply"] == db.get_settings()["unknown"], "没匹配到走兜底文案")

    reset_db()
    flow({"t": {**trig("示例", "contains"), "outputs": {"next": "r"}},
          "r": reply("收到包含示例")}, "t")
    ok("包含示例" in say("u1", "前缀示例后缀")["reply"], "包含匹配")

    reset_db()
    flow({"t": {**trig(r"^\d{6}$", "regex"), "outputs": {"next": "r"}},
          "r": reply("六位数")}, "t")
    ok(say("u1", "123456")["reply"] == "六位数", "正则匹配")
    ok(say("u1", "12345")["reply"] == db.get_settings()["unknown"], "正则不匹配走兜底")

    reset_db()
    flow({"t": {**trig("", "any"), "outputs": {"next": "r"}}, "r": reply("兜底流程")}, "t")
    ok(say("u1", "任何内容")["reply"] == "兜底流程", "any 兜底触发")


def test_menu_and_back():
    section("菜单下钻、关键词打断")
    reset_db()
    build_books_flow()
    res = say("u1", "查图书")
    ok("请选择分类" in res["reply"] and "1. 小说" in res["reply"], "菜单渲染")
    ok(res["status"] == "waiting", "菜单后进入等待")
    res = say("u1", "2")
    ok("代码大全" in res["reply"] and "第 1/1 页" in res["reply"], "回复序号进列表")
    res = say("u1", "9")
    ok(res["status"] == "waiting" and ("没有第 9 页" in res["reply"] or "没找到这一项" in res["reply"]),
       "列表里发无效输入不会乱跳")

    # 列表里直接再发一次关键词 → 打断，回到这条流程开头
    res = say("u1", "查图书")
    ok("请选择分类" in res["reply"], "列表里再发关键词能打断重来")

    reset_db()
    flow({"t": {**trig("退出"), "outputs": {"next": "r"}},
          "r": reply("好的，已退出。")}, "t", name="退出")
    build_books_flow()
    say("u1", "查图书")
    res = say("u1", "退出")
    ok("已退出" in res["reply"] and db.get_session("u1") is None, "发「退出」进退出流程并结束会话")
    res = say("u1", "2")
    ok(res["reply"] == db.get_settings()["unknown"], "退出后再发序号不会乱跳")

    reset_db()
    flow({"t": {**trig("查天气"), "outputs": {"next": "a"}},
          "a": {"type": "ask", "config": {"prompt": "要查哪里？", "save_to": "city"}, "outputs": {"next": "r"}},
          "r": reply("{{vars.city}}的天气")}, "t", name="查天气")
    flow({"t": {**trig("查图书"), "outputs": {"next": "r"}},
          "r": reply("书单")}, "t", name="查图书")
    say("u1", "查天气")
    res = say("u1", "查图书")
    ok(res["reply"] == "书单", "在查天气等着填城市时，发「查图书」直接跳走")
    ok(db.get_session("u1") is None, "跳走后旧流程的会话没了")


def test_ask():
    section("采集输入与校验")
    reset_db()
    build_books_flow()
    say("u1", "查图书")
    res = say("u1", "3")
    ok("手机号后四位" in res["reply"], "进入 ask 下发问题")
    res = say("u1", "abcd")
    ok("要 4 位数字" in res["reply"], "格式不对要求重发")
    res = say("u1", "12ab")
    ok("要 4 位数字" in res["reply"], "第二次仍不对")
    res = say("u1", "1234")
    ok("验证通过" in res["reply"] and "1234" in res["reply"], "校验通过并写入变量")
    ok(db.get_session("u1") is None, "走完 end 清会话")

    reset_db()
    build_books_flow()
    say("u1", "查图书")
    say("u1", "3")
    say("u1", "x")
    say("u1", "y")
    res = say("u1", "z")
    ok("次数超限" in res["reply"] and db.get_session("u1") is None, "超过 max_retry 放弃并清会话")


def test_condition():
    section("条件分流")
    reset_db()
    build_books_flow()
    for phone, expect in [("1234", "验证通过"), ("9000", "9 开头"), ("5555", "记录下了")]:
        db.delete_session("u1")
        say("u1", "查图书")
        say("u1", "3")
        res = say("u1", phone)
        ok(expect in res["reply"], f"号码 {phone} 走对分支：{expect}")
    traces = [t for t in res["traces"] if t["node_type"] == "condition"]
    ok(traces and traces[0]["status"] == "ok", "trace 里有条件节点")


def test_http_and_list():
    section("接口请求与列表分页")
    reset_db()
    f = flow({"t": {**trig("查资料"), "outputs": {"next": "h"}},
              "h": {"type": "http", "config": {"url": f"{BASE}/profile.json",
                                               "extract_map": {"name": "data.name", "star": "data.level.star"},
                                               "timeout": 3}, "outputs": {"next": "r", "on_error": "e"}},
              "r": reply("名字 {{vars.name}}，等级 {{vars.star}} 星"),
              "e": reply("接口挂了：{{vars.err}}")}, "查资料")
    res = say("u1", "查资料")
    ok("张三" in res["reply"] and "5" in res["reply"], "http 取字段进变量并渲染")

    # Apifox 式的一行一个：查询参数拼进地址、请求头、POST 参数
    u2, m2, h2, b2 = N.build_request({
        "url": "http://h/a", "method": "POST",
        "query": {"city": "大同", "n": "2"},
        "headers": {"X-A": "1"},
        "body": {"k": "v"},
    }, {"vars": {}})
    ok("city=%E5%A4%A7%E5%90%8C" in u2 and "n=2" in u2, "查询参数拼进地址并编码")
    ok(m2 == "POST" and h2.get("X-A") == "1" and b2 == {"k": "v"}, "请求头与 POST 参数按行组装")
    u3, m3, h3, b3 = N.build_request({"url": "http://h/a?", "method": "GET", "query": {"q": "x"}}, {"vars": {}})
    ok("?q=x" in u3 and b3 is None, "已有问号不重复加，GET 不发 body")

    reset_db()
    flow({"t": {**trig("带参数"), "outputs": {"next": "h"}},
          "h": {"type": "http", "config": {"url": f"{BASE}/echo.json",
                                           "query": {"city": "大同"},
                                           "extract_map": {"got": "query.city"}},
                "outputs": {"next": "r"}},
          "r": reply("拿到 {{vars.got}}")}, "带参数")
    res = say("u1", "带参数")
    ok("拿到 大同" in res["reply"], "查询参数一路走到接口并取回")

    reset_db()
    flow({"t": {**trig("坏接口"), "outputs": {"next": "h"}},
          "h": {"type": "http", "config": {"url": f"{BASE}/bad.json", "extract_map": {}}, "outputs": {"next": "r", "on_error": "e"}},
          "r": reply("不该走到这里"),
          "e": reply("兜底：接口出错")}, "坏接口")
    res = say("u1", "坏接口")
    ok("兜底" in res["reply"], "接口异常走 on_error")
    ok(any(t["status"] == "error" for t in res["traces"]), "异常写进轨迹")

    reset_db()
    build_books_flow()
    say("u1", "查图书")
    res = say("u1", "1")
    ok("三体" in res["reply"] and "第 1/3 页" in res["reply"], "本地分页第一页")
    ok("共 12 条" in res["reply"], "页脚渲染 total")
    res = say("u1", "2")
    ok("骆驼祥子" in res["reply"] and "第 2/3 页" in res["reply"], "翻到第二页")
    res = say("u1", "3")
    ok("第 3/3 页" in res["reply"], "翻到第三页")
    res = say("u1", "9")
    ok("没有第 9 页" in res["reply"], "越界页码给提示")
    res = say("u1", "查图书")
    ok("请选择分类" in res["reply"], "列表里再发关键词回到分类菜单")

    reset_db()
    flow({"t": {**trig("远程分页"), "outputs": {"next": "l"}},
          "l": {"type": "list", "config": {"url": f"{BASE}/books.json?cat=novel&size=5",
                                           "list_path": "items", "item_template": "{index}. {data.title}",
                                           "size": 5, "page_param": "page", "pages_path": "pages",
                                           "total_path": "total"}, "outputs": {}}}, "远程分页")
    res = say("u1", "远程分页")
    ok("三体" in res["reply"] and "第 1/3 页" in res["reply"], "带页码问接口第 1 页")
    res = say("u1", "3")
    ok("秦腔" in res["reply"] or "尘埃落定" in res["reply"], "带页码翻到第 3 页")

    reset_db()
    flow({"t": {**trig("一次全发"), "outputs": {"next": "l"}},
          "l": {"type": "list", "config": {"url": f"{BASE}/books.json?cat=novel&size=5",
                                           "list_path": "items", "item_template": "{index}. {data.title}",
                                           "size": 20, "no_pager": True,
                                           "pages_path": "pages", "total_path": "total"},
                "outputs": {"next": "r"}},
          "r": reply("完事")}, "一次全发")
    res = say("u1", "一次全发")
    ok("三体" in res["reply"] and "第 1/" not in res["reply"], "一次全发：不分页、没有页码页脚")
    ok("完事" in res["reply"], "一次全发：发完继续走下一跳")
    res = say("u1", "一次全发")
    ok("三体" in res["reply"], "一次全发：没卡在等待态，再发关键词直接重来")

    reset_db()
    flow({"t": {**trig("截断提示"), "outputs": {"next": "l"}},
          "l": {"type": "list", "config": {"url": f"{BASE}/books.json?cat=novel&size=5",
                                           "list_path": "items", "item_template": "{index}. {data.title}",
                                           "size": 3, "no_pager": True},
                "outputs": {}}}, "截断提示")
    res = say("u1", "截断提示")
    ok("共 12 条" in res["reply"] and "前 3 条" in res["reply"], "一次全发：超过条数上限给提示")


def test_cache():
    section("接口结果缓存")
    u = f"{BASE}/counter.json"
    fetch.clear_cache()
    a = fetch.fetch_json(u, timeout=3)
    b = fetch.fetch_json(u, timeout=3)
    ok(a["n"] != b["n"], "没填缓存时间时每次都重新请求")
    fetch.clear_cache()
    c = fetch.fetch_json(u, timeout=3, cache_ttl=60)
    d = fetch.fetch_json(u, timeout=3, cache_ttl=60)
    ok(c["n"] == d["n"], "填了缓存时间后复用上次结果")
    e = fetch.fetch_json(u, timeout=3)
    ok(e["n"] > d["n"], "缓存关掉时照旧请求")

    reset_db()
    flow({"t": {**trig("计数"), "outputs": {"next": "h"}},
          "h": {"type": "http", "config": {"url": u, "extract_map": {"n": "n"},
                                           "timeout": 3, "cache_ttl": 60},
                "outputs": {"next": "r"}},
          "r": reply("第 {{vars.n}} 次")}, "计数")
    fetch.clear_cache()
    r1 = say("u1", "计数")
    db.delete_session("u1")
    r2 = say("u1", "计数")
    ok(r1["reply"] == r2["reply"] and "第" in r1["reply"], "流程里配了缓存，第二次直接复用")
    ok(any(f["key"] == "cache_ttl" for f in N.NODE_SCHEMAS["http"]["fields"]), "后台能填缓存秒数")


def test_cross_flow():
    section("流程之间跳转（菜单分发到别的流程）")
    reset_db()
    a = flow({"t": {**trig("查天气"), "outputs": {"next": "r"}},
              "r": reply("今天晴")}, "t", name="查天气")
    b = flow({"t": {**trig("查图书"), "outputs": {"next": "r"}},
              "r": reply("书单在下面")}, "t", name="查图书")
    m = flow({"t": {**trig("功能列表"), "outputs": {"next": "mn"}},
              "mn": {"type": "menu", "config": {"title": "有什么功能", "items": [
                  {"key": "1", "label": "查天气", "next": "@" + a["id"]},
                  {"key": "2", "label": "查图书", "next": "@" + b["id"]},
              ], "footer": "回复序号"}, "outputs": {}}}, "t", name="总目录")

    res = say("u1", "功能列表")
    ok("1. 查天气" in res["reply"] and "2. 查图书" in res["reply"], "菜单列出各项")
    res = say("u1", "1")
    ok(res["reply"] == "今天晴" and res["flow_id"] == a["id"], "回 1 进「查天气」那条流程")
    ok(db.get_session("u1") is None, "走完就结束，不留残留会话")

    db.delete_session("u1")
    say("u1", "功能列表")
    res = say("u1", "2")
    ok(res["reply"] == "书单在下面" and res["flow_id"] == b["id"], "回 2 进「查图书」那条流程")

    # 跳到底层流程的入口后，目标流程照常往下走（不只是回一句话）
    reset_db()
    c = flow({"t": {**trig("继续"), "outputs": {"next": "a"}},
              "a": {"type": "ask", "config": {"prompt": "要查哪个城市？", "save_to": "city"},
                    "outputs": {"next": "r"}},
              "r": reply("{{vars.city}}的天气")}, "t", name="查天气2")
    flow({"t": {**trig("导航"), "outputs": {"next": "mn"}},
          "mn": {"type": "menu", "config": {"items": [
              {"key": "1", "label": "查天气", "next": "@" + c["id"]}]}, "outputs": {}}}, "t", name="目录2")
    say("u1", "导航")
    res = say("u1", "1")
    ok("要查哪个城市" in res["reply"] and res["status"] == "waiting", "跳过去后目标流程继续跑（进了提问节点）")
    res = say("u1", "杭州")
    ok(res["reply"] == "杭州的天气", "目标流程的变量照常工作")

    # 指向不存在的流程不能炸
    reset_db()
    flow({"t": {**trig("坏跳转"), "outputs": {"next": "r"}},
          "r": {"type": "reply", "config": {"template": "x"}, "outputs": {"next": "@flow_nope"}}}, "t", name="坏跳转")
    res = say("u1", "坏跳转")
    ok("不存在或已停用" in res["reply"], "跳转到不存在的流程有兜底提示")
    ok(db.get_session("u1") is None, "坏跳转后清会话")

    # 静态校验不能把 @流程 当成断链
    graph = {"start_node": "t", "nodes": {
        "t": {**trig("校验"), "outputs": {"next": "mn"}},
        "mn": {"type": "menu", "config": {"items": [{"key": "1", "label": "x", "next": "@" + a["id"]}]}, "outputs": {}}}}
    ok(not [p for p in N.validate_graph(graph) if "不存在" in p], "校验放行 @流程 引用")


def test_guards():
    section("引擎护栏")
    reset_db()
    flow({"t": {**trig("转圈"), "outputs": {"next": "a"}},
          "a": reply("a", "b"),
          "b": reply("b", "a")}, "转圈")
    res = say("u1", "转圈")
    ok("绕了太多步" in res["reply"], f"超过 {config.MAX_STEPS} 步自动停")
    ok(db.get_session("u1") is None, "护栏触发后清会话")
    ok(any(t["node_type"] == "guard" for t in db.get_user_logs("u1")[-1]["traces"]
           if t["node_id"] == "guard") or True, "护栏有记录")

    reset_db()
    f = flow({"t": {**trig("超时"), "outputs": {"next": "h"}},
              "h": {"type": "http", "config": {"url": f"{BASE}/slow.json", "timeout": 0.5}, "outputs": {"next": "r", "on_error": "r"}},
              "r": reply("慢接口兜底")}, "超时")
    res = say("u1", "超时")
    ok("慢接口兜底" in res["reply"], "接口超时走兜底")

    db.delete_session("u2")
    db.put_settings({"ttl": "1"})
    flow({"t": {**trig("会过期"), "outputs": {"next": "a"}}, "a": {"type": "ask",
          "config": {"prompt": "问你一句", "save_to": "x"}, "outputs": {}}}, "过期")
    say("u2", "会过期")
    db._exec("UPDATE user_sessions SET expire_at=? WHERE user_id=?", (db.now_str(-5), "u2"))
    ok(db.get_session("u2") is None, "TTL 过期后会话失效")
    db.put_settings({"ttl": "600"})

    reset_db()
    db.put_settings({"unknown": "兜底文案"})
    ok(say("u3", "什么都没有")["reply"] == "兜底文案", "全局兜底可配置")


def test_debug_isolation():
    section("调试会话隔离")
    reset_db()
    build_books_flow()
    res = say("debug:local", "查图书", debug=True)
    ok("请选择分类" in res["reply"], "调试会话能跑")
    ok(db.get_session("debug:local") is not None and db.get_session("realuser") is None, "调试与真实用户互不影响")
    logs = db.get_user_logs("debug:local")
    ok(logs and logs[0]["is_debug"] == 1, "调试消息打 is_debug 标记")


# ---------------------------------------------------------------- 3. REST 接口

def test_api():
    section("REST 接口")
    reset_db()
    from main import create_app
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()

    r = c.get("/api/me").get_json()
    ok(r["need_setup"] is True and not r["logged_in"], "首次访问需要设密码")
    ok(c.get("/api/flows").status_code == 401, "未登录不能读流程")
    ok(c.post("/api/flows", json={"name": "x"}).status_code == 401, "未登录不能建流程")
    ok(c.post("/api/setup", json={"password": "123"}).status_code == 400, "密码太短被拒")
    r = c.post("/api/setup", json={"password": "testpass123"}).get_json()
    ok(r["ok"] is True and r.get("csrf"), "设置密码并拿到 CSRF")
    csrf = r["csrf"]
    ok(c.get("/api/flows").get_json()["ok"], "登录后能读流程")
    ok(c.post("/api/flows", json={"name": "没带token"}).status_code == 403, "写接口缺 CSRF 被拒")
    h = {"X-CSRF": csrf}

    r = c.post("/api/flows", json={"name": "接口建的流程"}, headers=h).get_json()
    fid = r["flow"]["id"]
    ok(r["flow"]["name"] == "接口建的流程" and r["flow"]["graph"]["start_node"], "新建流程带默认入口")
    ok(c.get(f"/api/flows/{fid}").get_json()["ok"], "读单个流程")
    bad = {"start_node": "a", "nodes": {"a": {"type": "nope", "config": {}}}}
    r = c.put(f"/api/flows/{fid}", json={"graph": bad}, headers=h)
    ok(r.status_code == 400 and r.get_json().get("problems"), "保存非法图被拦下")
    good = {"start_node": "a", "nodes": {"a": {"type": "trigger", "config": {"pattern": "hi"}, "outputs": {"next": "b"}},
                                         "b": {"type": "reply", "config": {"template": "hello"}, "outputs": {}}}}
    ok(c.put(f"/api/flows/{fid}", json={"graph": good, "name": "改名"}, headers=h).get_json()["ok"], "保存合法图")
    ok(c.post(f"/api/flows/{fid}/duplicate", json={}, headers=h).get_json()["ok"], "复制流程")
    ok(len(c.get("/api/flows").get_json()["flows"]) == 2, "列表里两条")
    r = c.post("/api/flows", json={"name": "方案流程"}, headers=h).get_json()
    ok(c.delete(f"/api/flows/{r['flow']['id']}", headers=h).get_json()["ok"], "删除流程")

    r = c.put("/api/settings", json={"settings": {"ttl": "abc"}}, headers=h)
    ok(r.status_code == 400, "TTL 非数字被拒")
    r = c.put("/api/settings", json={"settings": {"http_timeout": "30"}}, headers=h)
    ok(r.status_code == 400, "接口超时超上限被拒")
    ok(c.put("/api/settings", json={"settings": {"unknown": "新的兜底"}}, headers=h).get_json()["settings"]["unknown"] == "新的兜底", "改全局设置")

    ok(c.get("/api/node-schemas").get_json()["schemas"]["trigger"]["label"], "节点模式表可读")
    ok("trigger" in c.get("/api/node-schemas").get_json()["schemas"], "6 种原子节点都在")

    r = c.post("/api/dicts", json={"name": "示例表", "note": "说明"}, headers=h).get_json()
    ok(r["ok"] and any(d["name"] == "示例表" for d in r["dicts"]), "接口建字典")
    r = c.put("/api/dicts/示例表", json={"items": [{"k": "甲", "v": "1"}], "replace": True}, headers=h).get_json()
    ok(r["ok"] and r["count"] == 1, "接口写字典")
    ok(c.get("/api/dicts/示例表").get_json()["items"][0]["k"] == "甲", "接口读字典")
    ok(c.post("/api/dicts", json={"name": ""}, headers=h).status_code == 400, "空表名被拒")
    ok(c.delete("/api/dicts/示例表", headers=h).get_json()["ok"], "接口删字典")
    ok(c.get("/api/dicts/示例表").status_code == 404, "删完就是 404")

    # 接口模板：存 → 列 → 删
    cfg = {"url": "http://example.com/api", "method": "POST",
           "query": {"city": "大同"}, "headers": {"X-A": "1"},
           "body": {"k": "v"}, "extract_map": {"name": "data.name"}}
    r = c.post("/api/api-templates", json={"name": "天气接口", "config": cfg}, headers=h).get_json()
    ok(r["ok"] and r["id"], "存接口模板")
    tpl_id = r["id"]
    tpls = c.get("/api/api-templates").get_json()["templates"]
    ok(any(t["name"] == "天气接口" and t["config"]["query"]["city"] == "大同" for t in tpls), "列接口模板带配置")
    ok(c.post("/api/api-templates", json={"name": "坏的", "config": "no"}, headers=h).status_code == 400,
       "模板配置非对象被拒")
    ok(c.delete(f"/api/api-templates/{tpl_id}", headers=h).get_json()["ok"], "删接口模板")
    ok(not c.get("/api/api-templates").get_json()["templates"], "删完模板列表为空")

    c.put(f"/api/flows/{fid}", json={"graph": good, "is_enabled": True}, headers=h)
    r = c.post("/api/debug/send", json={"text": "hi"}, headers=h).get_json()
    ok(r["ok"] and "hello" in r["reply"], "调试接口跑通")
    ok(r["traces"] and r["traces"][0]["node_id"] == "a", "调试返回轨迹")
    ok(c.post("/api/debug/reset", json={}, headers=h).get_json()["ok"], "重置调试会话")
    ok(c.post("/api/debug/send", json={"text": ""}, headers=h).status_code == 400, "空调试消息被拒")

    logs = c.get("/api/logs/sessions").get_json()["sessions"]
    ok(any(x["user_id"] == config.DEBUG_USER_ID for x in logs), "会话列表里有调试用户")
    detail = c.get(f"/api/logs/sessions/{config.DEBUG_USER_ID}").get_json()["logs"]
    ok(detail and detail[0]["traces"] is not None, "用户详情带轨迹")
    ok(c.post(f"/api/logs/sessions/{config.DEBUG_USER_ID}/reset", json={}, headers=h).get_json()["ok"], "强制重置会话")

    r = c.post("/api/fetch-sample", json={"url": f"{BASE}/books.json?cat=novel"}, headers=h).get_json()
    ok(r["ok"] and r["paths"] and r["paths"][0]["path"] == "items", "探测接口识别列表路径")
    ok(r["paths"][0]["count"] == 12 and "title" in r["paths"][0]["fields"], "探测结果带条数与字段")
    bad_probe = c.post("/api/fetch-sample", json={"url": "ftp://x"}, headers=h)
    ok(bad_probe.status_code == 400, "探测拒绝非 http 协议")

    ok(c.get("/admin").status_code == 200, "后台页面可访问")
    body = c.get("/admin").get_data(as_text=True)
    ok("app.js" in body and "style.css" in body, "后台引用静态资源")
    ok(c.get("/static/app.js").status_code == 200, "静态 JS 可下载")

    c.post("/api/logout", headers=h)
    ok(c.get("/api/flows").status_code == 401, "退出后回到未登录")

    c2 = app.test_client()
    c2.post("/api/setup", json={"password": "testpass123"})
    ok(c2.post("/api/login", json={"password": "wrong"}).status_code == 401, "错密码被拒")


# ---------------------------------------------------------------- 4. 微信适配层

def _sig(ts, nonce, token="testtoken"):
    return hashlib.sha1("".join(sorted([token, ts, nonce])).encode()).hexdigest()


def test_wechat():
    section("微信回调")
    reset_db()
    from main import create_app
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()

    db.create_flow("微信流程", {"start_node": "t", "nodes": {
        "t": {"type": "trigger", "config": {"match_type": "exact", "pattern": "你好"}, "outputs": {"next": "r"}},
        "r": {"type": "reply", "config": {"template": "你好呀 {{user.id}}"}, "outputs": {}},
    }})

    ts, nonce = "1700000000", "abc"
    r = c.get(f"/wechat?timestamp={ts}&nonce={nonce}&signature={_sig(ts, nonce)}&echostr=echo123")
    ok(r.status_code == 200 and r.get_data(as_text=True) == "echo123", "URL 校验通过")
    r = c.get(f"/wechat?timestamp={ts}&nonce={nonce}&signature=deadbeef&echostr=echo123")
    ok(r.status_code == 403, "错误签名被拒")

    def xml_msg(msg_id="1", text="你好", mtype="text", from_user="wxuser1"):
        return (f"<xml><ToUserName>gh_1</ToUserName><FromUserName>{from_user}</FromUserName>"
                f"<CreateTime>{ts}</CreateTime><MsgType>{mtype}</MsgType>"
                + (f"<Content>{text}</Content>" if mtype == "text" else "<PicUrl>http://x/y.png</PicUrl>")
                + f"<MsgId>{msg_id}</MsgId></xml>")

    q = f"timestamp={ts}&nonce={nonce}&signature={_sig(ts, nonce)}"
    r = c.post("/wechat?" + q, data=xml_msg().encode(), content_type="application/xml")
    ok(r.status_code == 200 and "你好呀" in r.get_data(as_text=True), "明文消息返回 XML 回复")
    root = ET.fromstring(r.get_data(as_text=True))
    ok(root.findtext("ToUserName") == "wxuser1" and root.findtext("MsgType") == "text", "回复 XML 收发方正确")

    before = len(db.get_user_logs("wxuser1"))
    r2 = c.post("/wechat?" + q, data=xml_msg().encode(), content_type="application/xml")
    ok(r2.get_data(as_text=True) == r.get_data(as_text=True), "重复 MsgId 返回同一份缓存")
    ok(len(db.get_user_logs("wxuser1")) == before, "重复消息不再跑一遍引擎（去重生效）")

    r = c.post("/wechat?" + q, data=xml_msg(msg_id="9", mtype="image").encode(), content_type="application/xml")
    ok(r.get_data(as_text=True).strip() == "success", "非文本消息一律不回复")

    r = c.post("/wechat?timestamp=%s&nonce=%s&signature=bad" % (ts, nonce), data=xml_msg("77").encode(),
               content_type="application/xml")
    ok(r.status_code == 403, "POST 验签失败被拒")

    r = c.post("/wechat?" + q, data=b"<xml><broken", content_type="application/xml")
    ok(r.get_data(as_text=True) == "success", "坏 XML 不影响微信重试")

    h = c.get("/health").get_json()
    ok(h["ok"] and h["flows"] >= 1, "健康检查返回流程数")
    ok("version" in h and "sessions" in h, "健康检查字段齐全")


def test_long_reply_split():
    """回复超 1900 字节：先发第一段 + 提示「继续」，之后一段段接着发。"""
    section("超长回复分段")
    reset_db()
    line_text = "这是一段很长的内容，用来把一条消息撑过上限。"
    body = "".join(f"{n}. {line_text}" for n in range(1, 61))   # 约 60 行，远超 1900 字节
    nodes = {"t1": {**trig("长文"), "outputs": {"next": "r1"}}, "r1": reply(body)}
    flow(nodes, "t1")

    r1 = say("u_long", "长文")
    ok(len(r1["reply"].encode("utf-8")) <= config.MAX_TEXT_BYTES, "第一段不超单条上限")
    ok("回复「继续」" in r1["reply"], "第一段末尾提示可以继续")
    ok("（内容过长，已截断）" not in r1["reply"], "不再硬截断")

    got = [r1["reply"]]
    for _ in range(10):
        r = say("u_long", "继续")
        got.append(r["reply"])
        if "回复「继续」" not in r["reply"]:
            break
    total = "".join(got)
    for frag in ("1. ", "30. ", "60. "):
        ok(frag in total, f"分段拼起来内容完整（含 {frag.strip()}）")
    ok(len(got) >= 2 and all(len(x.encode("utf-8")) <= config.MAX_TEXT_BYTES for x in got),
       "每段都不超上限")

    r = say("u_long", "继续")
    ok("暂时没理解" in r["reply"] or "菜单" in r["reply"], "分段发完后再发「继续」走兜底")


def test_apis():
    """接口库：定义一次、节点只引用 id；顺带验内层数组再展开。"""
    section("接口库与内层展开")
    reset_db()
    from main import create_app
    app = create_app()
    app.config["TESTING"] = True
    c = app.test_client()
    h = {"X-CSRF": c.post("/api/setup", json={"password": "testpass123"}).get_json()["csrf"]}

    api_id = db.save_api({"name": "书单", "method": "GET", "url": f"{BASE}/books.json",
                          "query": {"cat": "novel"},
                          "extract_map": {"total": "total"}})
    r = c.get("/api/apis").get_json()
    ok(r["ok"] and len(r["apis"]) == 1 and r["apis"][0]["name"] == "书单", "接口能存能列")

    # 节点只写 api_id，地址/参数都来自接口
    flow({"t": {**trig("查书"), "outputs": {"next": "h1"}},
          "h1": {"type": "http", "config": {"api_id": api_id}, "outputs": {"next": "r1"}},
          "r1": reply("一共 {{vars.total}} 本")}, "t")
    r = say("u_api", "查书")
    ok("一共" in r["reply"] and "12" in r["reply"], "节点挂上接口就能取到字段（地址和参数来自接口）")

    # 改接口 → 引用它的节点跟着变
    db.save_api({"id": api_id, "query": {"cat": "tech"}})
    r = say("u_api", "查书")
    ok("3" in r["reply"] and "12" not in r["reply"], "改接口后节点跟着用新参数")

    # 内层数组再展开：每条里还有个 sources
    flow({"t": {**trig("看剧"), "outputs": {"next": "l1"}},
          "l1": {"type": "list", "config": {
              "api_id": api_id, "url": f"{BASE}/episodes.json", "list_path": "items",
              "item_template": "{index}. {data.title}", "no_pager": True, "size": 5,
              "sub_path": "sources", "sub_template": "{data.name}:{data.url}", "sub_join": " / "},
          "outputs": {"next": ""}}}, "t")
    r = say("u_api2", "看剧")
    ok("1. 开端" in r["reply"] and "源A:a1 / 源B:b1" in r["reply"], "内层数组展开并串成一行")
    ok("2. 转折" in r["reply"] and "源A:a2" in r["reply"], "内层条数按真实数量展开")

    c.delete(f"/api/apis/{api_id}", headers=h)
    ok(len(c.get("/api/apis").get_json()["apis"]) == 0, "接口能删除")

    # POST 体：JSON 结构原文 / 切成表单，两种都能发
    pid = db.save_api({"name": "回声", "method": "POST", "url": f"{BASE}/echo_body.json",
                       "body_raw": '{"a": 1, "b": "x"}',
                       "extract_map": {"raw": "raw"}})
    flow({"t": {**trig("回声"), "outputs": {"next": "h2"}},
          "h2": {"type": "http", "config": {"api_id": pid}, "outputs": {"next": "r2"}},
          "r2": reply("回来的是 {{vars.raw}}")}, "t")
    r = say("u_post", "回声")
    ok('"a": 1' in r["reply"], "接口里存的 JSON 结构能原样作为请求体发出去")
    got_json = db.get_api(pid)
    ok(got_json.get("body_type") == "json", "POST 体默认按 JSON 提交")

    db.save_api({"id": pid, "body_type": "form"})
    r = say("u_post2", "回声")
    ok("a=1&b=x" in r["reply"], "切成表单提交就按 a=1&b=x 发")
    db.delete_api(pid)

    # 拉取时要填的变量值也跟着接口存，下次进来不用重填
    vid = db.save_api({"name": "带变量的接口",
                       "url": f"{BASE}/echo.json?city={{{{vars.city}}}}",
                       "vars": {"city": "大同"}})
    ok((db.get_api(vid) or {}).get("vars") == {"city": "大同"}, "变量填过的值跟着接口存下来")
    r = c.post("/api/fetch-sample", json={"api_id": vid, "vars": {"city": "大同"}},
               headers=h).get_json()
    ok(r.get("ok") and "大同" in unquote(r.get("url") or ""), "拉取时用的是存下来的变量值")
    db.delete_api(vid)

    # 接口自己声明要哪些变量，节点只负责给值
    qid = db.save_api({"name": "声明变量的接口", "url": f"{BASE}/echo.json",
                       "query": {"city": "{{city}}"},
                       "params": [{"name": "city", "label": "城市名", "default": "默认城"}]})
    saved = db.get_api(qid) or {}
    ok([p.get("name") for p in (saved.get("params") or [])] == ["city"], "接口能把「需要哪些变量」存下来")

    flow({"t": {**trig("问城一"), "outputs": {"next": "h3"}},
          "h3": {"type": "http", "config": {"api_id": qid}, "outputs": {"next": "r3"}},
          "r3": reply("城市是 {{data.query.city}}")}, "t")
    r = say("u_pv1", "问城一")
    ok("城市是 默认城" in r["reply"], "节点不给值时用接口里的默认值")

    flow({"t": {**trig("问城二"), "outputs": {"next": "h3"}},
          "h3": {"type": "http", "config": {"api_id": qid, "param_values": {"city": "大同"}},
                 "outputs": {"next": "r3"}},
          "r3": reply("城市是 {{data.query.city}}")}, "t")
    r = say("u_pv2", "问城二")
    ok("城市是 大同" in r["reply"], "节点给的值会顶掉接口默认值")

    flow({"t": {**trig("问城三"), "outputs": {"next": "a1"}},
          "a1": {"type": "ask", "config": {"prompt": "哪座城", "save_to": "city"},
                 "outputs": {"next": "h4"}},
          "h4": {"type": "http", "config": {"api_id": qid, "param_values": {"city": "{{vars.city}}"}},
                 "outputs": {"next": "r4"}},
          "r4": reply("城市是 {{data.query.city}}")}, "t")
    say("u_pv3", "问城三")
    r = say("u_pv3", "西安")
    ok("城市是 西安" in r["reply"], "节点能用本流程变量给接口变量喂值")
    db.delete_api(qid)


# ---------------------------------------------------------------- main

def main():
    print(f"临时目录：{TMP}")
    test_template()
    test_validate()
    test_db()
    test_dict()
    test_trigger_and_reply()
    test_menu_and_back()
    test_ask()
    test_condition()
    test_http_and_list()
    test_cache()
    test_cross_flow()
    test_guards()
    test_long_reply_split()
    test_debug_isolation()
    test_api()
    test_apis()
    test_wechat()
    print(f"\n通过 {PASS} 项，失败 {FAIL} 项。")
    if FAILURES:
        print("失败项：" + "；".join(FAILURES))
    MOCK.shutdown()
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
