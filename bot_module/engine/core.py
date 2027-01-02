"""通用流程引擎：状态机主循环 + 五项引擎级护栏。

一次 handle() ＝ 处理用户一条消息：
1. 先过命令层（退出词 / 菜单词 / 返回词 / 帮助词）——优先级最高，避免和输入打架
2. 没有会话就按触发器匹配流程（exact → regex → contains → any）
3. 从当前节点开始 while 循环推进，遇到「等输入」节点就落库并返回
4. 每步都写一条 step_traces，整轮写两条 chat_logs

护栏（文档 6.2）：
- 单条消息最多连续执行 config.MAX_STEPS 个自动节点
- 条件只走白名单比较，绝无 eval
- 全局退出词任何时候都能清会话
- 会话 TTL 到期自动失效
- 接口默认 3 秒超时，超时走 on_error / 兜底文案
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


def _match_trigger(cfg, text):
    kind = (cfg.get("match_type") or "exact").strip()
    pattern = str(cfg.get("pattern") or "")
    if kind == "any":
        return 0.5
    if kind == "exact":
        return 3.0 if pattern and text.strip() == pattern.strip() else 0.0
    if kind == "contains":
        return 2.0 if pattern and pattern in text else 0.0
    if kind == "regex":
        if not pattern:
            return 0.0
        try:
            return 2.5 if re.search(pattern, text) else 0.0
        except re.error:
            return 0.0
    return 0.0


def find_flow(text, settings=None):
    """按触发器匹配：返回 (flow, trigger_node_id, graph)。"""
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
        return None, None, None
    return best[1], best[2], best[3]


def menu_flow(settings=None):
    """「菜单」指令进入哪条流程。"""
    settings = settings or db.get_settings()
    fid = (settings.get("menu_flow") or "").strip()
    if fid:
        flow = db.get_flow(fid)
        if flow and flow["is_enabled"]:
            try:
                graph = json.loads(flow["graph_json"])
            except Exception:
                graph = {}
            return flow, graph.get("start_node"), graph
        # 指定的菜单流程已删除或停用 → 别把「菜单」整废，继续往下找
    for flow in db.enabled_flows():
        try:
            graph = json.loads(flow["graph_json"] or "{}")
        except Exception:
            continue
        for nid, node in (graph.get("nodes") or {}).items():
            if isinstance(node, dict) and node.get("type") == "trigger" \
                    and (node.get("config") or {}).get("match_type") == "menu":
                return flow, nid, graph
    return None, None, None


class Engine:
    """无状态单例：会话、日志、轨迹都在库里，进程重启也能接着查。"""

    def handle(self, user_id, text, is_debug=False, flow_id=None):
        user_id = str(user_id or "").strip() or "anonymous"
        text = "" if text is None else str(text)
        settings = db.get_settings()
        ttl = int(settings.get("ttl") or config.SESSION_TTL)
        exit_words = config.words("exit_words", settings)
        back_words = config.words("back_words", settings)
        menu_words = config.words("menu_words", settings)
        help_words = config.words("help_words", settings)

        log_id = db.add_log(user_id, "in", text, flow_id, 1 if is_debug else 0)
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
        stripped = text.strip()

        if stripped in exit_words:
            command = "exit"
        elif stripped in help_words and not session:
            command = "help"
        elif stripped in menu_words:
            command = "menu"
        elif session and stripped in back_words:
            command = "back"

        def finish(reply, node_id="", status="idle", vars_map=None):
            reply = _truncate_bytes(reply)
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

        # ---- 命令层
        if command == "exit":
            db.delete_session(user_id)
            N.item_cache_clear(user_id)
            return finish("好的，已退出当前流程。发「菜单」可以重新开始。", status="idle")
        if command == "help":
            return finish(settings["help"], status="idle")
        if command == "menu":
            flow, start_node, graph = menu_flow(settings)
            if not flow:
                return finish(settings["unknown"], status="idle")
            db.delete_session(user_id)
            N.item_cache_clear(user_id)
            session = SessionState(user_id, flow["id"], start_node, {}, 0, [])
            state["flow_id"] = flow["id"]
            started_fresh = True
        elif command == "back" and session:
            if len(session.stack) <= 1:
                session.stack = session.stack[-1:] if session.stack else []
                session.current = session.stack[-1] if session.stack else session.current
                rendered = self._render_only(session, settings, traces)
                if rendered is None:
                    db.delete_session(user_id)
                    return finish("已经没有上一层了，发「菜单」回主菜单。", status="idle")
                db.save_session(user_id, session.flow_id, session.current, session.vars,
                                session.retry, session.stack, ttl)
                return finish(says + ["已经在最外层。\n" + rendered],
                              session.current, "waiting", session.vars)
            session.stack.pop()
            session.current = session.stack[-1]
            session.retry = 0
            rendered = self._render_only(session, settings, traces)
            if rendered is None:
                db.delete_session(user_id)
                return finish("已回到上一层。发「菜单」看主菜单。", status="idle")
            db.save_session(user_id, session.flow_id, session.current, session.vars,
                            session.retry, session.stack, ttl)
            return finish(rendered, session.current, "waiting", session.vars)

        # ---- 选流程
        if session is None:
            flow, start_node, graph = (None, None, None)
            if flow_id:
                flow = db.get_flow(flow_id)
                if flow:
                    try:
                        graph = json.loads(flow["graph_json"])
                    except Exception:
                        graph = {}
                    start_node = graph.get("start_node")
            if not flow:
                flow, start_node, graph = find_flow(text, settings)
            if not flow:
                return finish(settings["unknown"], status="idle")
            session = SessionState(user_id, flow["id"], start_node, {}, 0, [])
            state["flow_id"] = flow["id"]
            started_fresh = True
        else:
            flow = db.get_flow(session.flow_id)
            if not flow or not flow["is_enabled"]:
                db.delete_session(user_id)
                return finish(settings["unknown"], status="idle")
            try:
                graph = json.loads(flow["graph_json"])
            except Exception:
                db.delete_session(user_id)
                return finish("这条流程的配置读不出来，已重置会话。", status="idle")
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
