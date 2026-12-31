"""模板渲染：{vars.x} {data.a.b[0].c} {page} {pages} {total} {keyword} {1}..{n}"""
import json
import re

from . import config

_BRACE = re.compile(r"\{([^{}]+)\}")
_SEG = re.compile(r"^([^\[\]]*)((?:\[\d+\])*)$")


def get_path(root, path):
    """按 a.b[0].c 取值，取不到返回 None。"""
    if root is None or not path:
        return None
    cur = root
    for seg in str(path).split("."):
        if seg == "":
            continue
        m = _SEG.match(seg)
        if not m:
            return None
        key, idxs = m.group(1), m.group(2)
        if key:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(key)
        for raw in re.findall(r"\[(\d+)\]", idxs):
            i = int(raw)
            if not isinstance(cur, list) or i >= len(cur) or i < 0:
                return None
            cur = cur[i]
        if cur is None:
            return None
    return cur


def tpl_value(expr, ctx):
    expr = (expr or "").strip()
    if not expr:
        return ""
    if expr.isdigit():
        # {0}=整个匹配，{1}=第一个捕获组，以此类推
        groups = ctx.get("groups") or []
        i = int(expr)
        return groups[i] if 0 <= i < len(groups) else ""
    if expr == "keyword":
        return ctx.get("keyword") or ""
    if expr in ("page", "pages", "total", "index"):
        return ctx.get(expr, "")
    value = get_path(ctx, expr)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else value


def render(tpl, ctx):
    if tpl is None:
        return ""
    return _BRACE.sub(lambda m: str(tpl_value(m.group(1), ctx)), str(tpl))


def build_ctx(state, node=None, extra=None):
    """拼模板上下文：data / vars / page / pages / total / keyword / groups / index。"""
    frame = state["stack"][-1] if state.get("stack") else {}
    pg = frame.get("pg") or {}
    ctx = {
        "data": None,
        "vars": dict(frame.get("vars") or {}),
        "page": int(pg.get("page") or 1),
        "pages": int(pg.get("pages") or 1),
        "total": int(pg.get("total") or 0),
        "keyword": "",
        "groups": [],
        "index": 1,
    }
    if node:
        ctx["node"] = node.get("id") or ""
        ctx["title"] = node.get("title") or ""
    if extra:
        ctx.update(extra)
    return ctx


def clamp_bytes(text, limit=None):
    """按字节截断（微信上限 2048，中文 1 字 3 字节）。截断后总长也不超限。"""
    limit = limit or config.MAX_TEXT_BYTES
    s = str(text or "")
    raw = s.encode("utf-8")
    if len(raw) <= limit:
        return s
    suffix = "\n……（内容过长，已截断）"
    budget = max(0, limit - len(suffix.encode("utf-8")))
    return raw[:budget].decode("utf-8", "ignore") + suffix


def join_blocks(*blocks):
    return "\n".join(b for b in blocks if b and str(b).strip())


def page_footer(tpl, ctx):
    return render(tpl or "第 {page}/{pages} 页", ctx)
