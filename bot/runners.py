"""五种积木的执行器：menu / options / collect / query / text。

每个 run(state, node, text, eng)：
  返回 None      —— 这话我不认识，交回引擎（继续走关键词层）
  返回 {"text"}  —— 我处理了，状态已经改好
  返回 {"news"}  —— 图文卡片
text 为空字符串表示「刚进入这个节点，渲染开场」。
"""
import math
import re

from . import config, fetch, render, session


# ---------------------------------------------------------------- 公共

def enter(state, eng):
    """渲染当前栈顶节点的开场屏。"""
    frame = session.top(state)
    node = eng["nodes"].get(frame.get("node"))
    if not node:
        return f"（节点 {frame.get('node')} 不存在，回复「菜单」重来）"
    runner = RUNNERS.get(node.get("type") or "text")
    if not runner:
        return f"（节点类型 {node.get('type')} 不支持）"
    result = runner(state, node, "", eng)
    return (result or {}).get("text") or ""


def is_sticky(node):
    kind = node.get("type") or "text"
    if "sticky" in node:
        return bool(node["sticky"])
    return config.STICKY_DEFAULT.get(kind, False)


def _clean(text):
    return str(text or "").strip()


def _norm(text):
    return re.sub(r"\s+", "", str(text or "")).lower()


def _push_and_enter(state, eng, node_id, extra_vars=None):
    if not node_id:
        return {"text": "这个节点还没配下一步，先回复「菜单」吧。"}
    if not session.push(state, node_id, extra_vars):
        return {"text": "层级太深了，回复「菜单」重来。"}
    return {"text": enter(state, eng)}


# ---------------------------------------------------------------- menu

def run_menu(state, node, text, eng):
    items = node.get("items") or []
    t = _clean(text)
    ctx = render.build_ctx(state, node, {"keyword": t})

    if not t:
        lines = [f"【{render.render(node.get('title') or '菜单', ctx)}】"]
        for i, item in enumerate(items, 1):
            lines.append(f"{item.get('key') or i}. {item.get('label') or ''}")
        foot = render.render(node.get("footer") or "回复序号进入｜回复「返回」上一层", ctx)
        return {"text": render.clamp_bytes(render.join_blocks(*lines, foot))}

    hit = None
    for item in items:
        if str(item.get("key") or "") == t:
            hit = item
            break
    if hit is None:
        low = t.lower()
        for item in items:
            if (item.get("label") or "").strip().lower() == low:
                hit = item
                break
    if hit is None:
        low = t.lower()
        cands = [it for it in items if low and low in (it.get("label") or "").lower()]
        if len(cands) == 1:
            hit = cands[0]
    if hit is None:
        return None

    target = hit.get("next")
    if target in (None, "", "none"):
        return {"text": "这个功能还没接上，换个试试。"}
    if target == "back":
        if not session.pop(state):
            return {"text": "已经在最外层了。"}
        return {"text": enter(state, eng)}
    return _push_and_enter(state, eng, target, hit.get("vars") or {})


# ---------------------------------------------------------------- options

def _load_options(state, node, eng):
    """动态清单：一次拉取，缓存在当前帧里。"""
    frame = session.top(state)
    if frame.get("opts") is not None:
        return frame["opts"]

    url = node.get("url")
    if not url:
        frame["opts"] = []
        frame["opts_error"] = "没有配置清单地址"
        return []

    ctx = render.build_ctx(state, node)
    target = render.render(url, ctx)
    mirror = node.get("mirror")
    urls = [target] + ([render.render(mirror, ctx)] if mirror else [])
    try:
        data = fetch.race_json(urls, timeout=node.get("timeout"),
                               headers=node.get("headers"),
                               cache_ttl=int(node.get("cache_ttl") or 0))
    except Exception as e:
        frame["opts"] = []
        frame["opts_error"] = str(e)
        return []

    rows = render.get_path(data, node.get("list") or "data")
    if not isinstance(rows, list):
        rows = []
    options = []
    for row in rows:
        item_ctx = render.build_ctx(state, node, {"data": row})
        label = render.render(node.get("label") or "{data}", item_ctx)
        raw_value = node.get("value") or "data"
        if "{" in str(raw_value):
            value = render.render(raw_value, item_ctx)
        else:
            value = render.tpl_value(str(raw_value), item_ctx)
        options.append({"label": str(label).strip(), "value": str(value).strip() or str(label).strip()})
    frame["opts"] = options
    frame["pg"] = {"page": 1}
    return options


def _render_options(state, node, eng):
    options = _load_options(state, node, eng)
    frame = session.top(state)
    if not options:
        err = frame.get("opts_error")
        return {"text": f"清单暂时取不到（{err}），请稍后再试" if err else "暂无可选项。"}

    size = config.clamp_size(node.get("size"))
    pg = frame.setdefault("pg", {})
    pages = max(1, math.ceil(len(options) / size))
    page = min(max(1, int(pg.get("page") or 1)), pages)
    pg.update({"page": page, "pages": pages, "size": size, "total": len(options)})

    start = (page - 1) * size
    ctx = render.build_ctx(state, node, {"page": page, "pages": pages, "total": len(options)})
    lines = [f"【{render.render(node.get('title') or '请选择', ctx)}】"]
    for i, option in enumerate(options[start:start + size], 1):
        lines.append(f"{i}. {option['label']}")
    foot = render.render(node.get("footer") or "第 {page}/{pages} 页｜回复序号或名称选择", ctx)
    return {"text": render.clamp_bytes(render.join_blocks(*lines, foot))}


def run_options(state, node, text, eng):
    t = _clean(text)
    if not t:
        return _render_options(state, node, eng)

    options = _load_options(state, node, eng)
    if not options:
        return _render_options(state, node, eng)

    frame = session.top(state)
    pg = frame.setdefault("pg", {})
    size = config.clamp_size(node.get("size"))
    pages = max(1, math.ceil(len(options) / size))
    page = min(max(1, int(pg.get("page") or 1)), pages)
    start = (page - 1) * size
    chunk = options[start:start + size]

    low = t.lower()
    hit = None
    for option in options:
        if option["label"].lower() == low or option["value"].lower() == low:
            hit = option
            break
    if hit is None:
        cands = [o for o in options if low and low in o["label"].lower()]
        if len(cands) == 1:
            hit = cands[0]

    if hit is not None:
        save_as = node.get("save_as")
        if save_as:
            session.set_vars(state, **{save_as: hit["value"], save_as + "_label": hit["label"]})
        return _push_and_enter(state, eng, node.get("next"), {})

    if t.isdigit():
        n = int(t)
        if 1 <= n <= len(chunk):
            option = chunk[n - 1]
            save_as = node.get("save_as")
            if save_as:
                session.set_vars(state, **{save_as: option["value"], save_as + "_label": option["label"]})
            return _push_and_enter(state, eng, node.get("next"), {})
        if pages > 1 and 1 <= n <= pages:
            pg["page"] = n
            return _render_options(state, node, eng)
    return None


# ---------------------------------------------------------------- collect

def _render_collect(state, node, eng):
    ctx = render.build_ctx(state, node)
    prompt = node.get("prompt") or node.get("title") or "请回复内容"
    tip = node.get("tip")
    text = render.join_blocks(render.render(prompt, ctx), render.render(tip, ctx) if tip else "")
    return {"text": render.clamp_bytes(text)}


def _validate(node, value):
    """返回错误提示，通过则返回空字符串。"""
    rules = node.get("validators") or {}
    enum = rules.get("enum")
    if isinstance(enum, list) and enum and value not in [str(x) for x in enum]:
        return node.get("error") or f"没有这个选项，可选：{'、'.join(str(x) for x in enum)}"
    pattern = rules.get("regex")
    if pattern:
        try:
            if not re.search(pattern, value):
                return node.get("error") or "格式不对，请重新输入。"
        except re.error:
            pass
    return ""


def run_collect(state, node, text, eng):
    t = _clean(text)
    if not t:
        return _render_collect(state, node, eng)

    error = _validate(node, t)
    if error:
        return {"text": error}

    save_as = node.get("save_as")
    if save_as:
        session.set_vars(state, **{save_as: t})
    return _push_and_enter(state, eng, node.get("next"), {})


# ---------------------------------------------------------------- query

def _fetch_query(state, node, eng, ctx):
    url = node.get("url")
    if not url:
        raise fetch.FetchError("没有配置请求地址")
    target = render.render(url, ctx)
    mirror = node.get("mirror")
    urls = [target] + ([render.render(mirror, ctx)] if mirror else [])
    return fetch.race_json(urls, method=node.get("method") or "GET",
                           headers=node.get("headers"), timeout=node.get("timeout"),
                           cache_ttl=int(node.get("cache_ttl") or 0))


def _render_query(state, node, eng):
    frame = session.top(state)
    pg = frame.setdefault("pg", {})
    page = max(1, int(pg.get("page") or 1))
    paging = node.get("paging") or {}
    fallback = node.get("fallback") or "接口暂时不可用，请稍后再试。"

    try:
        if paging.get("list"):
            # 机器人分页：拉一次全量，本地切片
            if "items" not in frame:
                data = _fetch_query(state, node, eng, render.build_ctx(state, node))
                rows = render.get_path(data, paging["list"])
                frame["items"] = rows if isinstance(rows, list) else []
                frame["payload"] = data
            items = frame["items"]
            size = config.clamp_size(paging.get("size"))
            pages = max(1, math.ceil(len(items) / size))
            page = min(page, pages)
            pg.update({"page": page, "pages": pages, "size": size, "total": len(items)})

            ctx = render.build_ctx(state, node, {"page": page, "pages": pages, "total": len(items),
                                                 "data": frame.get("payload")})
            start = (page - 1) * size
            lines = []
            for i, item in enumerate(items[start:start + size], start + 1):
                item_ctx = render.build_ctx(state, node, {"data": item, "index": i,
                                                          "page": page, "pages": pages,
                                                          "total": len(items)})
                lines.append(render.render(paging.get("item") or "{data}", item_ctx))
            head = render.render(paging.get("header"), ctx)
            foot = render.render(paging.get("footer") or "第 {page}/{pages} 页｜回复数字翻页", ctx)
            return {"text": render.clamp_bytes(render.join_blocks(head, "\n".join(lines), foot))}

        if paging.get("param"):
            # 接口分页：把页码塞给接口，每次现查
            ctx = render.build_ctx(state, node, {"page": page})
            data = _fetch_query(state, node, eng, ctx)
            pages = int(render.get_path(data, paging.get("pages_path") or "data.pages") or 1)
            total = int(render.get_path(data, paging.get("total_path") or "data.total") or 0)
            pg.update({"page": min(page, max(1, pages)), "pages": max(1, pages), "total": total})
            ctx = render.build_ctx(state, node, {"page": pg["page"], "pages": pg["pages"],
                                                 "total": total, "data": data})
            head = render.render(paging.get("header"), ctx)
            body = render.render(node.get("template") or "{data}", ctx)
            foot = render.render(paging.get("footer") or "第 {page}/{pages} 页｜回复数字翻页", ctx)
            return {"text": render.clamp_bytes(render.join_blocks(head, body, foot))}

        # 不分页
        data = _fetch_query(state, node, eng, render.build_ctx(state, node))
        ctx = render.build_ctx(state, node, {"data": data})
        return {"text": render.clamp_bytes(render.render(node.get("template") or "{data}", ctx))}
    except fetch.FetchError as e:
        print(f"接口失败（{node.get('id') or node.get('title')}）：{e}", flush=True)
        return {"text": fallback}
    except Exception as e:
        print(f"查询节点异常：{e}", flush=True)
        return {"text": fallback}


def run_query(state, node, text, eng):
    t = _clean(text)
    frame = session.top(state)
    pg = frame.setdefault("pg", {})
    paging = node.get("paging") or {}
    paginated = bool(paging.get("list") or paging.get("param"))

    if not t:
        pg["page"] = 1
        return _render_query(state, node, eng)

    if not paginated:
        return None

    pages = max(1, int(pg.get("pages") or 1))
    low = t.lower()

    if t.isdigit():
        n = int(t)
        if 1 <= n <= pages:
            pg["page"] = n
            return _render_query(state, node, eng)
        if n > pages:
            return {"text": f"没有第 {n} 页，共 {pages} 页。"}
        return None

    if low in config.PAGE_NEXT:
        if int(pg.get("page") or 1) >= pages:
            return {"text": f"已经是最后一页了（第 {pages}/{pages} 页）。"}
        pg["page"] = int(pg.get("page") or 1) + 1
        return _render_query(state, node, eng)

    if low in config.PAGE_PREV:
        if int(pg.get("page") or 1) <= 1:
            return {"text": "已经是第一页了。"}
        pg["page"] = int(pg.get("page") or 1) - 1
        return _render_query(state, node, eng)

    return None


# ---------------------------------------------------------------- text

def run_text(state, node, text, eng):
    news = node.get("news")
    if isinstance(news, list) and news:
        return {"news": news[:8]}
    ctx = render.build_ctx(state, node, {"keyword": _clean(text)})
    return {"text": render.clamp_bytes(render.render(node.get("content") or "", ctx))}


RUNNERS = {
    "menu": run_menu,
    "options": run_options,
    "collect": run_collect,
    "query": run_query,
    "text": run_text,
}
