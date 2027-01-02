"""节点执行器 + 节点模式表（NODE_SCHEMAS）。

文档第 3 节的 6 种原子节点：trigger / ask / condition / http / reply / end。
另加两种「列表类」扩展节点，用来干菜单下钻和分页查询这两件高频事实
（文档把它们写成 reply + condition 的组合，但每加一个业务都要连一堆节点，
这里收成一个节点，配置上仍然只填字段、不写代码）：
  menu  一屏菜单，回复序号进下一屏
  list  接口取数 + 分页（本地切片或带页码问接口）
"""
import json
import time
from urllib.parse import quote

from .. import config
from . import fetch, template

DEFAULT_LIST_FOOTER = "第 {page}/{pages} 页｜回复数字翻页"
DEFAULT_MENU_FOOTER = "回复序号进入"

# ---------------------------------------------------------------- 节点模式

NODE_SCHEMAS = {
    "trigger": {
        "label": "开始",
        "desc": "用户发这些话就进这条流程，一行一个",
        "waits": False,
        "fields": [
            {"key": "keywords", "label": "关键词（一行一个）", "type": "textarea",
             "hint": "一行一个词，发哪个都能进这条流程；同一件事的不同说法多写几行"},
            {"key": "match_type", "label": "怎么算命中", "type": "select", "adv": True,
             "options": [["exact", "整句一样"], ["contains", "话里带上就算"], ["regex", "正则表达式"], ["any", "其他话都算（兜底）"]]},
        ],
    },
    "ask": {
        "label": "问一句",
        "desc": "问用户一句话，答案存成变量",
        "waits": True,
        "fields": [
            {"key": "prompt", "label": "要问什么", "type": "textarea",
             "hint": "留空就不问，只停下来等用户说下一句（适合接在回复后面做连续查询）"},
            {"key": "save_to", "label": "存成变量名", "type": "text", "hint": "英文，后面用 {{vars.名字}} 引用"},
            {"key": "validate_regex", "label": "格式校验（可选）", "type": "text", "hint": "例如 ^1\\d{10}$", "adv": True},
            {"key": "enum", "label": "只允许这些值（可选）", "type": "text", "hint": "用 | 分隔，例如 是|否", "adv": True},
            {"key": "retry_prompt", "label": "填错时说什么（可选）", "type": "textarea", "adv": True},
            {"key": "max_retry", "label": "最多重试次数", "type": "number", "default": 3, "adv": True},
        ],
    },
    "condition": {
        "label": "条件",
        "desc": "按条件走不同分支",
        "waits": False,
        "fields": [
            {"key": "rules", "label": "分支规则", "type": "rules",
             "hint": "从上往下判断，命中第一条就走它"},
            {"key": "default_next", "label": "都不命中时去", "type": "node"},
        ],
    },
    "http": {
        "label": "取数据",
        "desc": "挑一个接口，把要用的字段存成变量",
        "waits": False,
        "fields": [
            {"key": "api_id", "label": "用哪个接口", "type": "api",
             "hint": "接口在左侧「接口」页里统一维护，改一次这里全都跟着变"},
            {"key": "param_values", "label": "这个接口要的变量", "type": "apivars",
             "hint": "接口里声明了需要哪些变量；这里给每个变量一个值，例如 {{vars.city}} 或直接写死"},
            {"key": "extract_map", "label": "这个节点要用的字段", "type": "kv",
             "hint": "左边变量名，右边返回里的路径，例如 data.total；留空就用接口里配好的默认字段"},
            {"key": "method", "label": "请求方法（临时改）", "type": "select", "adv": True,
             "options": [["GET", "GET"], ["POST", "POST"]]},
            {"key": "url", "label": "地址（临时改，留空用接口里的）", "type": "text", "adv": True,
             "hint": "可以用 {{vars.x}} 占位"},
            {"key": "query", "label": "查询参数（一行一个，临时改）", "type": "kv", "adv": True,
             "hint": "拼到地址后面，例如 city=大同；值里也能用 {{vars.x}}"},
            {"key": "headers", "label": "请求头（一行一个，临时改）", "type": "kv", "adv": True,
             "hint": "例如 User-Agent=xxx、Authorization=Bearer {{vars.token}}"},
            {"key": "body", "label": "POST 参数（一行一个，临时改）", "type": "kv", "adv": True,
             "hint": "按 JSON 发出去；GET 不用填"},
            {"key": "body_raw", "label": "原始 JSON（可选，填了就不用上面的参数）", "type": "json", "adv": True},
            {"key": "timeout", "label": "超时（秒）", "type": "number", "default": 3, "adv": True},
            {"key": "cache_ttl", "label": "结果缓存（秒，0 不缓存）", "type": "number", "default": 0,
             "hint": "同一地址在这么多秒内复用上次结果，省时间也防接口抖动", "adv": True},
        ],
    },
    "reply": {
        "label": "回复",
        "desc": "发一段话，发完就走，不等用户回",
        "waits": False,
        "fields": [
            {"key": "template", "label": "回复内容", "type": "textarea",
             "hint": "支持 {{vars.x}}、{{msg.text}}、{{user.id}}"},
        ],
    },
    "end": {
        "label": "结束",
        "desc": "收尾，清空这次对话",
        "waits": False,
        "fields": [
            {"key": "clear_vars", "label": "清空变量", "type": "switch", "default": True},
            {"key": "template", "label": "结束时说一句（可选）", "type": "textarea", "adv": True},
        ],
    },
    "menu": {
        "label": "菜单",
        "desc": "发带序号的清单，并停下来等用户回数字",
        "waits": True,
        "fields": [
            {"key": "title", "label": "这一屏的标题（可选）", "type": "text"},
            {"key": "items", "label": "菜单项", "type": "items"},
            {"key": "footer", "label": "底部提示（可选）", "type": "text", "default": "回复序号进入", "adv": True},
        ],
    },
    "list": {
        "label": "列表",
        "desc": "挑一个接口取数，一页一页给用户；也可以勾「一次全发」当循环渲染用",
        "waits": True,
        "fields": [
            {"key": "api_id", "label": "用哪个接口", "type": "api",
             "hint": "接口在左侧「接口」页里统一维护；地址留空就用接口里的"},
            {"key": "param_values", "label": "这个接口要的变量", "type": "apivars",
             "hint": "接口里声明了需要哪些变量；这里给每个变量一个值，例如 {{vars.city}} 或直接写死"},
            {"key": "list_path", "label": "列表在返回里的路径", "type": "text", "default": "items",
             "hint": "例如 items / data.rows，根数组填 $"},
            {"key": "item_template", "label": "每条怎么显示", "type": "textarea",
             "default": "{index}. {data.title}", "hint": "用 {index}、{data.字段} 拼"},
            {"key": "sub_path", "label": "每条里还有个数组的话（可选）", "type": "text",
             "hint": "例如 sources；填了就会在每条里再循环一遍内层数组"},
            {"key": "sub_template", "label": "内层每项怎么显示（可选）", "type": "text",
             "hint": "用 {data.字段} 指内层那一项，例如 {data.name}:{data.url}"},
            {"key": "sub_join", "label": "内层之间用什么隔开（可选）", "type": "text", "default": " / "},
            {"key": "no_pager", "label": "一次全发，不分页", "type": "switch", "default": False,
             "hint": "勾上就把取到的条目一口气全发出来，发完直接走下一跳、不等用户回数字；条数上限见「每页几条」"},
            {"key": "size", "label": "每页几条", "type": "number", "default": 10},
            {"key": "page_param", "label": "带页码问接口（可选）", "type": "text",
             "hint": "填页码参数名（如 page），留空＝一次取回、本地翻页", "adv": True},
            {"key": "pages_path", "label": "总页数字段（可选）", "type": "text", "default": "pages", "adv": True},
            {"key": "total_path", "label": "总条数字段（可选）", "type": "text", "default": "total", "adv": True},
            {"key": "url", "label": "地址（临时改，留空用接口里的）", "type": "text", "adv": True,
             "hint": "可以用 {{vars.x}} 占位；带页码问接口时用 {{page}}"},
            {"key": "method", "label": "请求方法（临时改）", "type": "select", "adv": True,
             "options": [["GET", "GET"], ["POST", "POST"]]},
            {"key": "query", "label": "查询参数（一行一个，临时改）", "type": "kv", "adv": True,
             "hint": "拼到地址后面，例如 cat=novel；值里也能用 {{vars.x}}"},
            {"key": "headers", "label": "请求头（一行一个，临时改）", "type": "kv", "adv": True},
            {"key": "body", "label": "POST 参数（一行一个，临时改）", "type": "kv", "adv": True,
             "hint": "按 JSON 发出去；GET 不用填"},
            {"key": "body_raw", "label": "原始 JSON（可选，填了就不用上面的参数）", "type": "json", "adv": True},
            {"key": "header", "label": "页头（可选）", "type": "text", "adv": True},
            {"key": "footer", "label": "页脚（可选）", "type": "textarea", "default": "第 {page}/{pages} 页｜回复数字翻页"},
            {"key": "timeout", "label": "超时（秒）", "type": "number", "default": 3, "adv": True},
        ],
    },
}

WAIT_TYPES = tuple(t for t, s in NODE_SCHEMAS.items() if s["waits"])


def resolve_api_cfg(cfg):
    """节点选了「接口」就把接口库里的定义拿过来用。

    节点自己填的地址/参数优先（老数据、临时覆盖都靠这个），
    没填的才用接口里的，这样「接口」改一次，所有引用它的节点都跟着变。
    """
    cfg = dict(cfg or {})
    api_id = str(cfg.get("api_id") or "").strip()
    if not api_id:
        return cfg
    from ..db import models as db
    api = db.get_api(api_id)
    if not api:
        return cfg
    merged = dict(api)
    for key in ("method", "query", "headers", "body", "body_raw", "body_type", "timeout",
                "cache_ttl", "extract_map", "param_values"):
        if cfg.get(key):
            merged[key] = cfg[key]
    if str(cfg.get("url") or "").strip():
        merged["url"] = cfg["url"]
    return merged


def with_api_params(cfg, ctx):
    """接口自己声明的变量（{{city}} 这种裸名字）：把节点给的值补进 vars 再渲染。

    节点没给就用接口里填的测试值，这样节点也可以什么都不配，直接用接口的默认。
    只影响这一次渲染，不改会话里真正的 vars。
    """
    defs = cfg.get("params") or []
    given = cfg.get("param_values") or {}
    if not defs and not given:
        return ctx
    vars2 = dict(ctx.get("vars") or {})
    for d in defs:
        if not isinstance(d, dict):
            continue
        name = str(d.get("name") or "").strip()
        if not name:
            continue
        raw = given.get(name)
        if raw is None or str(raw).strip() == "":
            raw = d.get("default") or ""
        raw = str(raw)
        vars2[name] = template.render(raw, ctx) if "{" in raw else raw
    for name, raw in (given or {}).items():
        name = str(name or "").strip()
        if name and name not in vars2:
            raw = "" if raw is None else str(raw)
            vars2[name] = template.render(raw, ctx) if "{" in raw else raw
    out = dict(ctx)
    out["vars"] = vars2
    return out


def build_request(cfg, ctx, page=None, page_param=""):
    """把「一行一个」的查询参数 / 请求头 / POST 参数拼成真正的请求。

    返回 (url, method, headers, body)；后台「试接口」也走这里，保证预览和真跑一致。
    """
    cfg = resolve_api_cfg(cfg)
    ctx = with_api_params(cfg, ctx)
    raw_url = str(cfg.get("url") or "")
    if page is not None and page_param and ("{{page}}" in raw_url or "{page}" in raw_url):
        raw_url = raw_url.replace("{{page}}", str(page)).replace("{page}", str(page))
    url = template.render(raw_url, ctx)

    query = dict(cfg.get("query") or {})
    if page is not None and page_param and page_param not in query \
            and "{{page}}" not in str(cfg.get("url") or "") and "{page}" not in str(cfg.get("url") or ""):
        query[page_param] = str(page)
    pairs = []
    for k, v in query.items():
        key = str(k or "").strip()
        if not key:
            continue
        val = template.render("" if v is None else str(v), ctx)
        pairs.append(f"{quote(key, safe='')}={quote(val, safe='')}")
    if pairs:
        if url.endswith("?") or url.endswith("&"):
            sep = ""
        elif "?" in url:
            sep = "&"
        else:
            sep = "?"
        url += sep + "&".join(pairs)

    headers = {}
    for k, v in (cfg.get("headers") or {}).items():
        key = str(k or "").strip()
        if key:
            headers[template.render(key, ctx)] = template.render("" if v is None else str(v), ctx)

    method = str(cfg.get("method") or "GET").upper()
    body = None
    raw = cfg.get("body_raw")
    if isinstance(raw, str) and raw.strip():
        body = template.render(raw, ctx)
        try:
            body = json.loads(body)
        except Exception:
            pass
    elif isinstance(cfg.get("body"), dict) and cfg["body"]:
        body = json.loads(template.render(
            json.dumps(cfg["body"], ensure_ascii=False), ctx) or "{}")
    elif isinstance(cfg.get("body"), str) and cfg["body"].strip():
        body = template.render(cfg["body"], ctx)   # 老数据：body 存的是 JSON 字符串
        try:
            body = json.loads(body)
        except Exception:
            pass
    if method == "GET":
        body = None
    elif str(cfg.get("body_type") or "json").lower() == "form" and isinstance(body, dict):
        # 按表单提交：a=1&b=2，微信生态里不少接口只认这个
        pairs = []
        for k, v in body.items():
            key = str(k or "").strip()
            if key:
                pairs.append(f"{quote(key, safe='')}={quote('' if v is None else str(v), safe='')}")
        body = "&".join(pairs)
    return url, method, headers, body

_ITEM_CACHE = {}
_ITEM_TTL = 300


def item_cache_get(user_id, node_id, version=""):
    key = (user_id, node_id, version)
    hit = _ITEM_CACHE.get(key)
    if hit and hit[0] > time.time():
        return hit[1]
    return None


def item_cache_put(user_id, node_id, version, items):
    _ITEM_CACHE[(user_id, node_id, version)] = (time.time() + _ITEM_TTL, items)
    if len(_ITEM_CACHE) > 500:
        for k in [k for k, v in _ITEM_CACHE.items() if v[0] < time.time()]:
            _ITEM_CACHE.pop(k, None)


def item_cache_clear(user_id=None):
    for k in list(_ITEM_CACHE):
        if user_id is None or k[0] == user_id:
            _ITEM_CACHE.pop(k, None)


# ---------------------------------------------------------------- 工具

def node_type(node):
    return (node or {}).get("type") or "reply"


def outputs(node):
    return (node or {}).get("outputs") or {}


def next_of(node, key="next"):
    target = outputs(node).get(key)
    if not target or target in ("none", "", None):
        return None
    if target == "back":
        return "back"
    return target


def as_list(value, path):
    """按路径取数组；取不到就返回空列表。"""
    if path in ("", None, "$", "."):
        return value if isinstance(value, list) else []
    got = template.get_path(value, path, None)
    return got if isinstance(got, list) else []


def _render_row(cfg, scoped, row, index):
    """列表里的一条：先渲染内层数组（如果配了），再套外层模板。"""
    ctx = dict(scoped)
    ctx["data"] = row
    ctx["index"] = index
    ctx["vars"] = dict(scoped.get("vars") or {}, index=index)
    item_tpl = cfg.get("item_template") or "{index}. {data.title}"

    sub_path = (cfg.get("sub_path") or "").strip()
    if not sub_path:
        return template.render(item_tpl, ctx)

    subs = as_list(row, sub_path)
    sub_tpl = cfg.get("sub_template") or "{data.name}"
    parts = []
    for j, s in enumerate(subs[:20]):
        sctx = dict(ctx)
        sctx["data"] = s
        sctx["index"] = j + 1
        sctx["vars"] = dict(ctx["vars"], index=j + 1)
        parts.append(template.render(sub_tpl, sctx))
    sub_text = (cfg.get("sub_join") if cfg.get("sub_join") is not None else " / ").join(parts)
    ctx["sub"] = sub_text
    text = template.render(item_tpl, ctx)
    if sub_text and "{sub}" not in item_tpl and "{{sub}}" not in item_tpl:
        text = text + "  " + sub_text
    return text


# ---------------------------------------------------------------- 各节点

def run_trigger(node, ctx, text=None):
    return {"next": next_of(node, "next"), "say": None}


def run_reply(node, ctx, text=None):
    cfg = node.get("config") or {}
    return {"say": template.render(cfg.get("template") or "", ctx), "next": next_of(node, "next")}


def run_ask(node, ctx, text=None, retry=0):
    cfg = node.get("config") or {}
    # 「要问什么」留空 = 不问，只停下来等用户说下一句（前一个节点说什么就发什么）
    prompt = cfg.get("prompt")
    prompt = template.render(prompt, ctx) if (prompt or "").strip() else ""
    if text is None:
        return {"say": prompt, "wait": True, "status": "wait"}
    value = str(text).strip()
    problems = []
    enum = [x.strip() for x in str(cfg.get("enum") or "").split("|") if x.strip()]
    if enum and value not in enum:
        problems.append(f"只能是 {'/'.join(enum)}")
    regex = (cfg.get("validate_regex") or "").strip()
    if regex and not template.evaluate("regex", value, regex):
        problems.append("格式不对")
    if problems:
        limit = int(cfg.get("max_retry") or 3)
        if retry + 1 > limit:
            fallback = next_of(node, "on_error")
            return {
                "say": template.render(cfg.get("fail_prompt") or "输入次数超限，已退出当前流程。", ctx),
                "next": fallback, "status": "error", "wait": False,
                "vars": {}, "give_up": True,
            }
        tip = cfg.get("retry_prompt") or "没看懂，再发一次："
        return {
            "say": template.render(tip, ctx) + "\n" + template.render(prompt, ctx),
            "wait": True, "status": "wait", "retry": retry + 1,
        }
    save_to = (cfg.get("save_to") or "").strip()
    updates = {save_to: value} if save_to else {}
    return {"say": None, "next": next_of(node, "next"), "vars": updates, "status": "ok"}


def run_condition(node, ctx, text=None):
    cfg = node.get("config") or {}
    for rule in cfg.get("rules") or []:
        field = rule.get("field") or ""
        left = template.render(field, ctx) if template.has_placeholder(field) else template.render("{{" + field + "}}", ctx)
        op = rule.get("op") or "=="
        right = rule.get("value")
        if template.evaluate(op, left, right):
            return {"next": (rule.get("target") or None), "say": None, "status": "ok",
                    "note": f"命中 {op} {right}"}
    return {"next": cfg.get("default_next") or None, "say": None, "status": "ok", "note": "走默认分支"}


def run_http(node, ctx, text=None):
    cfg = resolve_api_cfg(node.get("config") or {})
    url, method, headers, body = build_request(cfg, ctx)
    timeout = cfg.get("timeout") or (ctx.get("settings") or {}).get("http_timeout") or config.DEFAULT_TIMEOUT
    try:
        data = fetch.fetch_json(
            url, method=method, headers=headers, timeout=timeout,
            body=body, cache_ttl=cfg.get("cache_ttl") or 0,
            user_agent=(ctx.get("settings") or {}).get("http_user_agent"),
        )
    except fetch.FetchError as e:
        return {"error": str(e), "next": next_of(node, "on_error"), "status": "error",
                "say": cfg.get("error_template") if cfg.get("error_template") else None}
    updates = {}
    for var, path in (cfg.get("extract_map") or {}).items():
        updates[var] = template.get_path(data, path)
    return {"say": None, "next": next_of(node, "next"), "vars": updates, "data": data, "status": "ok"}


def run_menu(node, ctx, text=None):
    cfg = node.get("config") or {}
    items = cfg.get("items") or []
    title = template.render(cfg.get("title") or "", ctx)
    lines = []
    if title:
        lines.append(title)
    for i, it in enumerate(items):
        key = str(it.get("key") or (i + 1))
        lines.append(f"{key}. {template.render(it.get('label') or '', ctx)}")
    footer = template.render(cfg.get("footer") or DEFAULT_MENU_FOOTER, ctx)
    if footer:
        lines.append(footer)
    rendered = "\n".join([x for x in lines if x is not None])

    if text is None:
        return {"say": rendered, "wait": True, "status": "wait"}

    raw = str(text).strip()
    low = raw.lower()
    target = None
    for i, it in enumerate(items):
        key = str(it.get("key") or (i + 1))
        label = template.render(it.get("label") or "", ctx).strip()
        if raw == key or low == label.lower():
            target = it.get("next")
            break
    if target is None:
        for i, it in enumerate(items):
            label = template.render(it.get("label") or "", ctx).strip().lower()
            if label and (low in label or label in low):
                target = it.get("next")
                break
    if target is None:
        return {"say": "没找到这一项。\n" + rendered, "wait": True, "status": "wait"}
    return {"say": None, "next": (None if target in ("none", "", None) else target), "status": "ok"}


def run_list(node, ctx, text=None, user_id="", page=1):
    cfg = node.get("config") or {}
    node_id = node.get("id") or ""
    size = config.clamp_size(cfg.get("size"))
    page_param = (cfg.get("page_param") or "").strip()
    cache_key = str(cfg.get("api_id") or "").strip() or cfg.get("url") or ""

    def load(p):
        if page_param:
            url, method, headers, body = build_request(cfg, ctx, page=p, page_param=page_param)
            data = fetch.fetch_json(url, method=method, headers=headers, body=body,
                                    timeout=cfg.get("timeout"),
                                    user_agent=(ctx.get("settings") or {}).get("http_user_agent"))
            pages = int(template.get_path(data, cfg.get("pages_path") or "pages", 1) or 1)
            total = int(template.get_path(data, cfg.get("total_path") or "total", 0) or 0)
            rows = as_list(data, cfg.get("list_path") or "items")
            return data, rows, pages, total

        cached = item_cache_get(user_id, node_id, cache_key)
        if cached is not None:
            rows, pages, total, data = cached
            return data, rows, pages, total
        url, method, headers, body = build_request(cfg, ctx)
        data = fetch.fetch_json(url, method=method, headers=headers, body=body,
                                timeout=cfg.get("timeout"),
                                user_agent=(ctx.get("settings") or {}).get("http_user_agent"))
        rows = as_list(data, cfg.get("list_path") or "items")
        pages = max(1, (len(rows) + size - 1) // size)
        total = len(rows)
        item_cache_put(user_id, node_id, cache_key, (rows, pages, total, data))
        return data, rows, pages, total

    # 先把这句输入翻译成页码：数字 / 下一页 / 上一页
    target = max(1, int(page or 1))
    if cfg.get("no_pager"):
        target = 1          # 一次全发：永远按第一页取，不跟用户输入走
    if text is not None:
        raw = str(text).strip()
        if raw.isdigit():
            target = int(raw)
        elif raw.lower() in ("下一页", "下页", "next", "n"):
            target += 1
        elif raw.lower() in ("上一页", "上页", "prev", "p"):
            target = target - 1

    try:
        data, rows, pages, total = load(max(1, min(target, 99)))
    except fetch.FetchError as e:
        return {"error": str(e), "next": next_of(node, "on_error"), "status": "error",
                "say": cfg.get("error_template") or "数据暂时拉取失败，请稍后再试。"}

    if cfg.get("no_pager"):
        # 循环渲染：把整份数组按「每条怎么显示」拼成一条消息，发完就走下一跳
        size_n = config.clamp_size(cfg.get("size"))
        scoped = dict(ctx)
        scoped["page"] = 1
        scoped["pages"] = 1
        scoped["total"] = len(rows)
        scoped["vars"] = dict(ctx.get("vars") or {}, page=1, pages=1, total=len(rows))
        lines = []
        head = template.render(cfg.get("header") or "", scoped)
        if head:
            lines.append(head)
        for i, row in enumerate(rows[:size_n]):
            lines.append(_render_row(cfg, scoped, row, i + 1))
        if not rows:
            lines.append(cfg.get("empty_template") or "没有取到数据。")
        elif len(rows) > size_n:
            lines.append(f"共 {len(rows)} 条，这里显示前 {size_n} 条；把「每页几条」调大能多显示。")
        return {"say": "\n".join(lines), "next": next_of(node, "next"), "status": "ok"}

    page = max(1, min(int(target or 1), max(1, pages)))

    if text is not None and target > pages:
        body = _render_list(node, ctx, rows, pages, min(target, pages), total, size, page_param)
        return {"say": f"没有第 {target} 页了，一共 {pages} 页。\n" + body, "wait": True, "status": "wait",
                "paging": {"page": pages, "pages": pages}}

    body = _render_list(node, ctx, rows, pages, page, total, size, page_param)
    return {"say": body, "wait": True, "status": "wait",
            "paging": {"page": page, "pages": pages}, "vars": {}}


def _render_list(node, ctx, rows, pages, page, total, size, page_param):
    cfg = node.get("config") or {}
    scoped = dict(ctx)
    scoped["page"] = page
    scoped["pages"] = pages
    scoped["total"] = total
    scoped["vars"] = dict(ctx.get("vars") or {}, page=page, pages=pages, total=total)

    head = template.render(cfg.get("header") or "", scoped)
    lines = []
    if head:
        lines.append(head)
    if page_param:
        chunk = rows[: config.clamp_size(size)]
        start = (page - 1) * config.clamp_size(size) + 1
    else:
        start = (page - 1) * size
        chunk = rows[start:start + size]
        start += 1
    for i, row in enumerate(chunk):
        lines.append(_render_row(cfg, scoped, row, start + i))
    if not chunk:
        lines.append("这一页没有数据。")
    foot = template.render(cfg.get("footer") or DEFAULT_LIST_FOOTER, scoped)
    if foot:
        lines.append(foot)
    return "\n".join(lines)


def run_end(node, ctx, text=None):
    cfg = node.get("config") or {}
    return {"say": template.render(cfg.get("template") or "", ctx) if cfg.get("template") else None,
            "next": None, "end": True, "clear_vars": bool(cfg.get("clear_vars", True)), "status": "ok"}


RUNNERS = {
    "trigger": run_trigger,
    "reply": run_reply,
    "ask": run_ask,
    "condition": run_condition,
    "http": run_http,
    "menu": run_menu,
    "list": run_list,
    "end": run_end,
}


# ---------------------------------------------------------------- 静态校验

def validate_graph(graph, flow_name=""):
    """后台保存前与 API 都走这里，返回人话问题列表。"""
    problems = []
    if not isinstance(graph, dict):
        return ["graph_json 必须是对象"]
    nodes = graph.get("nodes")
    if not isinstance(nodes, dict) or not nodes:
        return ["至少要有一个节点"]
    for nid, n in nodes.items():
        if not isinstance(n, dict):
            problems.append(f"节点 {nid} 不是对象")
            continue
        t = n.get("type")
        if t not in NODE_SCHEMAS:
            problems.append(f"节点 {nid} 的类型 {t} 不认识")
            continue
        outs = n.get("outputs") or {}
        for key, target in outs.items():
            if not target or target in ("none", "back"):
                continue
            if str(target).startswith("@"):   # 指向另一条流程的入口
                continue
            if target not in nodes:
                problems.append(f"节点 {nid} 的 {key} 指向了不存在的节点 {target}")
        cfg = n.get("config") or {}
        if t == "trigger":
            kind = (cfg.get("match_type") or "exact")
            words = [w.strip() for w in str(cfg.get("keywords") or cfg.get("pattern") or "")
                     .replace("\r", "").split("\n") if w.strip()]
            if kind != "any" and not words:
                problems.append(f"节点 {nid}（开始）还没填关键词，这句话永远进不了这条流程")
        if t == "http" and not str(cfg.get("api_id") or "").strip() \
                and not str(cfg.get("url") or "").strip():
            problems.append(f"节点 {nid}（接口请求）还没选接口")
        if t == "ask" and not str(cfg.get("save_to") or "").strip():
            problems.append(f"节点 {nid}（采集输入）没填变量名")
        if t == "menu" and not (cfg.get("items") or []):
            problems.append(f"节点 {nid}（菜单）还没有菜单项")
        if t == "list" and not str(cfg.get("api_id") or "").strip() \
                and not str(cfg.get("url") or "").strip():
            problems.append(f"节点 {nid}（列表分页）还没选接口")
        if t == "condition":
            for rule in cfg.get("rules") or []:
                if not rule.get("target"):
                    problems.append(f"节点 {nid}（条件分流）有规则没指定去向")
                    break
    start = graph.get("start_node")
    if not start or start not in nodes:
        problems.append("没有指定入口节点（start_node），或它不在节点表里")
    elif nodes[start].get("type") != "trigger":
        problems.append("入口节点必须是「入口触发」类型")
    if not any(n.get("type") == "trigger" for n in nodes.values() if isinstance(n, dict)):
        problems.append("一条流程至少要有一个入口触发节点")
    return problems


def trigger_summary(graph):
    """流程列表里显示的触发条件摘要。"""
    out = []
    for n in (graph.get("nodes") or {}).values():
        if isinstance(n, dict) and n.get("type") == "trigger":
            cfg = n.get("config") or {}
            kind = cfg.get("match_type") or "exact"
            if kind == "menu":
                kind = "exact"
            words = [w.strip() for w in str(cfg.get("keywords") or cfg.get("pattern") or "")
                     .replace("\r", "").split("\n") if w.strip()]
            if kind == "any":
                out.append("其他话都算")
                continue
            label = {"exact": "", "contains": "包含 ", "regex": "正则 "}.get(kind, "")
            if not words:
                out.append("（没填关键词）")
                continue
            out.append(label + " / ".join(words[:4]) + ("…" if len(words) > 4 else ""))
    return "；".join(out[:3]) or "（未设关键词）"
