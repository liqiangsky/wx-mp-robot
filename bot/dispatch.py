"""消息裁决：命令层 → 会话层 → 关键词层 → 兜底。

命令层优先级最高（菜单/帮助/返回/退出），这样它们永远不会被关键词规则吃掉。
会话层只在节点声明 sticky 时拦截输入，其余情况下不认识就交回关键词层。
"""
import re

from . import config, render, runners, session
from .store import all_nodes
import time

COMMANDS = {
    "menu": ("菜单", "主菜单", "menu", "首页"),
    "help": ("帮助", "help", "?", "？"),
    "back": ("返回", "上一级", "上一层", "back", "0"),
    "exit": ("退出", "结束", "exit", "取消"),
}
MAX_INPUT_CHARS = 500


def parse_command(text):
    t = re.sub(r"\s+", "", str(text or "")).lower()
    for name, words in COMMANDS.items():
        if t in words:
            return name
    return None


# ---------------------------------------------------------------- 关键词

def _match_rule(rule, text, mode):
    keywords = [str(k) for k in (rule.get("keywords") or []) if str(k).strip()]
    if not keywords:
        return None
    for kw in keywords:
        if mode == "exact":
            if text == kw:
                return [], None
        elif mode == "regex":
            try:
                m = re.search(kw, text)
            except re.error:
                continue
            if m:
                groups = [m.group(0)] + [g or "" for g in m.groups()]
                return groups, m
        elif mode == "contains":
            if kw and kw in text:
                return [], None
    return None


def find_rule(store, text):
    """精确 → 正则 → 包含，三层依次。返回 (rule, groups)。"""
    rules = [r for r in (store.get("rules") or []) if r.get("enabled", True)]
    for mode in ("exact", "regex", "contains"):
        for rule in rules:
            if (rule.get("match") or "exact") != mode:
                continue
            hit = _match_rule(rule, text, mode)
            if hit:
                return rule, hit[0]
    return None, []


# ---------------------------------------------------------------- 主入口

def handle_message(store, features, openid, text):
    """返回 {"text": ...} / {"news": [...]} / None(静默)。"""
    settings = store.get("settings") or {}
    nodes = all_nodes(features)
    eng = {"nodes": nodes, "features": features, "settings": settings}
    raw = str(text or "").strip()

    if not raw:
        return {"text": settings.get("stuck") or config.DEFAULT_SETTINGS["stuck"]}
    if len(raw) > MAX_INPUT_CHARS:
        return {"text": settings.get("unknown") or config.DEFAULT_SETTINGS["unknown"]}

    with session.lock_for(openid):
        cmd = parse_command(raw)
        if cmd:
            outcome = _run_command(cmd, openid, eng, settings, features)
            if outcome is not None:
                return outcome

        state = session.get(openid)
        if state:
            node = nodes.get(session.top(state).get("node"))
            runner = runners.RUNNERS.get((node or {}).get("type") or "")
            if node and runner:
                result = runner(state, node, raw, eng)
                if result is not None:
                    session.put(state)
                    return _finalize(result)
                # 主菜单当作浮层：认不出的输入继续交给关键词层，免得挡住老规则
                soft_root = node.get("type") == "menu" and session.depth(state) == 1
                if runners.is_sticky(node) and not soft_root:
                    return {"text": settings.get("stuck") or config.DEFAULT_SETTINGS["stuck"]}
            else:
                session.drop(openid)

        rule, groups = find_rule(store, raw)
        if rule:
            return _finalize(_run_rule(rule, groups, openid, raw, eng))
        return {"text": settings.get("unknown") or config.DEFAULT_SETTINGS["unknown"]}


def _finalize(result):
    if not result:
        return None
    if result.get("news"):
        return {"news": result["news"]}
    text = result.get("text") or ""
    return {"text": render.clamp_bytes(text)} if text else None


def _run_command(cmd, openid, eng, settings, features):
    if cmd == "help":
        return {"text": settings.get("help") or config.DEFAULT_HELP}

    if cmd == "menu":
        state = session.get(openid)
        if not isinstance(features.get("root"), dict):
            return {"text": "还没配置主菜单。可以直接发关键词试试。"}
        if state:
            session.reset(state, "root")
        else:
            state = session.new(openid, "root")
            session.put(state)
        session.put(state)
        return {"text": runners.enter(state, eng)}

    if cmd == "back":
        state = session.get(openid)
        if not state:
            return None          # 没有会话时「0」可以当普通关键词用
        if session.pop(state):
            session.put(state)
            return {"text": runners.enter(state, eng)}
        session.drop(openid)
        return {"text": "已退出功能。回复「菜单」查看功能。"}

    if cmd == "exit":
        if not session.get(openid):
            return None
        session.drop(openid)
        return {"text": "已退出功能。回复「菜单」查看功能。"}

    return None


def _run_rule(rule, groups, openid, text, eng):
    if (rule.get("action") or "text") == "goto":
        target = rule.get("target") or ""
        if target not in eng["nodes"]:
            return {"text": f"关键词规则指向的节点 {target or '（空）'} 不存在，请检查后台配置。"}
        base_ctx = {"groups": groups, "keyword": text, "vars": {}, "data": None,
                    "page": 1, "pages": 1, "total": 0, "index": 1}
        extra = {}
        for key, tpl in (rule.get("vars") or {}).items():
            extra[str(key)] = render.render(tpl, base_ctx)

        # 关键词跳转：已有会话时叠一层，这样「返回」能退回原来的位置；
        # 没有会话时才新建。跳转节点的变量以本次规则为准，不继承旧变量。
        cur = session.get(openid)
        if cur and cur.get("stack"):
            if session.top(cur).get("node") == target:
                # 已在这个节点上：换一张新帧，避免旧数据残留
                cur["stack"][-1] = {"node": target, "vars": dict(extra), "pg": {}}
                state = cur
                state["ts"] = time.time()
            elif session.push(cur, target, extra):
                session.top(cur)["vars"] = dict(extra)
                state = cur
            else:
                state = session.new(openid, target, extra)
        else:
            state = session.new(openid, target, extra)
        session.put(state)
        return {"text": runners.enter(state, eng)}

    if isinstance(rule.get("news"), list) and rule["news"]:
        return {"news": rule["news"][:8]}
    ctx = {"groups": groups, "keyword": text, "vars": {}, "data": None,
           "page": 1, "pages": 1, "total": 0, "index": 1}
    return {"text": render.render(rule.get("reply") or "", ctx)}


# ---------------------------------------------------------------- 事件

def handle_event(store, features, openid, event):
    settings = store.get("settings") or {}
    name = (event or "").lower()
    if name in ("subscribe", "unsubscribe"):
        session.drop(openid)
        if name == "subscribe":
            welcome = settings.get("welcome")
            return {"text": welcome} if welcome else None
        return None
    return {"text": settings.get("help") or config.DEFAULT_HELP}
