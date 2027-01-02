"""管理后台：REST API（文档第 8 节的扩展版）+ 三页静态工作台。

鉴权：首次访问设管理员密码（哈希存 settings 表），之后用 session cookie 登录；
登录连续失败 5 次按 IP 锁 5 分钟；所有写接口都要带 X-CSRF 头。
"""
import hashlib
import hmac
import json
import os
import time

from flask import (Blueprint, abort, jsonify, make_response, request, send_from_directory,
                   session)

from .. import config
from ..db import models as db
from ..engine import core, fetch, nodes as N

bp = Blueprint("admin", __name__)

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
PWD_KEY = "admin_password_hash"
SALT = "wx-mp-robot::v1"

_fails = {}
LOCK_SECONDS = 300
MAX_FAILS = 5


def _hash(password):
    return hashlib.sha256((SALT + str(password)).encode("utf-8")).hexdigest()


def _csrf():
    token = session.get("csrf")
    if not token:
        token = hashlib.sha256(os.urandom(16)).hexdigest()[:24]
        session["csrf"] = token
    return token


def _logged_in():
    return bool(session.get("admin"))


def _need_setup():
    return not db.get_setting(PWD_KEY, "")


def require_admin(fn):
    def wrapper(*a, **kw):
        if not _logged_in():
            return jsonify({"ok": False, "error": "未登录", "need_login": True}), 401
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            token = request.headers.get("X-CSRF") or (request.get_json(silent=True) or {}).get("csrf")
            if not token or token != session.get("csrf"):
                return jsonify({"ok": False, "error": "页面已过期，请刷新"}), 403
        return fn(*a, **kw)
    wrapper.__name__ = fn.__name__
    return wrapper


# ---------------------------------------------------------------- 页面


@bp.get("/")
def root():
    return make_response("""<!doctype html><meta charset="utf-8">
<title>wx-mp-robot</title><p style="font-family:system-ui;padding:40px">
后台在 <a href="/admin">/admin</a>，微信回调在 /wechat，探活 /health。</p>""", 200)


@bp.after_request
def _no_store_api(resp):
    """接口一律不缓存，免得改了节点字段前端还拿旧的。"""
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp


def _asset_version():
    """按静态文件的修改时间给资源地址加版本号，改完刷新就生效，不用清缓存。"""
    try:
        return str(int(max(os.path.getmtime(os.path.join(STATIC_DIR, f))
                           for f in ("app.js", "style.css"))))
    except OSError:
        return "1"


@bp.get("/admin")
@bp.get("/admin/<path:sub>")
def admin_page(sub=""):
    with open(os.path.join(STATIC_DIR, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    ver = _asset_version()
    html = (html.replace("/static/style.css", "/static/style.css?v=" + ver)
                .replace("/static/app.js", "/static/app.js?v=" + ver))
    resp = make_response(html, 200)
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@bp.get("/static/<path:filename>")
def static_file(filename):
    return send_from_directory(STATIC_DIR, filename)


# ---------------------------------------------------------------- 登录


@bp.get("/api/me")
def me():
    return jsonify({
        "ok": True,
        "need_setup": _need_setup(),
        "logged_in": _logged_in(),
        "csrf": _csrf(),
        "version": config.VERSION,
        "schema_version": config.SCHEMA_VERSION,
    })


@bp.post("/api/setup")
def setup():
    if not _need_setup():
        return jsonify({"ok": False, "error": "管理员密码已经设过了"}), 400
    data = request.get_json(silent=True) or {}
    pwd = str(data.get("password") or "")
    if len(pwd) < 6:
        return jsonify({"ok": False, "error": "密码至少 6 位"}), 400
    db.put_setting(PWD_KEY, _hash(pwd))
    session["admin"] = True
    return jsonify({"ok": True, "csrf": _csrf()})


@bp.post("/api/login")
def login():
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0]
    limit = _fails.get(ip)
    if limit and limit[0] >= MAX_FAILS and limit[1] > time.time():
        left = int(limit[1] - time.time())
        return jsonify({"ok": False, "error": f"失败次数太多，请 {left} 秒后再试"}), 429
    data = request.get_json(silent=True) or {}
    pwd = str(data.get("password") or "")
    stored = db.get_setting(PWD_KEY, "")
    if _need_setup():
        return jsonify({"ok": False, "error": "还没设管理员密码", "need_setup": True}), 400
    if not hmac.compare_digest(_hash(pwd), stored):
        _fails[ip] = ((limit[0] if limit else 0) + 1, time.time() + LOCK_SECONDS)
        return jsonify({"ok": False, "error": "密码不对"}), 401
    _fails.pop(ip, None)
    session["admin"] = True
    session.permanent = True
    return jsonify({"ok": True, "csrf": _csrf()})


@bp.post("/api/logout")
def logout():
    session.clear()
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 流程


@bp.get("/api/node-schemas")
@require_admin
def node_schemas():
    return jsonify({"ok": True, "schemas": N.NODE_SCHEMAS})


@bp.get("/api/flows")
@require_admin
def flows_list():
    rows = []
    for f in db.list_flows():
        try:
            graph = json.loads(f["graph_json"])
        except Exception:
            graph = {}
        rows.append({
            "id": f["id"], "name": f["name"], "description": f["description"],
            "is_enabled": bool(f["is_enabled"]),
            "updated_at": f["updated_at"], "created_at": f["created_at"],
            "node_count": len(graph.get("nodes") or {}),
            "trigger": N.trigger_summary(graph),
            "problems": N.validate_graph(graph),
        })
    return jsonify({"ok": True, "flows": rows})


@bp.post("/api/flows")
@require_admin
def flows_create():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip() or "未命名流程"
    graph = data.get("graph") or {
        "schema_version": config.SCHEMA_VERSION,
        "start_node": "n_trigger_1",
        "nodes": {
            "n_trigger_1": {"type": "trigger", "title": "开始",
                            "config": {"match_type": "exact", "keywords": ""},
                            "outputs": {"next": ""}, "ui": {"x": 60, "y": 80}},
        },
    }
    flow = db.create_flow(name, graph, str(data.get("description") or ""),
                          bool(data.get("is_enabled", True)))
    return jsonify({"ok": True, "flow": _flow_payload(flow)})


def _flow_payload(flow):
    return {
        "id": flow["id"], "name": flow["name"], "description": flow["description"],
        "is_enabled": bool(flow["is_enabled"]),
        "graph": json.loads(flow["graph_json"]),
        "updated_at": flow["updated_at"],
    }


@bp.get("/api/flows/<flow_id>")
@require_admin
def flows_get(flow_id):
    flow = db.get_flow(flow_id)
    if not flow:
        return jsonify({"ok": False, "error": "流程不存在"}), 404
    return jsonify({"ok": True, "flow": _flow_payload(flow)})


@bp.put("/api/flows/<flow_id>")
@require_admin
def flows_put(flow_id):
    data = request.get_json(silent=True) or {}
    graph = data.get("graph")
    if graph is not None:
        problems = N.validate_graph(graph)
        if problems and not data.get("force"):
            return jsonify({"ok": False, "error": "；".join(problems[:4]), "problems": problems}), 400
    flow = db.update_flow(
        flow_id,
        name=data.get("name"),
        graph=graph,
        description=data.get("description"),
        enabled=data.get("is_enabled"),
    )
    if not flow:
        return jsonify({"ok": False, "error": "流程不存在"}), 404
    return jsonify({"ok": True, "flow": _flow_payload(flow)})


@bp.delete("/api/flows/<flow_id>")
@require_admin
def flows_delete(flow_id):
    if not db.get_flow(flow_id):
        return jsonify({"ok": False, "error": "流程不存在"}), 404
    db.delete_flow(flow_id)
    return jsonify({"ok": True})


@bp.post("/api/flows/<flow_id>/duplicate")
@require_admin
def flows_duplicate(flow_id):
    flow = db.get_flow(flow_id)
    if not flow:
        return jsonify({"ok": False, "error": "流程不存在"}), 404
    new = db.create_flow(flow["name"] + " 副本", json.loads(flow["graph_json"]),
                         flow["description"], False)
    return jsonify({"ok": True, "flow": _flow_payload(new)})


@bp.post("/api/validate")
@require_admin
def validate():
    data = request.get_json(silent=True) or {}
    return jsonify({"ok": True, "problems": N.validate_graph(data.get("graph") or {})})


# ---------------------------------------------------------------- 数据字典


@bp.get("/api/dicts")
@require_admin
def dicts_list():
    return jsonify({"ok": True, "dicts": db.list_dicts()})


@bp.post("/api/dicts")
@require_admin
def dicts_create():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "给这张表起个名字，比如 城市"}), 400
    if len(name) > 40:
        return jsonify({"ok": False, "error": "表名别超过 40 个字"}), 400
    db.create_dict(name, data.get("note") or "")
    return jsonify({"ok": True, "dicts": db.list_dicts()})


@bp.get("/api/dicts/<name>")
@require_admin
def dicts_get(name):
    if not db.dict_exists(name):
        return jsonify({"ok": False, "error": "这张表不存在"}), 404
    table = db.get_dict(name) or {}
    rows = [{"k": k, "v": v} for k, v in table.items()]
    note = next((d["note"] for d in db.list_dicts() if d["name"] == name), "")
    return jsonify({"ok": True, "name": name, "note": note, "items": rows})


@bp.put("/api/dicts/<name>")
@require_admin
def dicts_put(name):
    data = request.get_json(silent=True) or {}
    items = data.get("items")
    if not isinstance(items, (list, dict)):
        return jsonify({"ok": False, "error": "items 要是 [{k,v}] 或 {k:v}"}), 400
    if isinstance(items, (list, dict)) and len(items) > 2000:
        return jsonify({"ok": False, "error": "一张表最多 2000 条，多的拆成几张"}), 400
    if data.get("note") is not None:
        db.create_dict(name, data.get("note"))
    n = db.put_dict_items(name, items, replace=bool(data.get("replace")))
    return jsonify({"ok": True, "name": name, "count": len(db.get_dict(name) or {}),
                    "written": n, "dicts": db.list_dicts()})


@bp.delete("/api/dicts/<name>")
@require_admin
def dicts_delete(name):
    db.delete_dict(name)
    return jsonify({"ok": True, "dicts": db.list_dicts()})


# ---------------------------------------------------------------- 设置


@bp.get("/api/settings")
@require_admin
def settings_get():
    return jsonify({"ok": True, "settings": db.get_settings(),
                    "flows": [{"id": f["id"], "name": f["name"]} for f in db.list_flows()]})


@bp.put("/api/settings")
@require_admin
def settings_put():
    data = request.get_json(silent=True) or {}
    allowed = set(config.DEFAULT_SETTINGS)
    payload = {k: v for k, v in (data.get("settings") or {}).items() if k in allowed}
    if not payload:
        return jsonify({"ok": False, "error": "没有要保存的设置"}), 400
    if "ttl" in payload:
        try:
            int(payload["ttl"])
        except Exception:
            return jsonify({"ok": False, "error": "会话 TTL 要是数字（秒）"}), 400
    if "http_timeout" in payload:
        try:
            if float(payload["http_timeout"]) > config.MAX_TIMEOUT:
                return jsonify({"ok": False, "error": f"接口超时最多 {config.MAX_TIMEOUT} 秒（微信 5 秒红线）"}), 400
        except Exception:
            return jsonify({"ok": False, "error": "接口超时要是数字"}), 400
    db.put_settings(payload)
    return jsonify({"ok": True, "settings": db.get_settings()})


# ---------------------------------------------------------------- 调试


@bp.post("/api/debug/send")
@require_admin
def debug_send():
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "")
    user_id = str(data.get("debug_user_id") or config.DEBUG_USER_ID)
    if not text.strip():
        return jsonify({"ok": False, "error": "先输入一句话"}), 400
    result = core.handle_message(user_id, text, is_debug=True)
    return jsonify({"ok": True, **result})


@bp.post("/api/debug/reset")
@require_admin
def debug_reset():
    data = request.get_json(silent=True) or {}
    user_id = str(data.get("debug_user_id") or config.DEBUG_USER_ID)
    db.delete_session(user_id)
    N.item_cache_clear(user_id)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 日志与轨迹


@bp.get("/api/logs/sessions")
@require_admin
def logs_sessions():
    user_id = request.args.get("user_id") or None
    flow_id = request.args.get("flow_id") or None
    has_error = request.args.get("has_error") in ("1", "true", "yes")
    return jsonify({"ok": True, "sessions": db.list_log_sessions(user_id, flow_id, has_error)})


@bp.get("/api/logs/sessions/<user_id>")
@require_admin
def logs_detail(user_id):
    return jsonify({"ok": True, "logs": db.get_user_logs(user_id)})


@bp.post("/api/logs/sessions/<user_id>/reset")
@require_admin
def logs_reset(user_id):
    db.delete_session(user_id)
    N.item_cache_clear(user_id)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 接口探测


@bp.post("/api/fetch-sample")
@require_admin
def fetch_sample():
    """拉一次接口，自动识别列表路径和字段，给编辑器一键填充。"""
    data = request.get_json(silent=True) or {}
    base = {}
    api_id = str(data.get("api_id") or "").strip()
    if api_id:
        base = db.get_api(api_id) or {}
    cfg = {
        "url": str(data.get("url") or base.get("url") or "").strip(),
        "method": data.get("method") or base.get("method") or "GET",
        "query": data.get("query") if data.get("query") is not None else (base.get("query") or {}),
        "headers": data.get("headers") if data.get("headers") is not None else (base.get("headers") or {}),
        "body": data.get("body") if data.get("body") is not None else (base.get("body") or {}),
        "body_raw": data.get("body_raw") or base.get("body_raw"),
        "body_type": data.get("body_type") or base.get("body_type") or "json",
        "params": data.get("params") if data.get("params") is not None else (base.get("params") or []),
        "param_values": data.get("param_values") if data.get("param_values") is not None else (base.get("param_values") or {}),
        "timeout": data.get("timeout") or base.get("timeout") or 4,
    }
    if not cfg["url"]:
        return jsonify({"ok": False, "error": "先填接口地址"}), 400
    vars_map = data.get("vars") or {}
    ctx = {"vars": vars_map, "msg": {"text": ""}, "user": {"id": "admin:probe"},
           "settings": db.get_settings(), "data": {}}
    url, method, headers, body = N.build_request(cfg, ctx)
    try:
        payload = fetch.fetch_json(
            url, method=method, headers=headers,
            timeout=cfg["timeout"], body=body,
            user_agent=db.get_settings().get("http_user_agent"),
        )
    except fetch.FetchError as e:
        return jsonify({"ok": False, "error": str(e), "url": url}), 400
    paths = _detect_paths(payload)
    first = payload
    if isinstance(payload, dict):
        first = payload
    return jsonify({"ok": True, "data": _clip(payload), "paths": paths,
                    "leaves": _leaf_paths(payload), "url": url})


# ---------------------------------------------------------------- 接口模板
# 存一整套接口配置，下次新建接口节点直接套用

@bp.get("/api/api-templates")
@require_admin
def api_templates_list():
    out = []
    for r in db.list_api_templates():
        try:
            cfg = json.loads(r["config_json"] or "{}")
        except Exception:
            cfg = {}
        out.append({"id": r["id"], "name": r["name"], "config": cfg,
                    "updated_at": r["updated_at"]})
    return jsonify({"ok": True, "templates": out})


@bp.post("/api/api-templates")
@require_admin
def api_templates_save():
    data = request.get_json(silent=True) or {}
    cfg = data.get("config")
    if not isinstance(cfg, dict):
        return jsonify({"ok": False, "error": "config 必须是对象"}), 400
    name = str(data.get("name") or "").strip() or "未命名接口"
    tid = db.save_api_template(name, json.dumps(cfg, ensure_ascii=False), data.get("id"))
    return jsonify({"ok": True, "id": tid, "name": name})


@bp.delete("/api/api-templates/<tpl_id>")
@require_admin
def api_templates_delete(tpl_id):
    db.delete_api_template(tpl_id)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- 接口库
# 接口是独立的东西：一处在「接口」页里定义、测试、存示例；流程节点只挑一个接口来用

SAMPLE_MAX_BYTES = 64000

@bp.get("/api/apis")
@require_admin
def apis_list():
    items = []
    for a in db.list_apis():
        items.append({"id": a["id"], "name": a["name"], "method": a["method"], "url": a["url"],
                      "extract_map": a.get("extract_map") or {},
                      "params": a.get("params") or [],
                      "sample_at": a.get("sample_at") or "",
                      "has_sample": bool(a.get("sample")),
                      "updated_at": a["updated_at"]})
    return jsonify({"ok": True, "apis": items})


@bp.get("/api/apis/<api_id>")
@require_admin
def apis_get(api_id):
    a = db.get_api(api_id)
    if not a:
        return jsonify({"ok": False, "error": "接口不存在"}), 404
    return jsonify({"ok": True, "api": a})


@bp.post("/api/apis")
@require_admin
def apis_save():
    data = request.get_json(silent=True) or {}
    cfg = data.get("api")
    if not isinstance(cfg, dict):
        return jsonify({"ok": False, "error": "api 必须是对象"}), 400
    if not str(cfg.get("url") or "").strip():
        return jsonify({"ok": False, "error": "先填接口地址"}), 400
    api_id = db.save_api(cfg)
    return jsonify({"ok": True, "id": api_id})


@bp.delete("/api/apis/<api_id>")
@require_admin
def apis_delete(api_id):
    db.delete_api(api_id)
    return jsonify({"ok": True})


@bp.post("/api/apis/<api_id>/sample")
@require_admin
def apis_sample(api_id):
    """把这次拉到的返回存进接口，下次编辑直接看。"""
    a = db.get_api(api_id)
    if not a:
        return jsonify({"ok": False, "error": "接口不存在"}), 404
    data = request.get_json(silent=True) or {}
    text = data.get("text")
    if text is None:
        text = json.dumps(data.get("data"), ensure_ascii=False, indent=2)
    text = str(text)
    raw = text.encode("utf-8")
    truncated = len(raw) > SAMPLE_MAX_BYTES
    if truncated:
        text = raw[:SAMPLE_MAX_BYTES].decode("utf-8", "ignore")
    a["sample"] = {"text": text, "truncated": truncated,
                   "leaves": data.get("leaves") or [],
                   "paths": data.get("paths") or [],
                   "vars": data.get("vars") or {}}
    a["sample_at"] = db.now_str()
    db.save_api(a)
    return jsonify({"ok": True, "truncated": truncated, "sample_at": a["sample_at"]})


# ---------------------------------------------------------------- 节点里的示例数据
# 拉过一次就存下来（不进流程配置），下次打开编辑页直接看，不用重拉



@bp.get("/api/node-sample")
@require_admin
def node_sample_get():
    flow_id = str(request.args.get("flow_id") or "").strip()
    node_id = str(request.args.get("node_id") or "").strip()
    if not flow_id or not node_id:
        return jsonify({"ok": False, "error": "缺少 flow_id / node_id"}), 400
    row = db.get_node_sample(flow_id, node_id)
    if not row:
        return jsonify({"ok": True, "sample": None})
    try:
        sample = json.loads(row["payload_json"] or "{}")
    except Exception:
        sample = None
    return jsonify({"ok": True, "sample": sample, "at": row["updated_at"]})


@bp.post("/api/node-sample")
@require_admin
def node_sample_save():
    data = request.get_json(silent=True) or {}
    flow_id = str(data.get("flow_id") or "").strip()
    node_id = str(data.get("node_id") or "").strip()
    if not flow_id or not node_id:
        return jsonify({"ok": False, "error": "缺少 flow_id / node_id"}), 400
    sample = data.get("sample")
    if not isinstance(sample, dict):
        return jsonify({"ok": False, "error": "sample 必须是对象"}), 400
    text = sample.get("text")
    if text is None:
        text = json.dumps(sample.get("data"), ensure_ascii=False, indent=2)
    text = str(text)
    raw = text.encode("utf-8")
    truncated = len(raw) > SAMPLE_MAX_BYTES
    if truncated:
        text = raw[:SAMPLE_MAX_BYTES].decode("utf-8", "ignore")
    payload = {
        "text": text,
        "truncated": truncated,
        "leaves": sample.get("leaves") or [],
        "paths": sample.get("paths") or [],
        "vars": sample.get("vars") or {},
    }
    db.save_node_sample(flow_id, node_id, json.dumps(payload, ensure_ascii=False))
    return jsonify({"ok": True, "truncated": truncated})


@bp.delete("/api/node-sample")
@require_admin
def node_sample_delete():
    flow_id = str(request.args.get("flow_id") or "").strip()
    node_id = str(request.args.get("node_id") or "").strip()
    if not flow_id or not node_id:
        return jsonify({"ok": False, "error": "缺少 flow_id / node_id"}), 400
    db.delete_node_sample(flow_id, node_id)
    return jsonify({"ok": True})


def _detect_paths(payload):
    """找出返回里所有数组：路径 + 条数 + 前几行的字段名。"""
    out = []
    seen = set()

    def walk(value, path, depth):
        if depth > 4 or len(out) >= 8:
            return
        if isinstance(value, list):
            if value and isinstance(value[0], dict):
                fields = list(value[0].keys())[:12]
                if path not in seen:
                    seen.add(path)
                    out.append({"path": path, "count": len(value), "fields": fields, "rows": _clip(value[:3])})
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else k, depth + 1)

    walk(payload, "", 0)
    if isinstance(payload, list):
        out.insert(0, {"path": "", "count": len(payload), "fields": [], "rows": _clip(payload[:3])})
    return out


def _leaf_paths(payload, limit=120):
    """列出所有能直接取到的标量路径（数组只展开第 0 个元素），给编辑器点选。"""
    out = []

    def walk(value, path, depth):
        if depth > 5 or len(out) >= limit:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, f"{path}.{k}" if path else k, depth + 1)
        elif isinstance(value, list):
            if value:
                walk(value[0], f"{path}.0" if path else "0", depth + 1)
        elif value is not None:
            out.append({"path": path, "value": str(value)[:60]})

    walk(payload, "", 0)
    return out


def _clip(value, limit=3):
    if isinstance(value, list):
        return value[:limit]
    if isinstance(value, dict):
        clipped = {}
        for k, v in list(value.items())[:20]:
            clipped[k] = v[:limit] if isinstance(v, list) else v
        return clipped
    return value
