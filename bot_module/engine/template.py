"""模板渲染与安全取值。

模板占位（双花括号是文档规范，单花括号兼容随手写）：
  {{user.id}}     当前用户标识
  {{msg.text}}    本轮用户原文
  {{vars.xxx}}    流程变量
  {{settings.xxx}} 全局设置
  {{now}}         当前时间
  {{data.a.b}}    本轮 http 节点取到的数据（只在同一步内可用）
  {{dict.城市[vars.city]}}
                  查后台维护的对照表：表名 城市，键取 vars.city 的值。
                  不写方括号时默认用本轮用户原文（{{dict.城市}}）。
                  表不存在＝占位原样保留（配错表名好排查）；表在但没这个键＝空串。

条件求值只走白名单操作符，不做任何 eval。
"""
import json
import re
import time

from ..db import models as db

_IDENT = r"[A-Za-z_\u4e00-\u9fa5][\w.\-]*"
PLACEHOLDER = re.compile(
    r"\{\{\s*(" + _IDENT + r"(?:\s*\[[^\[\]{}]*\])?)\s*\}\}"
    r"|\{\s*(" + _IDENT + r"(?:\s*\[[^\[\]{}]*\])?)\s*\}"
)
_DICT_EXPR = re.compile(r"^dict\.([^\[\]]+?)\s*(?:\[\s*([^\[\]{}]+)\s*\])?$")
_IS_IDENT = re.compile(r"^" + _IDENT + r"$")

OPS = (
    "==", "!=", ">=", "<=", ">", "<",
    "contains", "not_contains", "regex",
    "empty", "not_empty", "in",
)

_MISSING = object()


def get_path(data, path, default=""):
    """按 a.b.0.c 取值；缺失返回 default。"""
    if not path:
        return default
    cur = data
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(cur, dict):
            if part not in cur:
                return default
            cur = cur[part]
        elif isinstance(cur, (list, tuple)):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return cur if cur is not None else default


def _lookup(key, ctx):
    scope, _, rest = key.partition(".")
    if key == "now":
        return time.strftime("%Y-%m-%d %H:%M:%S")
    if scope == "dict":
        return _lookup_dict(rest, ctx)
    if scope == "user":
        return get_path(ctx.get("user") or {}, rest, _MISSING)
    if scope == "msg":
        return get_path(ctx.get("msg") or {}, rest, _MISSING)
    if scope == "vars":
        return get_path(ctx.get("vars") or {}, rest, _MISSING)
    if scope == "settings":
        return get_path(ctx.get("settings") or {}, rest, _MISSING)
    if scope == "data":
        return get_path(ctx.get("data") or {}, rest, _MISSING)
    # 裸写 foo / 1 → 先找 vars，再找一个层级的页面上下文
    for holder in ("vars", "data", "msg", "user"):
        found = get_path(ctx.get(holder) or {}, key, _MISSING)
        if found is not _MISSING:
            return found
    return _MISSING


def _dict_key_value(expr, ctx):
    """方括号里那一段：标识符就按变量取，否则当字面量 / 模板串。"""
    expr = str(expr or "").strip()
    if not expr:
        return str(get_path(ctx.get("msg") or {}, "text", "") or "").strip()
    if _IS_IDENT.match(expr):
        val = _lookup(expr, ctx)
        if val is not _MISSING and not isinstance(val, (dict, list)):
            return str(val).strip()
    if "{" in expr:
        return str(render(expr, ctx)).strip()
    return expr


def _lookup_dict(rest, ctx):
    m = _DICT_EXPR.match("dict." + str(rest))
    if not m:
        return _MISSING
    name = (m.group(1) or "").strip()
    if not name or not db.dict_exists(name):
        return _MISSING  # 表不存在：原样留着，一眼看出写错了哪个表名
    value = db.dict_get(name, _dict_key_value(m.group(2), ctx))
    return "" if value is None else value


def render(template, ctx):
    """渲染模板；缺失的占位保持原样，方便排查写错的变量名。"""
    if template is None:
        return ""
    text = str(template)

    def repl(m):
        key = m.group(1) or m.group(2)
        val = _lookup(key, ctx)
        if val is _MISSING:
            return m.group(0)
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)
        return str(val)

    return PLACEHOLDER.sub(repl, text)


def has_placeholder(template):
    return bool(PLACEHOLDER.search(str(template or "")))


def _as_number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def evaluate(op, left, right):
    """白名单比较：返回 True/False，不支持的操作符直接 False。"""
    op = (op or "==").strip()
    if op not in OPS:
        return False
    lhs = "" if left is None else left
    rhs = "" if right is None else right
    if op == "empty":
        return str(lhs).strip() == ""
    if op == "not_empty":
        return str(lhs).strip() != ""
    if op == "==":
        return str(lhs).strip() == str(rhs).strip()
    if op == "!=":
        return str(lhs).strip() != str(rhs).strip()
    if op in (">", "<", ">=", "<="):
        a, b = _as_number(lhs), _as_number(rhs)
        if a is None or b is None:
            # 不是数字就退回字符串比较，保证条件不会静默失效
            a, b = str(lhs), str(rhs)
        return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
    if op == "contains":
        return str(rhs) in str(lhs)
    if op == "not_contains":
        return str(rhs) not in str(lhs)
    if op == "in":
        options = rhs if isinstance(rhs, (list, tuple)) else [x.strip() for x in str(rhs).split("|") if x.strip()]
        return str(lhs).strip() in [str(x).strip() for x in options]
    if op == "regex":
        try:
            return re.search(str(rhs), str(lhs)) is not None
        except re.error:
            return False
    return False
