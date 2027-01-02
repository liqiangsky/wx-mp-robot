"""SQLite 存储层：5 张表 + CRUD。

表结构按 v1.0 设计文档第 5 节；`user_sessions` 额外多一列 `stack_json`，
用来记「上一层」栈，让「返回」这类体验在不改文档主键结构的前提下也能工作。

sqlite3 标准库，单文件零配置；线程内复用连接，测试可用临时库。
"""
import json
import sqlite3
import threading
import time
import uuid

from .. import config

_local = threading.local()
_db_path = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS flows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT DEFAULT '',
    is_enabled INTEGER DEFAULT 1,
    graph_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_sessions (
    user_id TEXT PRIMARY KEY,
    flow_id TEXT NOT NULL,
    current_node_id TEXT NOT NULL,
    vars_json TEXT DEFAULT '{}',
    retry_count INTEGER DEFAULT 0,
    stack_json TEXT DEFAULT '[]',
    expire_at TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS chat_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    content TEXT NOT NULL,
    flow_id TEXT,
    is_debug INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS step_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    log_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    node_type TEXT NOT NULL,
    status TEXT NOT NULL,
    vars_snapshot TEXT DEFAULT '{}',
    error_msg TEXT,
    cost_ms INTEGER DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dicts (
    name TEXT PRIMARY KEY,
    note TEXT DEFAULT '',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dict_items (
    dict_name TEXT NOT NULL,
    k TEXT NOT NULL,
    v TEXT NOT NULL,
    PRIMARY KEY (dict_name, k)
);

CREATE INDEX IF NOT EXISTS idx_dict_items_name ON dict_items (dict_name);

CREATE TABLE IF NOT EXISTS api_templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS node_samples (
    flow_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (flow_id, node_id)
);

CREATE TABLE IF NOT EXISTS apis (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'GET',
    url TEXT NOT NULL DEFAULT '',
    query_json TEXT NOT NULL DEFAULT '{}',
    headers_json TEXT NOT NULL DEFAULT '{}',
    body_json TEXT NOT NULL DEFAULT '{}',
    body_raw TEXT DEFAULT '',
    body_type TEXT NOT NULL DEFAULT 'json',
    vars_json TEXT NOT NULL DEFAULT '{}',
    params_json TEXT NOT NULL DEFAULT '[]',
    timeout REAL DEFAULT 4,
    cache_ttl INTEGER DEFAULT 0,
    extract_json TEXT NOT NULL DEFAULT '{}',
    sample_json TEXT DEFAULT '',
    sample_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_chat_logs_user_time ON chat_logs (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_chat_logs_time ON chat_logs (created_at);
CREATE INDEX IF NOT EXISTS idx_step_traces_log_id ON step_traces (log_id);
CREATE INDEX IF NOT EXISTS idx_step_traces_user ON step_traces (user_id, log_id);
CREATE INDEX IF NOT EXISTS idx_user_sessions_expire ON user_sessions (expire_at);
"""


def now_str(offset_sec=0):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + offset_sec))


def new_id(prefix="flow"):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------- 连接

def connect(path=None):
    """取当前线程的连接；首次调用前可 set_db_path 指定库文件（测试用）。"""
    target = str(path or _db_path or config.DB_FILE)
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == target:
        return conn
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    if target != ":memory:":
        import os
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _local.conn = conn
    _local.path = target
    return conn


def set_db_path(path):
    global _db_path
    close_connection()
    _db_path = str(path)


def close_connection():
    """关掉当前线程的连接（换库、删库前必须调用，Windows 上文件锁很硬）。"""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _local.conn = None
    _local.path = None


def init_db(path=None):
    if path:
        set_db_path(path)
    conn = connect()
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


# 老库补列：只加不删，改坏了也不影响已有数据
_EXTRA_COLUMNS = (
    ("apis", "body_type", "TEXT NOT NULL DEFAULT 'json'"),
    ("apis", "vars_json", "TEXT NOT NULL DEFAULT '{}'"),
    ("apis", "params_json", "TEXT NOT NULL DEFAULT '[]'"),
)


def _migrate(conn):
    for table, column, decl in _EXTRA_COLUMNS:
        try:
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        except Exception:
            continue
        if column in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except Exception:
            pass


def _rows(sql, args=()):
    return [dict(r) for r in connect().execute(sql, args).fetchall()]


def _row(sql, args=()):
    r = connect().execute(sql, args).fetchone()
    return dict(r) if r else None


def _exec(sql, args=()):
    conn = connect()
    cur = conn.execute(sql, args)
    conn.commit()
    return cur


# ---------------------------------------------------------------- settings

def get_settings():
    out = dict(config.DEFAULT_SETTINGS)
    for r in _rows("SELECT key, value FROM settings"):
        out[r["key"]] = r["value"]
    return out


def get_setting(key, default=""):
    r = _row("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default


def put_settings(values):
    conn = connect()
    for k, v in (values or {}).items():
        conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (str(k), str(v), now_str()),
        )
    conn.commit()


def put_setting(key, value):
    put_settings({key: value})


# ---------------------------------------------------------------- flows

def list_flows():
    return _rows("SELECT * FROM flows ORDER BY updated_at DESC")


def get_flow(flow_id):
    return _row("SELECT * FROM flows WHERE id=?", (flow_id,))


def create_flow(name, graph, description="", enabled=1, flow_id=None):
    fid = flow_id or new_id()
    graph_json = json.dumps(graph, ensure_ascii=False)
    _exec(
        "INSERT INTO flows(id, name, description, is_enabled, graph_json, created_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (fid, name, description, 1 if enabled else 0, graph_json, now_str(), now_str()),
    )
    return get_flow(fid)


def update_flow(flow_id, name=None, graph=None, description=None, enabled=None):
    cur = get_flow(flow_id)
    if not cur:
        return None
    _exec(
        "UPDATE flows SET name=?, description=?, is_enabled=?, graph_json=?, updated_at=? WHERE id=?",
        (
            name if name is not None else cur["name"],
            description if description is not None else cur["description"],
            int(enabled) if enabled is not None else cur["is_enabled"],
            json.dumps(graph, ensure_ascii=False) if graph is not None else cur["graph_json"],
            now_str(),
            flow_id,
        ),
    )
    return get_flow(flow_id)


def delete_flow(flow_id):
    _exec("DELETE FROM user_sessions WHERE flow_id=?", (flow_id,))
    _exec("DELETE FROM flows WHERE id=?", (flow_id,))
    return True


def enabled_flows():
    return _rows("SELECT * FROM flows WHERE is_enabled=1 ORDER BY updated_at DESC")


# ---------------------------------------------------------------- sessions

def get_session(user_id):
    r = _row("SELECT * FROM user_sessions WHERE user_id=?", (user_id,))
    if not r:
        return None
    if r["expire_at"] < now_str():
        delete_session(user_id)
        return None
    r["vars"] = json.loads(r["vars_json"] or "{}")
    try:
        r["stack"] = json.loads(r["stack_json"] or "[]")
    except Exception:
        r["stack"] = []
    return r


def save_session(user_id, flow_id, current_node_id, vars_map, retry_count=0, stack=None, ttl=None):
    ttl = int(ttl or config.SESSION_TTL)
    _exec(
        "INSERT INTO user_sessions(user_id, flow_id, current_node_id, vars_json, retry_count, stack_json, expire_at, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET flow_id=excluded.flow_id, current_node_id=excluded.current_node_id, "
        "vars_json=excluded.vars_json, retry_count=excluded.retry_count, stack_json=excluded.stack_json, "
        "expire_at=excluded.expire_at, updated_at=excluded.updated_at",
        (
            user_id, flow_id, current_node_id,
            json.dumps(vars_map or {}, ensure_ascii=False),
            int(retry_count or 0),
            json.dumps(stack or [], ensure_ascii=False),
            now_str(max(1, ttl)),
            now_str(),
        ),
    )


def touch_session(user_id, ttl=None):
    _exec("UPDATE user_sessions SET expire_at=? WHERE user_id=?",
          (now_str(max(1, int(ttl or config.SESSION_TTL))), user_id))


def delete_session(user_id):
    _exec("DELETE FROM user_sessions WHERE user_id=?", (user_id,))


def count_sessions():
    return _row("SELECT COUNT(*) AS n FROM user_sessions")["n"]


# ---------------------------------------------------------------- logs

def add_log(user_id, direction, content, flow_id=None, is_debug=0):
    cur = _exec(
        "INSERT INTO chat_logs(user_id, direction, content, flow_id, is_debug, created_at) VALUES(?,?,?,?,?,?)",
        (user_id, direction, str(content), flow_id, 1 if is_debug else 0, now_str()),
    )
    return cur.lastrowid


def add_trace(log_id, user_id, node_id, node_type, status, vars_snapshot=None, error_msg=None, cost_ms=0):
    snap = json.dumps(vars_snapshot or {}, ensure_ascii=False)
    if len(snap) > config.MAX_TRACE_SNAPSHOT:
        snap = snap[: config.MAX_TRACE_SNAPSHOT] + '..."}'
    _exec(
        "INSERT INTO step_traces(log_id, user_id, node_id, node_type, status, vars_snapshot, error_msg, cost_ms, created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (log_id, user_id, node_id, node_type, status, snap, error_msg, int(cost_ms or 0), now_str()),
    )


def list_log_sessions(user_id=None, flow_id=None, has_error=None, limit=200):
    where, args = [], []
    if user_id:
        where.append("user_id LIKE ?")
        args.append(f"%{user_id}%")
    if flow_id:
        where.append("flow_id=?")
        args.append(flow_id)
    sql = (
        "SELECT user_id, MAX(created_at) AS last_at, COUNT(*) AS msg_count, "
        "SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS in_count, "
        "MAX(is_debug) AS is_debug, "
        "(SELECT flow_id FROM chat_logs c2 WHERE c2.user_id=c.user_id ORDER BY id DESC LIMIT 1) AS flow_id "
        "FROM chat_logs c "
    )
    if where:
        sql += "WHERE " + " AND ".join(where) + " "
    sql += "GROUP BY user_id ORDER BY last_at DESC LIMIT ?"
    args.append(int(limit))
    rows = _rows(sql, args)
    for r in rows:
        s = _row("SELECT current_node_id, expire_at FROM user_sessions WHERE user_id=?", (r["user_id"],))
        if s and s["expire_at"] >= now_str():
            r["state"] = "waiting"
            r["current_node_id"] = s["current_node_id"]
        else:
            r["state"] = "idle"
            r["current_node_id"] = ""
        r["has_error"] = bool(
            _row("SELECT 1 AS x FROM step_traces WHERE user_id=? AND status='error' LIMIT 1", (r["user_id"],))
        )
        flow = get_flow(r["flow_id"]) if r.get("flow_id") else None
        r["flow_name"] = flow["name"] if flow else ""
    if has_error:
        rows = [r for r in rows if r["has_error"]]
    return rows


def get_user_logs(user_id, limit=200):
    logs = _rows("SELECT * FROM chat_logs WHERE user_id=? ORDER BY id ASC LIMIT ?", (user_id, limit))
    for lg in logs:
        lg["traces"] = _rows(
            "SELECT * FROM step_traces WHERE log_id=? ORDER BY id ASC", (lg["id"],)
        )
    return logs


def purge_old_logs(days=None):
    days = int(days or config.LOG_KEEP_DAYS)
    cutoff = now_str(-days * 86400)
    _exec("DELETE FROM step_traces WHERE created_at < ?", (cutoff,))
    _exec("DELETE FROM chat_logs WHERE created_at < ?", (cutoff,))


# ---------------------------------------------------------------- 字典（可维护对照表）
#
# 引擎只提供「按表名 + 键取值」这一个动作，表里装什么完全由使用者在后台填：
#   城市 → latitude=40.09&longitude=113.29     天气
#   地区 → 140200                              报名数据
#   书名 → 9787536692930                       图书
# 数据在运行库里，不属于代码；换业务只换表内容。

# ---------------------------------------------------------------- 接口模板
# 把一整套接口配置（地址/方法/参数/请求头/字段映射）存下来，下次套用

def list_api_templates():
    return _rows("SELECT id, name, config_json, updated_at FROM api_templates ORDER BY updated_at DESC")


def get_api_template(tpl_id):
    return _row("SELECT id, name, config_json, updated_at FROM api_templates WHERE id=?",
                (str(tpl_id or ""),))


def save_api_template(name, config_json, tpl_id=None):
    name = str(name or "").strip() or "未命名接口"
    tpl_id = str(tpl_id or "").strip() or new_id("tpl")
    _exec("INSERT OR REPLACE INTO api_templates(id, name, config_json, updated_at) VALUES(?,?,?,?)",
          (tpl_id, name, config_json, now_str()))
    return tpl_id


def delete_api_template(tpl_id):
    _exec("DELETE FROM api_templates WHERE id=?", (str(tpl_id or ""),))


# ---------------------------------------------------------------- 节点里的示例数据
# 接口节点拉过一次就把返回存下来（不写进流程配置），下次编辑直接看，不用重拉

def get_node_sample(flow_id, node_id):
    return _row("SELECT payload_json, updated_at FROM node_samples WHERE flow_id=? AND node_id=?",
                (str(flow_id or ""), str(node_id or "")))


def save_node_sample(flow_id, node_id, payload_json):
    _exec("INSERT OR REPLACE INTO node_samples(flow_id, node_id, payload_json, updated_at) VALUES(?,?,?,?)",
          (str(flow_id or ""), str(node_id or ""), payload_json, now_str()))


def delete_node_sample(flow_id, node_id):
    _exec("DELETE FROM node_samples WHERE flow_id=? AND node_id=?",
          (str(flow_id or ""), str(node_id or "")))


def clear_node_samples(flow_id):
    _exec("DELETE FROM node_samples WHERE flow_id=?", (str(flow_id or ""),))


# ---------------------------------------------------------------- 接口库
# 一个接口只定义一次（地址/方法/参数/请求头/POST 体/示例数据），流程里的节点只引用它的 id

API_COLUMNS = ("id, name, method, url, query_json, headers_json, body_json, body_raw, body_type, "
               "vars_json, params_json, timeout, cache_ttl, extract_json, sample_json, sample_at, "
               "updated_at")


def _api_out(row):
    if not row:
        return None
    out = dict(row)
    for src, dst in (("query_json", "query"), ("headers_json", "headers"),
                     ("body_json", "body"), ("extract_json", "extract_map"),
                     ("vars_json", "vars")):
        try:
            out[dst] = json.loads(out.get(src) or "{}")
        except Exception:
            out[dst] = {}
        out.pop(src, None)
    try:
        out["params"] = json.loads(out.get("params_json") or "[]")
    except Exception:
        out["params"] = []
    if not isinstance(out["params"], list):
        out["params"] = []
    out.pop("params_json", None)
    try:
        out["sample"] = json.loads(out.get("sample_json") or "null")
    except Exception:
        out["sample"] = None
    out.pop("sample_json", None)
    out["body_type"] = out.get("body_type") or "json"
    return out


def list_apis():
    return [_api_out(r) for r in _rows(f"SELECT {API_COLUMNS} FROM apis ORDER BY updated_at DESC")]


def get_api(api_id):
    return _api_out(_row(f"SELECT {API_COLUMNS} FROM apis WHERE id=?", (str(api_id or ""),)))


def save_api(cfg):
    cfg = cfg or {}
    api_id = str(cfg.get("id") or "").strip() or new_id("api")
    old = get_api(api_id) or {}
    name = str(cfg.get("name") or "").strip() or old.get("name") or "未命名接口"
    sample = cfg.get("sample", old.get("sample"))
    sample_at = cfg.get("sample_at", old.get("sample_at") or "")
    _exec("INSERT OR REPLACE INTO apis(id, name, method, url, query_json, headers_json, body_json, "
          "body_raw, body_type, vars_json, params_json, timeout, cache_ttl, extract_json, sample_json, "
          "sample_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
          (api_id, name,
           str(cfg.get("method") or old.get("method") or "GET").upper(),
           str(cfg.get("url") or old.get("url") or ""),
           json.dumps(cfg.get("query", old.get("query")) or {}, ensure_ascii=False),
           json.dumps(cfg.get("headers", old.get("headers")) or {}, ensure_ascii=False),
           json.dumps(cfg.get("body", old.get("body")) or {}, ensure_ascii=False),
           str(cfg.get("body_raw", old.get("body_raw")) or ""),
           str(cfg.get("body_type") or old.get("body_type") or "json"),
           json.dumps(cfg.get("vars", old.get("vars")) or {}, ensure_ascii=False),
           json.dumps(cfg.get("params", old.get("params")) or [], ensure_ascii=False),
           float(cfg.get("timeout") or old.get("timeout") or 4),
           int(cfg.get("cache_ttl", old.get("cache_ttl")) or 0),
           json.dumps(cfg.get("extract_map", old.get("extract_map")) or {}, ensure_ascii=False),
           json.dumps(sample, ensure_ascii=False) if sample is not None else "",
           str(sample_at or ""),
           now_str()))
    return api_id


def delete_api(api_id):
    _exec("DELETE FROM apis WHERE id=?", (str(api_id or ""),))


_DICT_CACHE = {}
_DICT_TTL = 60

# 用户输入常带这些尾巴（"杭州市"、"杭州区"），匹配时先剥掉再试
_NAME_SUFFIX = ("市辖区", "地区", "自治州", "自治县", "市", "区", "县", "省", "镇", "乡", "旗", "盟", "州")


def invalidate_dicts(name=None):
    if name is None:
        _DICT_CACHE.clear()
    else:
        _DICT_CACHE.pop(str(name), None)


def list_dicts():
    return _rows(
        "SELECT d.name, d.note, d.updated_at, "
        "(SELECT COUNT(*) FROM dict_items i WHERE i.dict_name=d.name) AS n "
        "FROM dicts d ORDER BY d.name"
    )


def dict_exists(name):
    return _row("SELECT 1 AS x FROM dicts WHERE name=?", (str(name or "").strip(),)) is not None


def create_dict(name, note=""):
    name = str(name or "").strip()
    if not name:
        return None
    _exec(
        "INSERT INTO dicts(name, note, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at",
        (name, str(note or ""), now_str()),
    )
    invalidate_dicts(name)
    return {"name": name, "note": str(note or "")}


def delete_dict(name):
    name = str(name or "").strip()
    _exec("DELETE FROM dict_items WHERE dict_name=?", (name,))
    _exec("DELETE FROM dicts WHERE name=?", (name,))
    invalidate_dicts(name)
    return True


def get_dict(name, use_cache=True):
    """返回 {键: 值}；表不存在返回 None（和「表存在但没内容」区分开）。"""
    name = str(name or "").strip()
    if not dict_exists(name):
        return None
    if use_cache:
        hit = _DICT_CACHE.get(name)
        if hit and hit[0] > time.time():
            return hit[1]
    table = {r["k"]: r["v"] for r in _rows(
        "SELECT k, v FROM dict_items WHERE dict_name=? ORDER BY rowid", (name,))}
    _DICT_CACHE[name] = (time.time() + _DICT_TTL, table)
    return table


def put_dict_items(name, items, replace=False):
    """items 可以是 [{k,v}] 或 {k: v}；replace=True 时整表覆盖。"""
    name = str(name or "").strip()
    if not name:
        return 0
    if not dict_exists(name):
        create_dict(name)
    pairs = []
    if isinstance(items, dict):
        pairs = [(str(k), str(v)) for k, v in items.items()]
    else:
        for it in items or []:
            if not isinstance(it, dict):
                continue
            k = str(it.get("k") or "").strip()
            if not k:
                continue
            pairs.append((k, str(it.get("v") or "")))
    conn = connect()
    if replace:
        conn.execute("DELETE FROM dict_items WHERE dict_name=?", (name,))
    for k, v in pairs:
        conn.execute(
            "INSERT INTO dict_items(dict_name, k, v) VALUES(?,?,?) "
            "ON CONFLICT(dict_name, k) DO UPDATE SET v=excluded.v",
            (name, k, v),
        )
    conn.execute("UPDATE dicts SET updated_at=? WHERE name=?", (now_str(), name))
    conn.commit()
    invalidate_dicts(name)
    return len(pairs)


def _strip_suffix(text):
    out = str(text or "").strip()
    for suf in _NAME_SUFFIX:
        if len(out) > len(suf) and out.endswith(suf):
            out = out[: -len(suf)]
            break
    return out


def dict_get(name, key):
    """按名字取值：精确 → 去尾部（市/区/县…）→ 表键出现在输入里（取最长键）。"""
    table = get_dict(name)
    if table is None:
        return None  # 表不存在，交给调用方保留原文，方便查错
    raw = str(key or "").strip()
    if not raw:
        return ""
    if raw in table:
        return table[raw]
    stripped = _strip_suffix(raw)
    if stripped and stripped in table:
        return table[stripped]
    hits = [k for k in table if k and k in raw]
    if hits:
        return table[max(hits, key=len)]
    hits = [k for k in table if k and stripped and stripped in k]
    if hits:
        return table[min(hits, key=len)]
    return ""
