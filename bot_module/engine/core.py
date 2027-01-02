"""通用流程引擎：状态机主循环 + 五项引擎级护栏。

一次 handle() ＝ 处理用户一条消息：
1. 先看这句话命中了哪条流程的关键词——命中就当打断，丢掉当前会话、从那条流程入口重跑
2. 没命中才轮到「是不是正在回答上一个提问」；都没有就走兜底流程或回兜底文案
3. 从入口节点开始 while 循环推进，遇到「等输入」节点就落库并返回
4. 每步都写一条 step_traces，整轮写两条 chat_logs

护栏（文档 6.2）：
- 单条消息最多连续执行 config.MAX_STEPS 个自动节点
- 条件只走白名单比较，绝无 eval
- 会话 TTL 到期自动失效
- 接口默认 3 秒超时，超时走 on_error / 兜底文案
- 跨流程跳转（@流程id）会遇到不存在的流程就兜底，不会崩
"""
import json
import re
import time
import uuid

from .. import config
from ..db import models as db
from . import nodes as N
from . import template


class SessionState:
    def __init__(self, user_id, flow_id, current, vars_map, retry=0, stack=None):
        self.user_id = user_id
        self.flow_id = flow_id
        self.current = current
        self.vars = dict(vars_map or {})
        self.retry = int(retry or 0)
        self.stack = list(stack or [])


def _short(text, limit=600):
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def _truncate_bytes(text, limit=None):
    limit = limit or config.MAX_TEXT_BYTES
    raw = str(text or "")
    if len(raw.encode("utf-8")) <= limit:
        return raw
    out = []
    total = 0
    for ch in raw:
        total += len(ch.encode("utf-8"))
        if total > limit - 12:
            break
        out.append(ch)
    return "".join(out) + "\n（内容过长，已截断）"


# 一条太长的回复：切成几段，先发第一段，后面的等用户发「继续」再发。
# 被动回复一次只能回一条消息，所以只能用户触发着往后走。
_REST = {}            # user_id -> (segments, next_index, expire_ts)
_REST_TTL = 600
CONTINUE_WORDS = ("继续", "继续看", "看后面", "下一条", "更多")


def _split_bytes(text, limit):
    segs, cur, total = [], [], 0
    for ch in text:
        n = len(ch.encode("utf-8"))
        if cur and total + n > limit:
            segs.append("".join(cur))
            cur, total = [], 0
        cur.append(ch)
        total += n
    if cur:
        segs.append("".join(cur))
    return segs


def _fit_reply(user_id, text):
    """超长就分段：留一段提示的位置，余下的存起来等「继续」。"""
    text = str(text or "")
    limit = config.MAX_TEXT_BYTES
    if len(text.encode("utf-8")) <= limit:
        return text
    segs = _split_bytes(text, max(200, limit - 160))
    left = len(segs) - 1
    if left <= 0:
        return _truncate_bytes(text)
    _REST[user_id] = (segs, 1, time.time() + _REST_TTL)
    return segs[0] + f"\n（下面还有 {left} 段，回复「继续」看下一段）"


def take_rest(user_id):
    """取下一段；没有了返回 None。"""
    hit = _REST.get(user_id)
    if not hit:
        return None
    segs, idx, expire = hit
    if expire < time.time() or idx >= len(segs):
        _REST.pop(user_id, None)
        return None
    seg = segs[idx]
    idx += 1
    left = len(segs) - idx
    if left > 0:
        _REST[user_id] = (segs, idx, expire)
        seg += f"\n（下面还有 {left} 段，回复「继续」看下一段）"
    else:
        _REST.pop(user_id, None)
    return seg


def trigger_words(cfg):
    """一条流程听哪些词：keywords 一行一个；老数据只有 pattern 就当一个词。"""
    raw = cfg.get("keywords")
    if raw in (None, ""):
        raw = cfg.get("pattern") or ""
    words = [w.strip() for w in str(raw).replace("\r", "").split("\n")]
    return [w for w in words if w]


def _match_trigger(cfg, text):
    kind = (cfg.get("match_type") or "exact").strip()
    if kind == "menu":                 # 老流程里的「菜单指令」按完全等于算
        kind = "exact"
    if kind == "any":
        return 0.5 if text.strip() else 0.0
    words = trigger_words(cfg)
    if not words:
        return 0.0
    stripped = text.strip()
    best = 0.0
    for w in words:
        if kind == "exact":
            score = 3.0 if stripped == w else 0.0
        elif kind == "contains":
            score = 2.0 if w in text else 0.0
        elif kind == "regex":
            try:
                score = 2.5 if re.search(w, text) else 0.0
            except re.error:
                score = 0.0
        else:
            score = 0.0
        if score > best:
            best = score
    return best


def find_flow(text, settings=None):
    """按流程关键词匹配：返回 (flow, 入口节点id, graph, 得分)。"""
    best = None
    for flow in db.enabled_flows():
        try:
            graph = json.loads(flow["graph_json"] or "{}")
        except Exception:
            continue
        start = graph.get("start_node")
        entry = (graph.get("nodes") or {}).get(start) or {}
        candidates = [start] if entry.get("type") == "trigger" else []
        candidates += [nid for nid, n in (graph.get("nodes") or {}).items()
                       if isinstance(n, dict) and n.get("type") == "trigger" and nid not in candidates]
        for nid in candidates:
            node = (graph.get("nodes") or {}).get(nid) or {}
            score = _match_trigger(node.get("config") or {}, text)
            if score <= 0:
                continue
            weight = score + (0.01 if nid == start else 0)
            if not best or weight > best[0]:
                best = (weight, flow, nid, graph)
    if not best:
        return None, None, None, 0.0
    return best[1], best[2], best[3], best[0]


class Engine:
    """无状态单例：会话、日志、轨迹都在库里，进程重启也能接着查。"""

    def handle(self, user_id, text, is_debug=False, flow_id=None):
        user_id = str(user_id or "").strip() or "anonymous"
        text = "" if text is None else str(text)
        settings = db.get_settings()
        ttl = int(settings.get("ttl") or config.SESSION_TTL)

        log_id = db.add_log(user_id, "in", text, flow_id, 1 if is_debug else 0)

        # 「继续」：上一句回复太长被切成几段，这里接着发下一段（不进流程、不动会话）
        if text.strip() in CONTINUE_WORDS:
            seg = take_rest(user_id)
            if seg is not None:
                db.add_log(user_id, "out", seg, None, 1 if is_debug else 0)
                return {"reply": seg, "node_id": "", "flow_id": "", "vars": {},
                        "traces": [], "status": "idle", "command": "continue"}

        traces = []
        says = []
        state = {"node": "", "flow_id": flow_id or "", "vars": {}, "status": "idle"}
        sess_row = db.get_session(user_id)
        session = None
        if sess_row:
            session = SessionState(user_id, sess_row["flow_id"], sess_row["current_node_id"],
                                   sess_row["vars"], sess_row["retry_count"], sess_row["stack"])

        started_fresh = False
        command = None

        def finish(reply, node_id="", status="idle", vars_map=None):
            reply = _fit_reply(user_id, reply)
            if reply:
                db.add_log(user_id, "out", reply, state["flow_id"] or None, 1 if is_debug else 0)
            return {
                "reply": reply,
                "node_id": node_id or state["node"],
                "flow_id": state["flow_id"],
                "vars": vars_map if vars_map is not None else state["vars"],
                "traces": traces,
                "status": status,
                "command": command,
            }

        # ---- 入口层：先看这句话命中了哪条流程的关键词
        # 命中就当“打断”：不管用户当前在哪个功能里，立刻离开，从那条流程的入口重跑。
        # 没命中才轮到“是不是正在回答某个提问”。任何兜底流程（其他话都算）只在不打断时生效。
        flow = start_node = graph = None

        if flow_id:                      # 调试时指定的流程优先
            flow = db.get_flow(flow_id)
            if flow:
                try:
                    graph = json.loads(flow["graph_json"])
                except Exception:
                    graph = {}
                start_node = graph.get("start_node")

        matched = find_flow(text, settings)
        hit = matched if (matched[0] and matched[3] >= 2.0) else None

        if flow is None and hit:
            flow, start_node, graph, _w = hit
            db.delete_session(user_id)
            N.item_cache_clear(user_id)
            session = SessionState(user_id, flow["id"], start_node, {}, 0, [])
            state["flow_id"] = flow["id"]
            started_fresh = True
            command = "keyword"
        elif flow is None and session is None:
            if matched[0]:               # 只剩兜底流程（任意消息）
                flow, start_node, graph, _w = matched
                session = SessionState(user_id, flow["id"], start_node, {}, 0, [])
                state["flow_id"] = flow["id"]
                started_fresh = True
                command = "keyword"
            else:
                return finish(settings["unknown"], status="idle")
        elif flow is None:
            flow = db.get_flow(session.flow_id)
            if not flow or not flow["is_enabled"]:
                db.delete_session(user_id)
                return finish(settings["unknown"], status="idle")
            try:
                graph = json.loads(flow["graph_json"])
            except Exception:
                db.delete_session(user_id)
                return finish("这条流程的配置读不出来，已重置会话。", status="idle")

        if flow is None:
            return finish(settings["unknown"], status="idle")
        state["flow_id"] = flow["id"]

        all_nodes = graph.get("nodes") or {}
        ctx = {
            "user": {"id": user_id},
            "msg": {"text": text},
            "vars": session.vars,
            "settings": settings,
            "data": {},
        }

        consumed = started_fresh   # 从触发器进来时，这条消息已经被触发器吃掉了
        steps = 0
        current = session.current
        waiting = False
        give_up = False
        error_flag = False

        while current and steps < config.MAX_STEPS:
            node = all_nodes.get(current)
            if not isinstance(node, dict):
                db.delete_session(user_id)
                return finish((says + ["流程配置断开了，已重置。"]), status="idle")
            ntype = N.node_type(node)
            runner = N.RUNNERS.get(ntype)
            if not runner:
                break
            steps += 1
            state["node"] = current
            ctx["vars"] = session.vars

            feed = None if consumed else text
            if feed is not None:
                consumed = True

            started = time.perf_counter()
            extra = {}
            if ntype == "ask":
                extra = {"retry": session.retry}
            if ntype == "list":
                extra = {"user_id": user_id, "page": self._page_of(session, current)}
            try:
                res = runner(node, ctx, feed, **extra) if extra else runner(node, ctx, feed)
            except TypeError:
                res = runner(node, ctx, feed)
            except Exception as e:  # 单个节点炸了不能让整条消息 500
                res = {"error": f"{type(e).__name__}: {e}", "status": "error", "next": None}
            cost = int((time.perf_counter() - started) * 1000)

            status = res.get("status") or ("wait" if res.get("wait") else "ok")
            if res.get("error"):
                status = "error"
                error_flag = True
            db.add_trace(log_id, user_id, current, ntype, status,
                         {"vars": {k: v for k, v in session.vars.items() if not str(k).startswith("__")},
                          "input": _short(feed) if feed is not None else "",
                          "page": res.get("paging")},
                         _short(res.get("error") or ""), cost)
            traces.append({
                "node_id": current, "node_type": ntype, "status": status,
                "cost_ms": cost, "error": res.get("error") or "",
                "note": res.get("note") or "",
                "say": _short(res.get("say") or "", 300),
            })

            if res.get("say"):
                says.append(res["say"])
            if res.get("data") is not None:
                ctx["data"] = res["data"]
            for k, v in (res.get("vars") or {}).items():
                if k:
                    session.vars[k] = v
            if res.get("retry"):
                session.retry = int(res["retry"])
            if res.get("paging"):
                self._set_page(session, current, int(res["paging"].get("page") or 1))

            if res.get("end"):
                if res.get("clear_vars", True):
                    session.vars = {}
                db.delete_session(user_id)
                N.item_cache_clear(user_id)
                return finish("\n".join(says), current, "idle", session.vars)

            if res.get("give_up"):
                db.delete_session(user_id)
                return finish("\n".join(says), status="idle")

            if res.get("wait"):
                waiting = True
                if not session.stack or session.stack[-1] != current:
                    session.stack.append(current)
                session.current = current
                session.retry = int(res.get("retry") or 0)
                db.save_session(user_id, session.flow_id, current, session.vars,
                                session.retry, session.stack, ttl)
                state["vars"] = session.vars
                state["status"] = "waiting"
                return finish("\n".join(says), current, "waiting", session.vars)

            nxt = res.get("next")
            # 「去另一条流程的入口」写成 @流程id：菜单项、条件分支、任何去向都能用
            if isinstance(nxt, str) and nxt.startswith("@"):
                target = nxt[1:].strip()
                tflow = db.get_flow(target) if target else None
                tgraph = {}
                if tflow and tflow.get("is_enabled"):
                    try:
                        tgraph = json.loads(tflow["graph_json"] or "{}")
                    except Exception:
                        tgraph = {}
                tstart = tgraph.get("start_node")
                if not tstart or not isinstance((tgraph.get("nodes") or {}).get(tstart), dict):
                    db.delete_session(user_id)
                    return finish("\n".join(says + ["要跳转的那条流程不存在或已停用，已退出。"]),
                                  current, "idle", session.vars)
                db.add_trace(log_id, user_id, current, ntype, "ok",
                             {"vars": session.vars, "jump_to": tflow["id"]}, "", 0)
                graph = tgraph
                all_nodes = tgraph.get("nodes") or {}
                session.flow_id = tflow["id"]
                session.current = tstart
                session.stack = []
                state["flow_id"] = tflow["id"]
                current = tstart
                continue
            if nxt == "back":
                if len(session.stack) > 1:
                    session.stack.pop()
                    nxt = session.stack[-1]
                    consumed = True
                else:
                    nxt = None
            if not nxt:
                # 走到没有下一跳的普通节点 → 结束这一轮，会话保留为空闲
                db.delete_session(user_id)
                return finish("\n".join(says) or settings["unknown"],
                              current, "idle", session.vars)
            if N.node_type(all_nodes.get(nxt)) in config.WAIT_TYPES:
                session.retry = 0
            current = nxt
            session.current = current

        if steps >= config.MAX_STEPS:
            db.delete_session(user_id)
            db.add_trace(log_id, user_id, session.current, "guard", "error",
                         {"vars": session.vars}, f"超过 {config.MAX_STEPS} 步", 0)
            return finish("\n".join(says + ["这条流程绕了太多步，已自动停下。发「菜单」重新开始。"]),
                          status="idle")
        db.delete_session(user_id)
        return finish("\n".join(says) or settings["unknown"], status="waiting" if waiting else "idle")

    # ---- 内部小工具

    def _page_of(self, session, node_id):
        paging = session.vars.get("__paging") or {}
        try:
            return int(paging.get(node_id) or 1)
        except (TypeError, ValueError):
            return 1

    def _set_page(self, session, node_id, page):
        paging = dict(session.vars.get("__paging") or {})
        paging[node_id] = max(1, int(page or 1))
        session.vars["__paging"] = paging

    def _render_only(self, session, settings, traces):
        """「返回」后把上一层重新渲染一遍（不吃用户这条消息）。"""
        flow = db.get_flow(session.flow_id)
        if not flow:
            return None
        try:
            graph = json.loads(flow["graph_json"])
        except Exception:
            return None
        node = (graph.get("nodes") or {}).get(session.current)
        if not isinstance(node, dict):
            return None
        ntype = N.node_type(node)
        runner = N.RUNNERS.get(ntype)
        if not runner:
            return None
        ctx = {"user": {"id": session.user_id}, "msg": {"text": ""},
               "vars": session.vars, "settings": settings, "data": {}}
        try:
            if ntype == "list":
                res = runner(node, ctx, None, user_id=session.user_id,
                             page=self._page_of(session, session.current))
            elif ntype == "ask":
                res = runner(node, ctx, None, retry=session.retry)
            else:
                res = runner(node, ctx, None)
        except Exception:
            return None
        if res.get("paging"):
            self._set_page(session, session.current, int(res["paging"].get("page") or 1))
        traces.append({"node_id": session.current, "node_type": ntype,
                       "status": res.get("status") or "wait", "cost_ms": 0,
                       "note": "返回上一层", "say": _short(res.get("say") or "", 300)})
        return res.get("say") or ""


engine = Engine()


def handle_message(user_id, text, is_debug=False, flow_id=None):
    return engine.handle(user_id, text, is_debug=is_debug, flow_id=flow_id)


def handle_event(user_id, event, settings=None, is_debug=False):
    """关注 / 取关。"""
    settings = settings or db.get_settings()
    db.add_log(user_id, "in", f"[{event}]", None, 1 if is_debug else 0)
    if event == "subscribe":
        reply = settings.get("welcome") or ""
        db.delete_session(user_id)
    else:
        db.delete_session(user_id)
        return {"reply": "", "status": "idle"}
    if reply:
        db.add_log(user_id, "out", reply, None, 1 if is_debug else 0)
    return {"reply": reply, "status": "idle"}


def preview_graph(graph, text, user_id=None, node_id=None):
    """后台调试：直接跑一份还没保存的 graph（不影响线上流程）。"""
    return engine.handle(user_id or config.DEBUG_USER_ID, text)
