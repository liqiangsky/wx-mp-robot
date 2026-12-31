"""会话状态：按 openid 存一条栈，栈帧自带变量与分页进度。

栈顶 = 用户当前所在的那一屏。返回 = pop，菜单 = reset。
只存内存，进程重启后用户重发一次即可（按既定设计不落盘）。
"""
import threading
import time

from . import config

_sessions = {}
_locks = {}
_guard = threading.RLock()


# ---------------------------------------------------------------- 每用户锁

def lock_for(openid):
    """同一用户串行处理，避免连发两条消息导致翻两页。"""
    with _guard:
        lk = _locks.get(openid)
        if lk is None:
            lk = threading.RLock()
            _locks[openid] = lk
        return lk


# ---------------------------------------------------------------- 生命周期

def new(openid, node, extra_vars=None):
    return {
        "openid": openid,
        "stack": [{"node": node, "vars": dict(extra_vars or {}), "pg": {}}],
        "ts": time.time(),
    }


def get(openid):
    with _guard:
        st = _sessions.get(openid)
        if not st:
            return None
        if st["ts"] + config.SESSION_TTL < time.time():
            _sessions.pop(openid, None)
            _locks.pop(openid, None)
            return None
        return st


def put(state):
    state["ts"] = time.time()
    with _guard:
        _sessions[state["openid"]] = state
        if len(_sessions) > 500:
            _prune()


def drop(openid):
    with _guard:
        _sessions.pop(openid, None)


def count():
    with _guard:
        _prune()
        return len(_sessions)


def snapshot():
    """调试用：当前所有会话的简要信息。"""
    with _guard:
        now = time.time()
        out = []
        for oid, st in list(_sessions.items()):
            if st["ts"] + config.SESSION_TTL < now:
                continue
            top = st["stack"][-1]
            out.append({
                "openid": oid[-8:] if len(oid) > 8 else oid,
                "node": top.get("node"),
                "depth": len(st["stack"]),
                "path": [f.get("node") for f in st["stack"]],
                "idle": int(now - st["ts"]),
            })
        return out


def clear_all():
    with _guard:
        n = len(_sessions)
        _sessions.clear()
        _locks.clear()
        return n


def _prune():
    now = time.time()
    for oid in [o for o, st in _sessions.items() if st["ts"] + config.SESSION_TTL < now]:
        _sessions.pop(oid, None)
        _locks.pop(oid, None)


# ---------------------------------------------------------------- 栈操作

def top(state):
    return state["stack"][-1]


def depth(state):
    return len(state["stack"])


def push(state, node, extra_vars=None):
    """下钻一层；子帧继承父帧变量，再叠加本次新增的。"""
    if len(state["stack"]) >= config.MAX_STACK:
        return False
    parent_vars = dict(top(state).get("vars") or {})
    parent_vars.update(extra_vars or {})
    state["stack"].append({"node": node, "vars": parent_vars, "pg": {}})
    state["ts"] = time.time()
    return True


def pop(state):
    """返回上一层；返回 False 表示已经没有上一层了。"""
    if len(state["stack"]) <= 1:
        return False
    state["stack"].pop()
    state["ts"] = time.time()
    return True


def reset(state, node="root", extra_vars=None):
    state["stack"] = [{"node": node, "vars": dict(extra_vars or {}), "pg": {}}]
    state["ts"] = time.time()


def set_vars(state, **kwargs):
    top(state)["vars"].update(kwargs)


def vars_of(state):
    return dict(top(state).get("vars") or {})
