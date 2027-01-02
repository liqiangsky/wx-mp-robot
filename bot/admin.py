"""后台管理页：规则、文案、功能节点预览、会话调试、连接测试。"""
import hashlib
import hmac
import html
import json
import re
import secrets
import threading
import time
from datetime import timedelta

from flask import Blueprint, jsonify, redirect, request, session as flask_session, url_for

from . import config, dispatch, fetch, render, runners, session, store

bp = Blueprint("admin", __name__)

# 后台"测试对话"用的固定 openid：保留会话，才能连续验证下钻与翻页
ADMIN_TEST_OPENID = "admin:test"

# ---------------------------------------------------------------- 登录限流

_login_lock = threading.Lock()
_login_state = {}
LOGIN_MAX_FAILS = 5


def client_ip():
    return request.remote_addr or "-"


def login_wait_seconds(ip):
    with _login_lock:
        st = _login_state.get(ip)
        return 0 if not st else max(0, int(st["until"] - time.time()))


def login_record_fail(ip):
    with _login_lock:
        st = _login_state.setdefault(ip, {"fails": 0, "until": 0})
        st["fails"] += 1
        if st["fails"] >= LOGIN_MAX_FAILS:
            st["until"] = time.time() + min(300, 30 * (st["fails"] - LOGIN_MAX_FAILS + 1))
        if len(_login_state) > 500:
            now = time.time()
            for k in [k for k, v in _login_state.items() if v["until"] < now and v["fails"] < LOGIN_MAX_FAILS]:
                _login_state.pop(k, None)


def login_reset(ip):
    with _login_lock:
        _login_state.pop(ip, None)


def admin_password_hash():
    try:
        return json.loads(config.ADMIN_FILE.read_text(encoding="utf-8")).get("password_hash")
    except Exception:
        return None


def set_admin_password(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    config.ADMIN_FILE.write_text(json.dumps({"password_hash": f"{salt}${digest.hex()}"}), encoding="utf-8")


def check_admin_password(password):
    stored = admin_password_hash()
    if not stored or "$" not in stored:
        return False
    salt, expect = stored.split("$", 1)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return hmac.compare_digest(digest.hex(), expect)


def csrf_token():
    if "csrf" not in flask_session:
        flask_session["csrf"] = secrets.token_hex(16)
    return flask_session["csrf"]


def csrf_ok():
    return hmac.compare_digest(request.form.get("csrf", ""), flask_session.get("csrf", ""))


def esc(s):
    return html.escape(str(s), quote=True)


# ---------------------------------------------------------------- 页面骨架

ADMIN_CSS = """
:root{
  --green:#07c160; --green-dark:#06a852; --green-soft:#e8f8f0; --green-line:#b9ebd2;
  --bg:#f4f6f9; --card:#ffffff; --line:#ebedf1; --line-strong:#dfe3ea;
  --text:#1d2129; --text-2:#4e5969; --muted:#86909c; --muted-2:#a9b2c0;
  --blue:#1668dc; --blue-soft:#e8f1ff;
  --orange:#d46b08; --orange-soft:#fff3e6;
  --purple:#722ed1; --purple-soft:#f4ebff;
  --red:#f53f3f; --red-soft:#ffece8;
  --radius:14px; --radius-sm:9px;
  --shadow-sm:0 1px 2px rgba(29,33,41,.05);
  --shadow:0 6px 20px -10px rgba(29,33,41,.14), 0 2px 6px rgba(29,33,41,.05);
  --shadow-lg:0 24px 60px -20px rgba(29,33,41,.35);
  --sidebar-w:232px;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif;
  background:var(--bg);color:var(--text);margin:0;font-size:14px;line-height:1.6;-webkit-font-smoothing:antialiased}
h1,h2,h3,h4{margin:0;font-weight:650;color:var(--text)}
a{color:var(--green-dark);text-decoration:none}
button{font-family:inherit;cursor:pointer;border:1px solid transparent;border-radius:var(--radius-sm);
  background:var(--green);color:#fff;padding:8px 16px;font-size:13.5px;font-weight:550;white-space:nowrap;
  transition:background .15s,border-color .15s,box-shadow .15s,transform .05s;display:inline-flex;align-items:center;gap:6px;justify-content:center}
button:hover{background:var(--green-dark)}
button:active{transform:translateY(1px)}
button:focus-visible{outline:3px solid rgba(7,193,96,.25);outline-offset:1px}
button.ghost{background:var(--green-soft);color:var(--green-dark);border-color:transparent}
button.ghost:hover{background:#d8f2e4}
button.grey{background:#f2f4f7;color:var(--text-2);border-color:var(--line)}
button.grey:hover{background:#e9edf2}
button.danger{background:var(--red-soft);color:var(--red)}
button.danger:hover{background:#ffd9d2}
button.sm{padding:5px 11px;font-size:12.5px;border-radius:8px}
button.icon-btn{padding:6px 9px}
button:disabled{opacity:.55;cursor:not-allowed}
input[type=text],input[type=password],input[type=number],input[type=search],select,textarea{
  width:100%;padding:9px 12px;border:1px solid var(--line-strong);border-radius:var(--radius-sm);
  font-size:13.5px;font-family:inherit;color:var(--text);background:#fff;margin:4px 0 10px;
  transition:border-color .15s,box-shadow .15s}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--green);box-shadow:0 0 0 3px rgba(7,193,96,.14)}
textarea{min-height:78px;resize:vertical;line-height:1.65}
textarea.code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px;min-height:120px;line-height:1.6}
label{font-size:13px;color:var(--text-2);font-weight:550;display:block;margin-top:10px}
.muted{color:var(--muted);font-size:12.5px}
.hint{color:var(--muted);font-size:12px;margin:3px 0 8px;line-height:1.65;font-weight:400}
.code-inline{font-family:ui-monospace,Menlo,Consolas,monospace;background:#f2f4f7;border-radius:5px;padding:1px 6px;font-size:12px;color:var(--green-dark)}

/* ---------- 骨架 / 侧边导航 ---------- */
.shell{min-height:100vh}
.sidebar{position:fixed;top:0;left:0;bottom:0;width:var(--sidebar-w);background:#fff;border-right:1px solid var(--line);
  display:flex;flex-direction:column;padding:18px 14px;z-index:60}
.brand{display:flex;align-items:center;gap:10px;padding:4px 8px 16px;border-bottom:1px solid var(--line);margin-bottom:12px}
.brand-logo{width:36px;height:36px;border-radius:11px;background:linear-gradient(135deg,#12d16b,#06a852);
  display:flex;align-items:center;justify-content:center;color:#fff;flex:none;box-shadow:0 6px 14px -6px rgba(7,193,96,.7)}
.brand-name{font-size:15px;font-weight:700;line-height:1.3}
.brand-sub{font-size:11px;color:var(--muted);font-weight:400}
.nav{display:flex;flex-direction:column;gap:3px;flex:1}
.nav-item{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;color:var(--text-2);
  font-size:13.5px;font-weight:550;cursor:pointer;transition:background .15s,color .15s;user-select:none}
.nav-item svg{width:17px;height:17px;flex:none;stroke:currentColor;fill:none;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.nav-item:hover{background:#f4f7f6;color:var(--text)}
.nav-item.active{background:var(--green-soft);color:var(--green-dark)}
.nav-item.active svg{stroke:var(--green-dark)}
.side-foot{border-top:1px solid var(--line);padding-top:12px;display:flex;flex-direction:column;gap:9px}
.side-foot form{margin:0}
.side-foot button{width:100%;background:#f2f4f7;color:var(--text-2);border-color:var(--line)}
.side-foot button:hover{background:#e9edf2}
.version{text-align:center;font-size:11.5px;color:var(--muted-2)}
.main{margin-left:var(--sidebar-w);min-width:0}
.content{max-width:1200px;margin:0 auto;padding:30px 34px 70px}
.section{scroll-margin-top:24px;margin-bottom:26px}
.section-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;margin-bottom:14px;flex-wrap:wrap}
.section-title{font-size:19px;font-weight:700;display:flex;align-items:center;gap:9px}
.section-title .bar{width:4px;height:18px;border-radius:3px;background:var(--green)}
.section-desc{color:var(--muted);font-size:12.5px;margin-top:3px}
.grid-2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px;align-items:start}
.grid-side{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(320px,.85fr);gap:16px;align-items:start}
@media(max-width:1180px){.grid-side{grid-template-columns:1fr}.grid-2{grid-template-columns:1fr}}

/* ---------- 卡片 / 工具栏 ---------- */
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:20px;
  box-shadow:var(--shadow-sm);margin:0 0 16px}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:6px;flex-wrap:wrap}
.card-title{font-size:15.5px;font-weight:650;display:flex;align-items:center;gap:8px}
.card-actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.search-box{position:relative;flex:1;min-width:200px;max-width:380px}
.search-box svg{position:absolute;left:11px;top:50%;transform:translateY(-50%);width:15px;height:15px;stroke:var(--muted-2);fill:none;stroke-width:2}
.search-box input{margin:0;padding-left:34px}
.filters{display:flex;gap:6px;flex-wrap:wrap}
.filters button{background:#f2f4f7;color:var(--text-2);border:1px solid transparent;padding:7px 13px;font-size:12.5px;border-radius:20px}
.filters button:hover{background:#e7ebf0}
.filters button.active{background:var(--green);color:#fff;box-shadow:0 4px 10px -4px rgba(7,193,96,.6)}
.select-inline{width:auto;margin:0;padding:8px 12px;font-size:13px}

/* ---------- 表格 ---------- */
.table-wrap{overflow-x:auto;border:1px solid var(--line);border-radius:12px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:var(--muted);font-weight:600;padding:11px 13px;background:#fafbfc;border-bottom:1px solid var(--line);white-space:nowrap;font-size:12.5px}
td{padding:11px 13px;border-bottom:1px solid #f2f4f7;vertical-align:middle}
tbody tr:last-child td{border-bottom:none}
tbody tr{transition:background .12s}
tbody tr:hover td{background:#fafdfb}
.kw{font-weight:650;word-break:break-all;color:var(--text)}
.tag{display:inline-block;padding:2.5px 9px;border-radius:20px;font-size:11.5px;font-weight:550;white-space:nowrap;line-height:1.6}
.tag-exact{background:var(--blue-soft);color:var(--blue)}
.tag-contains{background:var(--orange-soft);color:var(--orange)}
.tag-regex{background:var(--purple-soft);color:var(--purple)}
.tag-goto{background:var(--green-soft);color:var(--green-dark)}
.summary{color:var(--text-2);max-width:440px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ops{display:flex;gap:6px;justify-content:flex-end}
.ops button{padding:5px 11px;font-size:12.5px}
.switch{position:relative;width:40px;height:22px;flex:none;display:inline-block}
.switch input{opacity:0;width:0;height:0;margin:0}
.slider{position:absolute;inset:0;background:#c9d0da;border-radius:22px;cursor:pointer;transition:.2s}
.slider:before{content:'';position:absolute;width:16px;height:16px;left:3px;top:3px;background:#fff;border-radius:50%;transition:.2s;box-shadow:0 1px 3px rgba(0,0,0,.25)}
.switch input:checked + .slider{background:var(--green)}
.switch input:checked + .slider:before{transform:translateX(18px)}
.footer{color:var(--muted);font-size:12.5px;padding:12px 2px 0}
.node-id{font-family:ui-monospace,Menlo,Consolas,monospace;color:var(--green-dark);font-weight:650;white-space:nowrap;font-size:12.5px}
.type-badge{display:inline-block;padding:3px 10px;border-radius:20px;font-size:11.5px;font-weight:550;white-space:nowrap}
.t-menu{background:var(--blue-soft);color:var(--blue)}
.t-options{background:var(--green-soft);color:var(--green-dark)}
.t-collect{background:var(--orange-soft);color:var(--orange)}
.t-query{background:var(--purple-soft);color:var(--purple)}
.t-text{background:#f2f4f7;color:var(--text-2)}
.node-table td{font-size:13px}
.empty-row{text-align:center;color:var(--muted);padding:34px 10px !important}

/* ---------- 表单 ---------- */
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:0 14px}
@media(max-width:680px){.grid2{grid-template-columns:1fr}}
.fld{margin-bottom:4px}
.fld > label{margin-top:12px}
.sec-title{font-size:13px;font-weight:700;color:var(--text);margin:18px 0 4px;padding-left:9px;border-left:3px solid var(--green);line-height:1.3}
.sec-title:first-child{margin-top:4px}
#nfFields label{display:block;margin-top:11px;font-size:13px;color:var(--text-2);font-weight:550}
#nfFields input[type=text],#nfFields input[type=number],#nfFields select,#nfFields textarea{margin:5px 0 7px}
.mi-row{display:flex;gap:8px;margin-bottom:8px;align-items:center}
.mi-row input{margin:0}
.mi-row .mi-key{width:58px;flex:none}
.mi-row .mi-label{flex:1 1 130px;min-width:110px}
.mi-row .mi-next{flex:1 1 140px;min-width:130px}
.mi-row button{flex:none;padding:8px 11px}

/* ---------- 芯片变量 ---------- */
.chip-bar{background:#f8faf9;border:1px dashed var(--green-line);border-radius:11px;padding:9px 11px;margin:12px 0 4px}
.chip-bar-title{font-size:12px;color:var(--muted);margin-bottom:7px;display:flex;align-items:center;gap:6px}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{background:#fff;border:1px solid var(--line-strong);color:var(--text-2);border-radius:7px;
  padding:3px 9px;font-size:11.5px;font-family:ui-monospace,Menlo,Consolas,monospace;cursor:pointer;transition:all .13s}
.chip:hover{border-color:var(--green);color:var(--green-dark);background:var(--green-soft)}
.chip.group{font-family:inherit;font-weight:600;background:var(--green-soft);border-color:var(--green-line);color:var(--green-dark)}

/* ---------- 示例抓取 / 字段选择 ---------- */
.sample-box{border:1px solid var(--line);border-radius:11px;padding:12px;margin:8px 0 10px;background:#fcfdfd}
.sample-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.sample-status{font-size:12.5px;color:var(--muted);flex:1;min-width:120px}
.sample-status.ok{color:var(--green-dark)}
.sample-status.err{color:var(--red)}
.field-grid{display:grid;grid-template-columns:1fr 1fr;gap:0 12px;margin-top:8px}
@media(max-width:680px){.field-grid{grid-template-columns:1fr}}
.sample-json{margin-top:9px}
.sample-json pre{background:#0f172a;color:#d7e3f4;border-radius:9px;padding:11px;font-size:11.5px;line-height:1.55;
  max-height:200px;overflow:auto;white-space:pre-wrap;word-break:break-all;margin:6px 0 0}
.spin{width:13px;height:13px;border:2px solid rgba(255,255,255,.45);border-top-color:#fff;border-radius:50%;
  display:inline-block;animation:spin .7s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}

/* ---------- 弹窗 ---------- */
.modal-bg{display:none;position:fixed;inset:0;background:rgba(20,26,38,.5);backdrop-filter:blur(3px);
  z-index:100;align-items:flex-start;justify-content:center;padding:40px 18px;overflow-y:auto}
.modal-bg.open{display:flex}
.modal{background:#fff;border-radius:18px;width:620px;max-width:100%;box-shadow:var(--shadow-lg);
  padding:0;overflow:hidden;animation:pop .18s ease-out}
.modal.modal-lg{width:960px}
@keyframes pop{from{opacity:0;transform:translateY(14px) scale(.985)}to{opacity:1;transform:none}}
.modal-head{display:flex;align-items:center;justify-content:space-between;padding:18px 22px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#fff;z-index:2}
.modal-title{font-size:16.5px;font-weight:700}
.modal-close{background:#f2f4f7;color:var(--text-2);width:32px;height:32px;padding:0;border-radius:9px;font-size:17px;line-height:1}
.modal-close:hover{background:#e7ebf0}
.modal-body{padding:18px 22px;max-height:calc(100vh - 200px);overflow-y:auto}
.modal-foot{display:flex;justify-content:flex-end;gap:10px;padding:14px 22px;border-top:1px solid var(--line);background:#fafbfc;position:sticky;bottom:0}
.modal-grid{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:22px;align-items:start}
@media(max-width:900px){.modal-grid{grid-template-columns:1fr}.preview-col{position:static !important}}
.preview-col{position:sticky;top:0}
.preview-phone{border:1px solid var(--line-strong);border-radius:20px;overflow:hidden;background:#ededed;box-shadow:var(--shadow-sm)}
.preview-bar{background:#fff;padding:10px 14px;font-size:12.5px;font-weight:650;text-align:center;border-bottom:1px solid var(--line);color:var(--text-2)}
.preview-screen{padding:14px 12px;min-height:220px;max-height:460px;overflow-y:auto;background:
  linear-gradient(#eef2f5,#e9edf1)}
.bubble{background:#fff;border-radius:4px 14px 14px 14px;padding:10px 12px;font-size:13px;line-height:1.65;
  white-space:pre-wrap;word-break:break-word;color:var(--text);box-shadow:0 1px 2px rgba(0,0,0,.06);margin-bottom:8px}
.bubble.user{background:var(--green);color:#fff;border-radius:14px 4px 14px 14px;margin-left:auto;max-width:88%;width:fit-content}
.preview-empty{color:var(--muted);font-size:12.5px;text-align:center;padding:40px 10px;line-height:1.8}
.preview-vars{margin-top:10px}
.preview-vars textarea{min-height:52px;font-size:11.5px;font-family:ui-monospace,Menlo,Consolas,monospace}

/* 类型选择卡片 */
.type-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(128px,1fr));gap:8px;margin:6px 0 4px}
@media(max-width:680px){.type-cards{grid-template-columns:repeat(2,1fr)}}
.type-card{flex-direction:column;gap:4px;padding:11px 8px;background:#fff;border:1.5px solid var(--line-strong);
  color:var(--text-2);border-radius:12px;font-size:12.5px;font-weight:550;line-height:1.3;overflow:hidden;min-width:0}
.type-card svg{width:20px;height:20px;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.type-card:hover{border-color:var(--green);color:var(--green-dark);background:#fafdfb}
.type-card.active{border-color:var(--green);background:var(--green-soft);color:var(--green-dark);box-shadow:0 4px 12px -6px rgba(7,193,96,.7)}
.type-card:disabled{opacity:.6;cursor:not-allowed}
.type-card .tc-hint{font-size:11px;font-weight:400;color:var(--muted);line-height:1.45;margin-top:1px}
.type-card.active .tc-hint{color:var(--green-dark);opacity:.85}

/* 步骤向导 */
.guide{background:linear-gradient(180deg,#f2fbf6,#f8fdfa);border:1px solid var(--green-line);border-radius:12px;
  padding:11px 13px;margin:10px 0 6px;font-size:12.5px;color:var(--text-2);line-height:1.75}
.guide b{color:var(--green-dark);font-weight:650}
.guide .step{display:block;margin-top:2px}
.guide .step:first-of-type{margin-top:0}

/* 分页方式卡片 */
.pg-cards{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:6px 0 8px}
@media(max-width:680px){.pg-cards{grid-template-columns:1fr}}
.pg-card{display:flex;flex-direction:column;gap:3px;align-items:flex-start;text-align:left;padding:10px 12px;
  background:#fff;border:1.5px solid var(--line-strong);color:var(--text-2);border-radius:11px;font-size:12.5px;font-weight:600}
.pg-card .pc-hint{font-size:11px;font-weight:400;color:var(--muted);line-height:1.5}
.pg-card:hover{border-color:var(--green);color:var(--green-dark)}
.pg-card.active{border-color:var(--green);background:var(--green-soft);color:var(--green-dark)}
.pg-card.active .pc-hint{color:var(--green-dark);opacity:.85}

/* 字段勾选 */
.pick-grid{display:flex;flex-wrap:wrap;gap:7px;margin:2px 0 4px}
.pick{display:inline-flex;align-items:center;gap:5px;padding:6px 10px;border:1px solid var(--line-strong);
  border-radius:8px;background:#fff;font-size:12.5px;color:var(--text-2);cursor:pointer;font-family:ui-monospace,Menlo,Consolas,monospace}
.pick:hover{border-color:var(--green)}
.pick input{width:13px;height:13px;margin:0;accent-color:var(--green)}
.pick.on{border-color:var(--green);background:var(--green-soft);color:var(--green-dark)}

/* ---------- 测试 / 会话 ---------- */
.test-result{white-space:pre-wrap;word-break:break-all;background:#f7f9fb;border:1px solid var(--line);
  border-radius:10px;padding:12px;font-size:12.5px;min-height:52px;line-height:1.7;color:var(--text-2);font-family:ui-monospace,Menlo,Consolas,monospace}
.session-item{padding:8px 10px;border-radius:9px;background:#f7f9fb;margin-bottom:7px;font-size:12.5px;color:var(--text-2);
  display:flex;justify-content:space-between;gap:8px;align-items:center}
.session-item .sid{font-family:ui-monospace,Menlo,Consolas,monospace;color:var(--green-dark);font-weight:600}
details.card{padding:0;overflow:hidden}
details.card summary{cursor:pointer;font-weight:650;font-size:14.5px;padding:18px 20px;list-style:none;display:flex;align-items:center;justify-content:space-between}
details.card summary::-webkit-details-marker{display:none}
details.card summary::after{content:'+';font-size:18px;color:var(--muted);font-weight:400;transition:transform .2s}
details.card[open] summary::after{transform:rotate(45deg)}
details.card .details-body{padding:0 20px 18px}
.login-wrap{max-width:430px;margin:9vh auto;padding:0 18px}
.login-wrap .card{padding:28px 26px}
.login-logo{width:52px;height:52px;border-radius:15px;background:linear-gradient(135deg,#12d16b,#06a852);
  display:flex;align-items:center;justify-content:center;margin:0 auto 16px;box-shadow:0 12px 26px -10px rgba(7,193,96,.8)}
.login-title{text-align:center;font-size:20px;margin-bottom:6px}
.login-sub{text-align:center;color:var(--muted);font-size:13px;margin-bottom:18px}
.login-wrap button{width:100%;padding:11px;font-size:14.5px;margin-top:6px}

/* ---------- Toast ---------- */
#toast{position:fixed;top:22px;left:50%;transform:translateX(-50%) translateY(-12px);z-index:300;
  background:rgba(29,33,41,.94);color:#fff;padding:11px 20px;border-radius:11px;font-size:13.5px;
  opacity:0;pointer-events:none;transition:all .25s;max-width:min(90vw,560px);box-shadow:var(--shadow-lg);text-align:center}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}

/* ---------- 响应式 ---------- */
@media(max-width:1024px){
  .sidebar{position:static;width:100%;flex-direction:row;align-items:center;padding:10px 14px;gap:12px;overflow-x:auto}
  .brand{border-bottom:none;margin-bottom:0;padding:0;flex:none}
  .brand-sub{display:none}
  .nav{flex-direction:row;flex:none}
  .nav-item{padding:8px 12px;white-space:nowrap}
  .side-foot{border-top:none;padding-top:0;flex-direction:row;align-items:center;flex:none;margin-left:auto}
  .side-foot button{width:auto}
  .version{display:none}
  .main{margin-left:0}
  .content{padding:20px 14px 50px}
  .modal-bg{padding:18px 10px}
  .modal-body{padding:16px}
  .modal-head,.modal-foot{padding:14px 16px}
}

/* ---------- 补充：登录页 / 高级折叠 / 会话列表 ---------- */
.login-wrap h1{text-align:center;font-size:21px;margin-bottom:8px}
.login-wrap .muted{text-align:center;display:block;margin-bottom:14px;line-height:1.7}
.adv{border:1px solid var(--line);border-radius:11px;background:#fafbfc;margin-top:14px}
.adv summary{padding:10px 13px;font-size:13px;font-weight:600;color:var(--text-2);cursor:pointer;
  list-style:none;display:flex;align-items:center;justify-content:space-between;user-select:none}
.adv summary::-webkit-details-marker{display:none}
.adv summary::after{content:'+';font-size:17px;color:var(--muted);font-weight:400;line-height:1}
.adv[open] summary::after{content:'−'}
.adv-body{padding:2px 13px 13px;border-top:1px dashed var(--line)}
#sessionList .muted{background:#f7f9fb;border:1px solid #f0f2f5;border-radius:8px;padding:7px 10px;
  margin-bottom:6px;font-size:12px;color:var(--text-2);word-break:break-all}
#problemsBar{margin:6px 0 12px}
#problemsBar .muted{padding:8px 12px;border-radius:9px;background:#fafbfc;border:1px solid var(--line)}
#problemsBar .muted[style*="e5484d"],#problemsBar .muted[style*="e5484d"] *{background:var(--red-soft);border-color:#fdcdc5;color:var(--red)}
.preview-col label{margin-top:0;font-size:12px}
.preview-col textarea{margin-top:5px}
.sample-box .field-grid .fld label{margin-top:8px}
.card-head .card-title .tag{font-weight:600}
.section .card{margin-bottom:0}
.section + .section{margin-top:22px}
#sec-test .card{height:100%}
.modal-body .fld:last-child{margin-bottom:0}

/* ================================================================
   Apple 玻璃拟态皮肤（覆盖层）
   ================================================================ */
:root{
  --bg:#eef1f6;
  --card:rgba(255,255,255,.72);
  --line:rgba(16,24,40,.07); --line-strong:rgba(16,24,40,.12);
  --text:#111827; --text-2:#4b5563; --muted:#8a94a6; --muted-2:#aeb6c4;
  --radius:20px; --radius-sm:13px;
  --shadow-sm:0 1px 2px rgba(16,24,40,.04);
  --shadow:0 12px 34px -18px rgba(16,24,40,.22), 0 2px 8px rgba(16,24,40,.04);
  --shadow-lg:0 40px 90px -30px rgba(16,24,40,.42);
  --sidebar-w:248px;
  --green:#07c160; --green-dark:#05a750; --green-soft:rgba(7,193,96,.10); --green-line:rgba(7,193,96,.26);
}
body{
  background:#eef1f6;
  letter-spacing:.002em;
}
body:before{
  content:'';position:fixed;inset:0;z-index:-1;pointer-events:none;
  background:
    radial-gradient(900px 520px at 8% -8%,rgba(7,193,96,.16),transparent 62%),
    radial-gradient(760px 460px at 96% 4%,rgba(96,165,250,.18),transparent 60%),
    radial-gradient(800px 600px at 60% 108%,rgba(167,139,250,.13),transparent 62%);
}
.sidebar{background:rgba(255,255,255,.9);
  border-right:1px solid rgba(255,255,255,.7);box-shadow:1px 0 0 rgba(16,24,40,.05),0 10px 30px -24px rgba(16,24,40,.4)}
.nav-item{border-radius:12px;transition:background .18s,color .18s,transform .18s}
.nav-item:hover{background:rgba(255,255,255,.8)}
.nav-item.active{background:#fff;color:var(--green-dark);box-shadow:0 6px 18px -10px rgba(7,193,96,.55)}
.card,details.card{background:rgba(255,255,255,.88);
  border:1px solid rgba(255,255,255,.9);border-radius:var(--radius);
  box-shadow:0 1px 2px rgba(16,24,40,.04),0 18px 40px -28px rgba(16,24,40,.35)}
.section-title{font-size:19px;letter-spacing:-.01em}
.section-title .bar{background:linear-gradient(180deg,#12d16b,#05a750);border-radius:2px}
button{border-radius:12px;box-shadow:none;letter-spacing:.01em}
button.ghost{background:rgba(7,193,96,.1);color:var(--green-dark)}
button.ghost:hover{background:rgba(7,193,96,.16)}
button.grey{background:rgba(255,255,255,.9);border-color:var(--line-strong)}
button.grey:hover{background:#fff}
input[type=text],input[type=password],input[type=number],input[type=search],select,textarea{
  border-radius:12px;background:rgba(255,255,255,.95);border-color:var(--line-strong);padding:10px 13px}
textarea.code,.test-result{border-radius:14px;background:rgba(255,255,255,.7)}
.modal-bg{background:rgba(20,26,38,.3)}
.modal{background:rgba(252,253,255,.99) !important;
  border:1px solid rgba(255,255,255,.9);border-radius:24px !important;
  box-shadow:0 40px 90px -30px rgba(16,24,40,.45) !important}
.modal-head{border-bottom:1px solid var(--line)}
.modal-title{letter-spacing:-.01em}
table{border-collapse:separate;border-spacing:0}
.node-table th{background:transparent}
.adv{background:rgba(255,255,255,.62);border-radius:14px}
.type-card,.pg-card{border-radius:16px;background:rgba(255,255,255,.9)}
.type-card.active,.pg-card.active{background:rgba(7,193,96,.1);box-shadow:0 10px 24px -16px rgba(7,193,96,.8)}
.guide{border-radius:16px;background:linear-gradient(180deg,rgba(7,193,96,.07),rgba(255,255,255,.6))}
.chip{border-radius:9px;background:rgba(255,255,255,.92)}
.chip-bar{background:rgba(255,255,255,.6);border-radius:16px}
.preview-phone{border-radius:22px;background:rgba(255,255,255,.78)}
.preview-screen{border-radius:16px}
.preview-bar{background:rgba(246,247,250,.8)}

/* ---------- 竖向步骤流 ---------- */
.flow{position:relative;padding:6px 2px 4px}
.flow-empty{text-align:center;padding:40px 18px;color:var(--muted)}
.flow-empty .fe-ico{font-size:34px;line-height:1}
.flow-empty h3{font-size:17px;margin:12px 0 6px;color:var(--text)}
.flow-empty p{font-size:13px;margin:0 0 16px}
.flow-step{position:relative;padding-left:34px;margin-bottom:14px}
.flow-step:before{content:'';position:absolute;left:11px;top:0;bottom:-14px;width:2px;
  background:linear-gradient(180deg,rgba(7,193,96,.35),rgba(7,193,96,.12));border-radius:2px}
.flow-step.is-last:before{display:none}
.flow-step:after{content:'';position:absolute;left:6px;top:24px;width:12px;height:12px;border-radius:50%;
  background:#fff;border:2.5px solid var(--green);box-shadow:0 0 0 4px rgba(7,193,96,.10)}
.flow-card{background:rgba(255,255,255,.95);
  border:1px solid rgba(255,255,255,.9);border-radius:18px;box-shadow:0 1px 2px rgba(16,24,40,.04),0 12px 28px -22px rgba(16,24,40,.4);
  padding:14px 16px;transition:box-shadow .18s,transform .18s}
.flow-card:hover{box-shadow:0 16px 34px -20px rgba(16,24,40,.36);transform:translateY(-1px)}
.flow-card.is-root{border-color:rgba(7,193,96,.45);background:linear-gradient(180deg,rgba(7,193,96,.07),rgba(255,255,255,.86))}
.flow-card.is-sub{background:rgba(255,255,255,.66)}
.flow-from{font-size:11.5px;color:var(--muted);margin:-2px 0 7px;letter-spacing:.01em}
.flow-head{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.flow-idx{font-size:11.5px;font-weight:700;color:var(--green-dark);background:rgba(7,193,96,.12);
  border-radius:7px;padding:1px 7px;font-family:ui-monospace,Menlo,Consolas,monospace}
.flow-name{font-size:14.5px;font-weight:650;letter-spacing:-.01em}
.flow-sum{margin-top:7px;font-size:12.5px;color:var(--text-2);line-height:1.75;word-break:break-all}
.flow-sum code{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11.5px;background:rgba(16,24,40,.05);
  border-radius:5px;padding:1px 5px}
.flow-acts{margin-left:auto;display:flex;gap:6px;flex:none}
.flow-acts button{padding:5px 10px;font-size:12px;border-radius:9px}
.flow-branch{margin:9px 0 0;padding:9px 11px;border-radius:13px;background:rgba(246,248,251,.9);
  border:1px dashed rgba(16,24,40,.12);font-size:12.5px;color:var(--text-2);line-height:1.9}
.flow-branch .bs-key{display:inline-block;min-width:18px;font-weight:700;color:var(--green-dark)}
.flow-branch .bs-tag{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11.5px;color:var(--muted)}
.flow-add{margin:2px 0 0 34px}
.flow-add button{background:rgba(255,255,255,.8);color:var(--green-dark);border:1.5px dashed var(--green-line);
  border-radius:13px;padding:9px 15px;font-size:12.5px;font-weight:600}
.flow-add button:hover{background:#fff;border-style:solid}

/* ---------- 分步向导 ---------- */
.wiz-steps{display:flex;align-items:center;gap:7px;margin:2px 0 16px;font-size:12px;color:var(--muted)}
.wiz-steps .ws{display:flex;align-items:center;gap:6px}
.wiz-steps .ws i{width:20px;height:20px;border-radius:50%;display:flex;align-items:center;justify-content:center;
  font-style:normal;font-size:11px;font-weight:700;background:rgba(16,24,40,.08);color:var(--muted)}
.wiz-steps .ws.on i{background:var(--green);color:#fff}
.wiz-steps .ws.on{color:var(--green-dark);font-weight:600}
.wiz-steps .ws.done i{background:rgba(7,193,96,.16);color:var(--green-dark)}
.wiz-steps .wsep{flex:1;height:1px;background:rgba(16,24,40,.1);min-width:12px}
.wiz-q{font-size:16px;font-weight:650;letter-spacing:-.01em;margin:0 0 3px}
.wiz-sub{font-size:12.5px;color:var(--muted);margin:0 0 14px}
.wiz-choices{display:grid;gap:9px}
.wiz-choice .wc-ico{width:34px;height:34px;border-radius:11px;background:rgba(7,193,96,.12);color:var(--green-dark);
  display:flex;align-items:center;justify-content:center;flex:none}
.wiz-choice{display:flex;width:100%;gap:11px;align-items:center;justify-content:flex-start;text-align:left;
  padding:13px 15px;border-radius:16px;background:rgba(255,255,255,.92);
  border:1.5px solid var(--line-strong);color:var(--text);font-weight:550;white-space:normal}
.wiz-choice:hover{border-color:var(--green);background:#fff}
.wiz-choice.on{border-color:var(--green);background:rgba(7,193,96,.1);box-shadow:0 10px 24px -18px rgba(7,193,96,.8)}
.wiz-choice .wc-ico{width:34px;height:34px;border-radius:11px;background:rgba(7,193,96,.12);color:var(--green-dark);
  display:flex;align-items:center;justify-content:center;flex:none}
.wiz-choice .wc-ico svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.9;stroke-linecap:round;stroke-linejoin:round}
.wiz-choice .wc-t{font-size:13.5px;font-weight:650;display:block}
.wiz-choice .wc-d{font-size:12px;font-weight:400;color:var(--muted);line-height:1.6;display:block;margin-top:2px}
.wiz-foot{display:flex;gap:9px;justify-content:flex-end;margin-top:18px}
.wiz-foot .back{margin-right:auto}
"""

_PLACEHOLDER = re.compile(r"__[A-Z][A-Z0-9_]*__")


def render_page(template, values):
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(0), m.group(0)), template)


def admin_page(body, title="公众号机器人后台"):
    return (f"<!doctype html><html lang='zh'><head><meta charset='utf-8'>"
            f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='robots' content='noindex,nofollow'><title>{esc(title)}</title>"
            f"<style>{ADMIN_CSS}</style></head><body>{body}</body></html>")


def login_page(title, extra="", password_hint="管理密码", button="登录"):
    return admin_page(
        f"<div class='login-wrap'><h1>{esc(title)}</h1>{extra}<div class='card'>"
        f"<form method='post'><input type='password' name='password' placeholder='{esc(password_hint)}'>"
        f"<button>{esc(button)}</button></form></div></div>")


# ---------------------------------------------------------------- 表单处理

def parse_keywords(raw):
    return [k.strip() for k in re.split(r"[,，\n]", raw or "") if k.strip()]


def _normalize_match(value):
    value = (value or "exact").strip()
    return value if value in ("exact", "contains", "regex") else "exact"


def _rule_payload_from_form():
    keywords = parse_keywords(request.form.get("keywords", ""))
    action = request.form.get("action_type") or "text"
    rule = {
        "keywords": keywords,
        "match": _normalize_match(request.form.get("match")),
        "action": "goto" if action == "goto" else "text",
        "enabled": True,
    }
    if rule["action"] == "goto":
        rule["target"] = (request.form.get("target") or "").strip()
        raw_vars = (request.form.get("vars_json") or "").strip()
        if raw_vars:
            try:
                parsed = json.loads(raw_vars)
                if isinstance(parsed, dict):
                    rule["vars"] = {str(k): str(v) for k, v in parsed.items()}
            except Exception:
                pass
    else:
        rule["reply"] = request.form.get("reply", "")
        if isinstance(request.form.get("news_json"), str) and request.form.get("news_json").strip():
            try:
                parsed = json.loads(request.form.get("news_json"))
                if isinstance(parsed, list):
                    rule["news"] = parsed
            except Exception:
                pass
    rule["created_at"] = int(time.time())
    return rule


def apply_action(rules_store, features, action):
    """返回 (msg, test_result, test_in)。"""
    msg, test_result, test_in = "", "", ""

    if action == "add":
        rule = _rule_payload_from_form()
        if rule["keywords"] and (rule.get("reply") or rule.get("target") or rule.get("news")):
            rules_store["rules"].insert(0, rule)
            store.save_store(rules_store)
            msg = "已添加规则"
        else:
            msg = "关键词和回复内容（或跳转节点）都不能为空"

    elif action in ("update", "delete", "toggle"):
        try:
            idx = int(request.form.get("idx", "-1"))
        except Exception:
            idx = -1
        if not 0 <= idx < len(rules_store["rules"]):
            return "规则不存在（列表可能已刷新，请重试）", "", ""
        rule = rules_store["rules"][idx]
        if action == "delete":
            rules_store["rules"].pop(idx)
            msg = "已删除规则"
        elif action == "toggle":
            rule["enabled"] = rule.get("enabled") is False
            msg = "已启用规则" if rule["enabled"] else "已停用规则"
        else:
            new_rule = _rule_payload_from_form()
            if new_rule["keywords"]:
                new_rule["enabled"] = rule.get("enabled", True)
                new_rule["created_at"] = rule.get("created_at") or new_rule["created_at"]
                rules_store["rules"][idx] = new_rule
                msg = "已保存修改"
            else:
                msg = "关键词不能为空"
        store.save_store(rules_store)

    elif action == "import":
        try:
            data = json.loads(request.form.get("import_json", ""))
            rules = data.get("rules") if isinstance(data, dict) else data
            if not isinstance(rules, list):
                raise ValueError("格式不对")
            clean = []
            for r in rules:
                if not isinstance(r, dict) or not r.get("keywords"):
                    continue
                item = {
                    "keywords": [str(k) for k in r["keywords"]],
                    "match": _normalize_match(r.get("match")),
                    "action": "goto" if r.get("action") == "goto" else "text",
                    "enabled": r.get("enabled") is not False,
                }
                if item["action"] == "goto":
                    item["target"] = str(r.get("target") or "")
                    if isinstance(r.get("vars"), dict):
                        item["vars"] = {str(k): str(v) for k, v in r["vars"].items()}
                else:
                    item["reply"] = str(r.get("reply", ""))
                    if isinstance(r.get("news"), list):
                        item["news"] = r["news"]
                if r.get("created_at"):
                    item["created_at"] = r["created_at"]
                clean.append(item)
            incoming_features = data.get("features") if isinstance(data, dict) else None
        except Exception:
            return "导入失败：JSON 格式不对", "", ""

        backup = store.backup_rules("import")
        rules_store["rules"] = clean
        if isinstance(data, dict) and isinstance(data.get("settings"), dict):
            for key in ("help", "welcome", "unknown", "non_text", "stuck"):
                if key in data["settings"]:
                    rules_store["settings"][key] = str(data["settings"][key])
        store.save_store(rules_store)
        extra = ""
        if isinstance(incoming_features, dict) and (incoming_features.get("nodes") or incoming_features.get("root")):
            if request.form.get("import_features") == "1":
                store.save_features({
                    "root": incoming_features.get("root"),
                    "nodes": incoming_features.get("nodes") or {},
                })
                extra = "，功能节点已一并导入"
        msg = f"已导入 {len(clean)} 条规则" + (f"，原规则已备份为 {backup}" if backup else "") + extra

    elif action == "settings":
        for key in ("help", "welcome", "unknown", "non_text", "stuck"):
            if key in request.form:
                rules_store["settings"][key] = request.form[key]
        store.save_store(rules_store)
        msg = "文案已保存"

    elif action == "password":
        pw = request.form.get("password", "")
        if len(pw) >= 8:
            set_admin_password(pw)
            msg = "管理密码已修改"
        else:
            msg = "密码至少 8 位"

    elif action == "test":
        test_in = request.form.get("test_in", "")
        try:
            result = _simulate(rules_store, features, test_in)
        except Exception as e:
            result = f"（处理失败：{e}）"
        test_result = str(result)

    elif action == "test_reset":
        session.drop(ADMIN_TEST_OPENID)
        test_result = "（已重置测试会话，回到干净状态）"

    elif action == "sessions_clear":
        n = session.clear_all()
        msg = f"已清空 {n} 个会话"

    elif action == "features_save":
        raw = request.form.get("features_json", "")
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("顶层必须是对象")
            nodes = data.get("nodes") or {}
            if not isinstance(nodes, dict):
                raise ValueError("nodes 必须是对象")
            root = data.get("root")
            problems = validate_features({"root": root, "nodes": nodes})
            if problems:
                msg = "；".join(problems[:3])
            else:
                store.save_features({"root": root, "nodes": nodes})
                msg = f"功能节点已保存（共 {len(nodes) + (1 if root else 0)} 个节点）"
        except Exception as e:
            msg = f"保存失败：{e}"

    return msg, test_result, test_in


def _simulate(rules_store, features, text):
    """后台测试：固定 openid 连续对话，可测多轮下钻与翻页，返回回复 + 栈信息。"""
    openid = ADMIN_TEST_OPENID
    result = dispatch.handle_message(rules_store, features, openid, text)
    state = session.get(openid)
    path = " → ".join(f["node"] for f in state["stack"]) if state else "（无会话）"
    if not result:
        body = "（静默，不回复）"
    elif result.get("news"):
        body = "【图文】" + " / ".join(str(a.get("title", "")) for a in result["news"])
    else:
        body = result.get("text", "")
    return f"{body}\n———\n会话栈：{path}"


def validate_features(features):
    """配置期校验：返回问题列表。"""
    problems = []
    nodes = dict(features.get("nodes") or {})
    if isinstance(features.get("root"), dict):
        nodes.setdefault("root", features["root"])
    for node_id, node in nodes.items():
        if not isinstance(node, dict):
            problems.append(f"{node_id} 不是对象")
            continue
        kind = node.get("type")
        if kind not in runners.RUNNERS:
            problems.append(f"{node_id} 的 type={kind} 不支持")
            continue
        for key in ("next", "target"):
            target = node.get(key)
            if target and target not in ("back", "none") and target not in nodes:
                problems.append(f"{node_id}.{key} 指向不存在的节点 {target}")
        for item in (node.get("items") or []):
            nxt = (item or {}).get("next")
            if nxt and nxt not in ("back", "none") and nxt not in nodes:
                problems.append(f"{node_id} 的菜单项 {item.get('key')} 指向不存在的节点 {nxt}")
        if kind == "menu" and not (node.get("items") or []):
            problems.append(f"{node_id} 是菜单但没配 items")
        if kind == "options" and not node.get("next"):
            problems.append(f"{node_id} 是 options 但没配 next")
        if kind == "query" and not node.get("url"):
            problems.append(f"{node_id} 是 query 但没配 url")
    return problems


# ---------------------------------------------------------------- 示例接口抓取（可视化编辑器用）

def _summarize_json(data, max_paths=40, max_rows=3):
    """找出 JSON 里的数组路径和首行字段，并把示例数据裁剪到适合回传的大小。"""
    paths = []

    def walk(node, path, depth=0):
        if depth > 6 or len(paths) >= max_paths:
            return
        if isinstance(node, list) and node:
            first = node[0]
            fields = list(first.keys()) if isinstance(first, dict) else []
            paths.append({"path": path, "count": len(node), "fields": fields})
            if isinstance(first, (dict, list)):
                walk(first, path + "[0]", depth + 1)
        elif isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, (dict, list)):
                    walk(value, (path + "." if path else "") + key, depth + 1)

    walk(data, "")

    def cap(node):
        if isinstance(node, list):
            return [cap(x) for x in node[:max_rows]]
        if isinstance(node, dict):
            return {k: cap(v) for i, (k, v) in enumerate(node.items()) if i < 30}
        return node

    return cap(data), paths


def _fetch_sample():
    """编辑器里「拉取示例数据」：复用 fetch 的 SSRF 防护与 4 秒超时。"""
    url = (request.form.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "先填请求地址"}), 400
    method = (request.form.get("method") or "GET").upper()
    if method not in ("GET", "POST"):
        method = "GET"

    headers = {}
    raw_h = (request.form.get("headers") or "").strip()
    if raw_h:
        try:
            headers = json.loads(raw_h)
            if not isinstance(headers, dict):
                raise ValueError
        except Exception:
            return jsonify({"ok": False, "error": "请求头必须是 JSON 对象"}), 400

    body = None
    raw_b = (request.form.get("body") or "").strip()
    if raw_b:
        try:
            body = json.loads(raw_b)
        except Exception:
            return jsonify({"ok": False, "error": "POST body 必须是 JSON"}), 400

    sample_vars = {}
    raw_v = (request.form.get("sample_vars") or "").strip()
    if raw_v:
        try:
            sample_vars = json.loads(raw_v)
            if not isinstance(sample_vars, dict):
                raise ValueError
        except Exception:
            return jsonify({"ok": False, "error": "示例变量必须是 JSON 对象"}), 400

    try:
        final_url = render.render(url, {"vars": sample_vars, "data": {}})
        data = fetch.fetch_json(final_url, method=method, headers=headers,
                                timeout=request.form.get("timeout") or 4, body=body)
    except Exception as e:  # 前端要把失败原因展示在弹窗里
        return jsonify({"ok": False, "error": str(e)}), 200

    sample, paths = _summarize_json(data)
    return jsonify({"ok": True, "data": sample, "paths": paths, "url": final_url})


# ---------------------------------------------------------------- 路由

@bp.route("/admin", methods=["GET", "POST"])
def admin():
    ip = client_ip()
    if not admin_password_hash():
        if request.method == "POST":
            pw = request.form.get("password", "")
            if len(pw) < 8:
                return login_page("设置管理密码", "<div class='card'>密码至少 8 位。</div>",
                                  "管理密码（至少8位）", "设置并进入")
            set_admin_password(pw)
            flask_session["admin"] = True
            flask_session.permanent = True
            login_reset(ip)
            return redirect(url_for("admin.admin"))
        return login_page("首次设置管理密码",
                          "<p class='muted' style='padding:0 2px'>这是公众号机器人后台，第一次进来先设一个管理密码，之后用它登录。</p>",
                          "管理密码（至少8位）", "设置并进入")

    if not flask_session.get("admin"):
        wait = login_wait_seconds(ip)
        if wait > 0:
            return login_page("机器人后台登录", f"<div class='card'>尝试次数过多，请 {wait} 秒后再试。</div>")
        if request.method == "POST":
            if check_admin_password(request.form.get("password", "")):
                flask_session["admin"] = True
                flask_session.permanent = True
                login_reset(ip)
                return redirect(url_for("admin.admin"))
            login_record_fail(ip)
            time.sleep(0.4)
            return login_page("机器人后台登录", "<div class='card'>密码不对</div>")
        return login_page("机器人后台登录")

    msg, test_result, test_in = "", "", ""
    if request.method == "POST":
        if not csrf_ok():
            return "csrf error", 400
        action = request.form.get("action", "")
        if action == "logout":
            flask_session.clear()
            return redirect(url_for("admin.admin"))
        if action == "features_fetch_sample":
            return _fetch_sample()
        rules_store = store.load_store()
        features = store.load_features()
        msg, test_result, test_in = apply_action(rules_store, features, action)

    rules_store = store.load_store()
    features = store.load_features()
    csrf = csrf_token()

    rows = ""
    nodes = store.all_nodes(features)
    for i, rule in enumerate(rules_store["rules"]):
        kws = ", ".join(rule.get("keywords") or [])
        enabled = rule.get("enabled") is not False
        match = _normalize_match(rule.get("match"))
        match_label = {"exact": "全匹配", "contains": "模糊匹配", "regex": "正则"}[match]
        is_goto = rule.get("action") == "goto"
        if is_goto:
            summary = f"跳转节点 {rule.get('target') or '（空）'}"
            if rule.get("vars"):
                summary += " · 变量 " + ", ".join(f"{k}={v}" for k, v in rule["vars"].items())
        else:
            summary = str(rule.get("reply", "")).replace("\n", " ")
        rows += (
            f"<tr class='rule-row' data-idx='{i}' data-match='{match}' "
            f"data-enabled='{'1' if enabled else '0'}' data-created='{rule.get('created_at') or 0}' "
            f"data-search='{esc((kws + ' ' + summary).lower())}'>"
            f"<td class='kw'>{esc(kws)}</td>"
            f"<td><span class='tag tag-{match}'>{match_label}</span></td>"
            f"<td><span class='tag {'tag-goto' if is_goto else 'tag-exact'}'>{'跳转' if is_goto else '文本'}</span></td>"
            f"<td><form method='post' style='margin:0'><input type='hidden' name='csrf' value='{csrf}'>"
            f"<input type='hidden' name='idx' value='{i}'>"
            f"<label class='switch' title='{'已启用，点击停用' if enabled else '已停用，点击启用'}'>"
            f"<input type='checkbox' {'checked' if enabled else ''} onchange=\"this.form.querySelector('[name=action]').click()\">"
            f"<span class='slider'></span></label>"
            f"<button name='action' value='toggle' style='display:none'></button></form></td>"
            f"<td><div class='summary' title='{esc(summary)}'>{esc(summary)}</div></td>"
            f"<td><div class='ops'>"
            f"<button type='button' class='ghost' onclick='openEdit({i})'>编辑</button>"
            f"<button type='button' class='grey' onclick='copyReply({i})'>复制</button>"
            f"<button type='button' class='danger' onclick='openDelete({i})'>删除</button>"
            f"</div></td></tr>"
        )

    s = rules_store["settings"]
    rules_json = json.dumps(rules_store["rules"], ensure_ascii=False).replace("</", "<\\/")
    feature_problems = validate_features(features)
    features_json = json.dumps(features, ensure_ascii=False, indent=2).replace("</", "<\\/")
    export_json = json.dumps({"rules": rules_store["rules"], "settings": s, "features": features},
                             ensure_ascii=False).replace("</", "<\\/")
    non_text_opts = "".join(
        f"<option value='{v}'{' selected' if s['non_text'] == v else ''}>{label}</option>"
        for v, label in (("silent", "不回复（推荐）"), ("help", "回复帮助文案"))
    )
    node_options = "".join(f"<option value='{esc(k)}'>{esc(k)}</option>" for k in sorted(nodes))
    session_rows = "".join(
        f"<div class='muted'>{esc(x['openid'])} · {esc(x['node'])} · 深{x['depth']} · 空闲{x['idle']}s</div>"
        for x in session.snapshot()
    ) or "<div class='muted'>当前没有活跃会话</div>"
    problems_html = ("<div class='muted' style='color:#e5484d'>" +
                     "<br>".join(esc(p) for p in feature_problems) + "</div>") if feature_problems else \
        "<div class='muted' style='color:#059e4f'>配置校验通过</div>"

    body = """
<div class='shell'>
  <aside class='sidebar'>
    <div class='brand'>
      <div class='brand-logo'>
        <svg width='20' height='20' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'><path d='M21 11.5a8.38 8.38 0 0 1-8.5 8.5 8.5 8.5 0 0 1-3.8-.9L3 21l1.9-5.7a8.5 8.5 0 1 1 16.1-3.8z'/></svg>
      </div>
      <div>
        <div class='brand-name'>公众号机器人</div>
        <div class='brand-sub'>被动回复 · 配置后台</div>
      </div>
    </div>
    <nav class='nav' id='sideNav'>
      <a class='nav-item' href='#sec-rules'>
        <svg viewBox='0 0 24 24'><path d='M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z'/></svg>关键词规则</a>
      <a class='nav-item' href='#sec-features'>
        <svg viewBox='0 0 24 24'><rect x='3' y='3' width='6' height='6' rx='1.5'/><rect x='15' y='15' width='6' height='6' rx='1.5'/><path d='M9 6h6a3 3 0 0 1 3 3v6'/><path d='M6 9v6a3 3 0 0 0 3 3h6'/></svg>功能流程</a>
      <a class='nav-item' href='#sec-test'>
        <svg viewBox='0 0 24 24'><polygon points='6 4 20 12 6 20 6 4'/></svg>测试对话</a>
      <a class='nav-item' href='#sec-sessions'>
        <svg viewBox='0 0 24 24'><path d='M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2'/><circle cx='9' cy='7' r='4'/><path d='M23 21v-2a4 4 0 0 0-3-3.87'/><path d='M16 3.13a4 4 0 0 1 0 7.75'/></svg>活跃会话</a>
      <a class='nav-item' href='#sec-settings'>
        <svg viewBox='0 0 24 24'><line x1='4' y1='21' x2='4' y2='14'/><line x1='4' y1='10' x2='4' y2='3'/><line x1='12' y1='21' x2='12' y2='12'/><line x1='12' y1='8' x2='12' y2='3'/><line x1='20' y1='21' x2='20' y2='16'/><line x1='20' y1='12' x2='20' y2='3'/><line x1='1' y1='14' x2='7' y2='14'/><line x1='9' y1='8' x2='15' y2='8'/><line x1='17' y1='16' x2='23' y2='16'/></svg>文案设置</a>
      <a class='nav-item' href='#sec-password'>
        <svg viewBox='0 0 24 24'><rect x='3' y='11' width='18' height='11' rx='2'/><path d='M7 11V7a5 5 0 0 1 10 0v4'/></svg>修改密码</a>
    </nav>
    <div class='side-foot'>
      <form method='post' style='margin:0'><input type='hidden' name='csrf' value='__CSRF__'>
      <button type='submit' name='action' value='logout'>退出登录</button></form>
      <div class='version'>v__VERSION__</div>
    </div>
  </aside>

  <div class='main'>
    <div class='content'>

      <!-- ============ 关键词规则 ============ -->
      <section class='section' id='sec-rules'>
        <div class='section-head'>
          <div>
            <div class='section-title'><span class='bar'></span>关键词规则</div>
            <div class='section-desc'>用户发的话先匹配这里；菜单命令和正在进行的功能会话优先于规则。</div>
          </div>
          <div class='card-actions'>
            <select id='sort' class='select-inline' onchange='applySort()'>
              <option value='default'>默认排序</option>
              <option value='match'>按匹配方式</option>
              <option value='created'>按创建时间</option>
            </select>
            <button type='button' class='grey' onclick='exportJson()'>导出 JSON</button>
            <button type='button' class='grey' onclick="document.getElementById('importFile').click()">导入 JSON</button>
            <input type='file' id='importFile' accept='.json,application/json' style='display:none' onchange='importJson(this)'>
            <button type='button' onclick='openAdd()'>+ 添加规则</button>
          </div>
        </div>
        <div class='card'>
          <div class='toolbar'>
            <div class='search-box'>
              <svg viewBox='0 0 24 24'><circle cx='11' cy='11' r='7'/><line x1='21' y1='21' x2='16.5' y2='16.5'/></svg>
              <input type='search' id='search' placeholder='搜索关键词或回复内容…' oninput='applyFilter()'>
            </div>
            <div class='filters' id='filters'>
              <button type='button' class='active' data-f='all' onclick='setFilter(this)'>全部</button>
              <button type='button' data-f='exact' onclick='setFilter(this)'>全匹配</button>
              <button type='button' data-f='contains' onclick='setFilter(this)'>模糊</button>
              <button type='button' data-f='regex' onclick='setFilter(this)'>正则</button>
              <button type='button' data-f='on' onclick='setFilter(this)'>已启用</button>
              <button type='button' data-f='off' onclick='setFilter(this)'>已停用</button>
            </div>
          </div>
          <p class='muted' style='margin-top:0'>命令词「菜单 / 帮助 / 返回 / 退出 / 0」由引擎接管，不要拿来当关键词。跳转型规则可以把关键词直接送进功能节点。</p>
          <div class='table-wrap'>
            <table>
              <thead><tr><th>关键词</th><th>匹配</th><th>动作</th><th>状态</th><th>内容</th><th style='text-align:right'>操作</th></tr></thead>
              <tbody id='ruleBody'>__ROWS__</tbody>
            </table>
          </div>
          <div class='footer' id='countLine'></div>
        </div>
      </section>

      <!-- ============ 功能流程 ============ -->
      <section class='section' id='sec-features'>
        <div class='section-head'>
          <div>
            <div class='section-title'><span class='bar'></span>功能流程 · 可视化配置</div>
            <div class='section-desc'>一个节点＝用户看到的一屏：菜单、选项清单、收集输入、接口查询、固定文案；节点之间用 next 串成下钻流程。</div>
          </div>
        </div>
        <div class='card'>
          <form method='post' id='featuresForm'>
            <input type='hidden' name='csrf' value='__CSRF__'>
            <input type='hidden' name='features_json' id='featuresJsonHidden' value='__FEATURES_JSON__'>
            <div class='card-head'>
              <div class='card-title'>流程步骤 <span class='muted' id='nodeCountLine' style='font-weight:400'></span></div>
              <div class='card-actions'>
                <button type='button' class='grey' id='modeToggle'>切换到 JSON 高级模式</button>
                <button type='button' class='ghost' id='addNodeBtn'>＋ 加一步</button>
                <button type='submit' name='action' value='features_save'>保存到服务器</button>
              </div>
            </div>
            <div id='problemsBar'>__PROBLEMS__</div>

            <div id='visualMode'>
              <div class='flow' id='flowView'></div>
            </div>

            <div id='jsonMode' style='display:none'>
              <textarea id='featuresJsonVisible' class='code' spellcheck='false' style='min-height:420px'></textarea>
              <p class='muted'>高级模式：直接编辑整份 features.json。切回可视化会先解析；保存时以文本框内容为准。</p>
            </div>
          </form>
        </div>
      </section>

      <!-- ============ 测试 + 会话 ============ -->
      <section class='section grid-side' id='sec-test'>
        <div class='card'>
          <div class='card-head'><div class='card-title'>测试对话</div></div>
          <form method='post'>
            <input type='hidden' name='csrf' value='__CSRF__'>
            <input type='text' name='test_in' placeholder='模拟用户发送，如：菜单 / 1 / 小说 / 2' value='__TEST_IN__'>
            <div style='display:flex;gap:8px'>
              <button name='action' value='test' style='flex:1'>发送测试</button>
              <button name='action' value='test_reset' class='grey'>重置会话</button>
            </div>
          </form>
          <p class='hint'>会话连续保留，可以连着发「菜单」→「1」→「小说」→「2」验证下钻和翻页；测完点「重置会话」回到干净状态。</p>
          <div class='test-result'>__TEST_RESULT__</div>
        </div>

        <div class='card' id='sec-sessions'>
          <div class='card-head'>
            <div class='card-title'>活跃会话 <span class='tag tag-goto'>__SESSION_COUNT__</span></div>
            <form method='post' style='margin:0'><input type='hidden' name='csrf' value='__CSRF__'>
            <button class='grey sm' name='action' value='sessions_clear'>清空</button></form>
          </div>
          <div id='sessionList' style='margin-top:10px;max-height:280px;overflow:auto'>__SESSION_ROWS__</div>
        </div>
      </section>

      <!-- ============ 文案设置 ============ -->
      <section class='section' id='sec-settings'>
        <details class='card' id='sec-settings-detail'>
          <summary>文案设置（帮助 / 欢迎语 / 兜底回复）</summary>
          <div class='details-body'>
            <form method='post'>
              <input type='hidden' name='csrf' value='__CSRF__'>
              <label>帮助文案（发「帮助」时回复）</label><textarea name='help'>__HELP__</textarea>
              <label>新关注欢迎语</label><textarea name='welcome' style='min-height:110px'>__WELCOME__</textarea>
              <label>听不懂时回复</label><input type='text' name='unknown' value='__UNKNOWN__'>
              <label>在功能里发错内容时</label><input type='text' name='stuck' value='__STUCK__'>
              <label>收到图片/语音等非文字消息</label>
              <select name='non_text'>__NON_TEXT_OPTIONS__</select>
              <div style='margin-top:12px'><button name='action' value='settings'>保存文案</button></div>
            </form>
          </div>
        </details>
      </section>

      <!-- ============ 修改密码 ============ -->
      <section class='section' id='sec-password'>
        <details class='card' id='sec-password-detail'>
          <summary>修改管理密码</summary>
          <div class='details-body'>
            <form method='post'>
              <input type='hidden' name='csrf' value='__CSRF__'>
              <label>新密码（至少 8 位）</label>
              <input type='password' name='password' placeholder='新密码（至少 8 位）'>
              <div style='margin-top:12px'><button name='action' value='password'>修改密码</button></div>
            </form>
          </div>
        </details>
      </section>

    </div>
  </div>
</div>

<div id='toast'></div>

<!-- ============ 规则弹窗 ============ -->
<div class='modal-bg' id='ruleModal'>
  <div class='modal'>
    <form method='post' id='ruleForm'>
      <div class='modal-head'>
        <div class='modal-title' id='modalTitle'>添加规则</div>
        <button type='button' class='modal-close' onclick='closeModal()' aria-label='关闭'>×</button>
      </div>
      <div class='modal-body'>
        <input type='hidden' name='csrf' value='__CSRF__'>
        <input type='hidden' name='idx' id='fIdx' value=''>
        <label>关键词（多个用逗号分隔）</label>
        <input type='text' name='keywords' id='fKeywords' placeholder='如：教程、价格'>
        <div class='grid2'>
          <div>
            <label>匹配方式</label>
            <select name='match' id='fMatch'>
              <option value='exact'>全匹配（一模一样才回）</option>
              <option value='contains'>模糊匹配（包含关键词就回）</option>
              <option value='regex'>正则（捕获组可用 {1} {2}）</option>
            </select>
          </div>
          <div>
            <label>动作</label>
            <select name='action_type' id='fActionType' onchange='syncAction()'>
              <option value='text'>回复文本</option>
              <option value='goto'>跳转功能节点</option>
            </select>
          </div>
        </div>

        <div id='textFields'>
          <label>回复内容</label>
          <textarea name='reply' id='fReply' style='min-height:110px' placeholder='回复文字，链接直接贴；可用 {1} 取正则捕获组'></textarea>
          <div class='chips' style='margin-top:2px'>
            <button type='button' class='chip' onclick="insertAtFocus('{1}')">{1} 第 1 捕获组</button>
            <button type='button' class='chip' onclick="insertAtFocus('{2}')">{2} 第 2 捕获组</button>
            <button type='button' class='chip' onclick="insertAtFocus('{keyword}')">{keyword} 用户原话</button>
          </div>
        </div>

        <div id='gotoFields' style='display:none'>
          <label>目标节点</label>
          <input type='text' name='target' id='fTarget' list='nodeList' placeholder='如 books.result'>
          <datalist id='nodeList'>__NODE_OPTIONS__</datalist>
          <label>预设变量（JSON，值支持 {1} {2} 与 {keyword}）</label>
          <textarea name='vars_json' id='fVars' class='code' style='min-height:70px' placeholder='{"cat": "{1}"}'></textarea>
          <div class='chips' style='margin-top:2px'>
            <button type='button' class='chip' onclick="insertAtFocus('{1}')">{1} 第 1 捕获组</button>
            <button type='button' class='chip' onclick="insertAtFocus('{keyword}')">{keyword} 用户原话</button>
          </div>
        </div>
      </div>
      <div class='modal-foot'>
        <button type='button' class='grey' onclick='closeModal()'>取消</button>
        <button name='action' id='fAction' value='add'>保存规则</button>
      </div>
    </form>
  </div>
</div>

<!-- ============ 删除规则确认 ============ -->
<div class='modal-bg' id='deleteModal'>
  <div class='modal' style='width:420px'>
    <div class='modal-head'>
      <div class='modal-title'>删除规则</div>
      <button type='button' class='modal-close' onclick='closeDelete()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <p id='deleteText' style='font-size:14px;margin:0'></p>
    </div>
    <form method='post'>
      <input type='hidden' name='csrf' value='__CSRF__'>
      <input type='hidden' name='idx' id='dIdx' value=''>
      <div class='modal-foot'>
        <button type='button' class='grey' onclick='closeDelete()'>取消</button>
        <button class='danger' name='action' value='delete'>确定删除</button>
      </div>
    </form>
  </div>
</div>

<!-- ============ 删除节点确认 ============ -->
<div class='modal-bg' id='nodeDeleteModal'>
  <div class='modal' style='width:480px'>
    <div class='modal-head'>
      <div class='modal-title'>删除节点</div>
      <button type='button' class='modal-close' onclick='closeNodeDelete()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <p id='nodeDeleteText' style='font-size:14px;margin:0;white-space:pre-line;line-height:1.75'></p>
      <p class='muted' style='font-size:12px;margin:12px 0 0'>删除只在当前页面生效，点「保存到服务器」后才会真正写入。</p>
    </div>
    <div class='modal-foot'>
      <button type='button' class='grey' onclick='closeNodeDelete()'>取消</button>
      <button type='button' class='danger' id='nodeDeleteOk'>确定删除</button>
    </div>
  </div>
</div>

<!-- ============ 复制节点弹窗 ============ -->
<div class='modal-bg' id='nodeCopyModal'>
  <div class='modal' style='width:440px'>
    <div class='modal-head'>
      <div class='modal-title'>复制节点</div>
      <button type='button' class='modal-close' onclick='closeNodeCopy()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <label style='font-size:13px;color:var(--text-2)'>新节点 ID（英文 / 数字 / _ . -，全局唯一）</label>
      <input type='text' id='copyNodeId' autocomplete='off' spellcheck='false' style='margin-top:6px'>
    </div>
    <div class='modal-foot'>
      <button type='button' class='grey' onclick='closeNodeCopy()'>取消</button>
      <button type='button' id='nodeCopyOk'>复制</button>
    </div>
  </div>
</div>

<!-- ============ 导入确认弹窗 ============ -->
<div class='modal-bg' id='importModal'>
  <div class='modal' style='width:480px'>
    <div class='modal-head'>
      <div class='modal-title'>导入 JSON 配置</div>
      <button type='button' class='modal-close' onclick='closeImport()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <p id='importText' style='font-size:14px;margin:0;white-space:pre-line;line-height:1.75'></p>
    </div>
    <div class='modal-foot' id='importActions'></div>
  </div>
</div>

<!-- ============ 节点编辑弹窗 ============ -->
<div class='modal-bg' id='nodeModal'>
  <div class='modal modal-lg'>
    <div class='modal-head'>
      <div class='modal-title' id='nodeModalTitle'>编辑节点</div>
      <button type='button' class='modal-close' onclick='closeNodeModal()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <div class='modal-grid'>
        <div class='modal-main'>
          <div class='row' style='align-items:flex-end;gap:12px'>
            <div class='fld' style='flex:1.6;min-width:200px'>
              <label>这一步叫什么（用户能看懂的一句话）</label>
              <input type='text' id='nfTitle' placeholder='如：选择图书分类'>
            </div>
            <div class='fld' style='flex:1;min-width:150px'>
              <label>节点标识（自动生成，通常不用改）</label>
              <input type='text' id='nfId' spellcheck='false'>
            </div>
          </div>

          <label style='margin-top:14px'>节点类型（决定这一步怎么工作，新增后不可改）</label>
          <div class='type-cards' id='nfTypeCards'></div>
          <select id='nfType' style='display:none' onchange='onTypeChange(this.value)'></select>

          <div class='chip-bar'>
            <div class='chip-bar-title'>要用「用户上一步选的值」或接口字段？先点一下要填的框，再点下面的卡片插入</div>
            <div class='chips' id='chipBar'></div>
          </div>

          <div id='nfFields'></div>
        </div>

        <div class='preview-col'>
          <div class='preview-phone'>
            <div class='preview-bar'>用户收到的效果（示例预览）</div>
            <div class='preview-screen' id='nfPreview'>
              <div class='preview-empty'>填好内容后这里实时预览<br>接口类节点可先点「拉取示例数据」</div>
            </div>
          </div>
          <div class='preview-vars'>
            <label>预览用变量 JSON（可选，模拟 {vars.xxx}）</label>
            <textarea id='previewVars' spellcheck='false' placeholder='{"cat": "小说"}'></textarea>
          </div>
        </div>
      </div>
    </div>
    <div class='modal-foot'>
      <button type='button' class='grey' onclick='closeNodeModal()'>取消</button>
      <button type='button' onclick='saveNode()'>保存节点</button>
    </div>
  </div>
</div>

<div class='modal-bg' id='wizModal'>
  <div class='modal modal-lg'>
    <div class='modal-head'>
      <div class='modal-title' id='wizTitle'>加一步</div>
      <button type='button' class='modal-close' onclick='closeWiz()' aria-label='关闭'>×</button>
    </div>
    <div class='modal-body'>
      <div class='wiz-steps' id='wizSteps'></div>
      <div id='wizBody'></div>
    </div>
    <div class='modal-foot'>
      <button type='button' class='grey' id='wizBack' onclick='wizPrev()' style='margin-right:auto'>上一步</button>
      <button type='button' class='grey' onclick='closeWiz()'>取消</button>
      <button type='button' id='wizNext' onclick='wizGo()'>下一步</button>
    </div>
  </div>
</div>

<form method='post' id='importForm' style='display:none'>
  <input type='hidden' name='csrf' value='__CSRF__'>
  <input type='hidden' name='action' value='import'>
  <input type='hidden' name='import_features' id='importFeatures' value='0'>
  <textarea name='import_json' id='importJson'></textarea>
</form>

<script>
/* ============ 关键词规则：列表 / 弹窗 / 导入导出 ============ */
var RULES = __RULES_JSON__;
var EXPORT_DATA = __EXPORT_JSON__;
var TOTAL = __TOTAL__;
var currentFilter = 'all';
function toast(text){
  var t = document.getElementById('toast');
  t.textContent = text; t.classList.add('show');
  setTimeout(function(){ t.classList.remove('show'); }, 2600);
}
function setFilter(btn){
  currentFilter = btn.dataset.f;
  var bs = document.querySelectorAll('#filters button');
  for (var i=0;i<bs.length;i++) bs[i].classList.toggle('active', bs[i]===btn);
  applyFilter();
}
function applyFilter(){
  var q = document.getElementById('search').value.trim().toLowerCase();
  var rows = document.querySelectorAll('.rule-row');
  var shown = 0;
  rows.forEach(function(r){
    var ok = true;
    if (currentFilter==='exact' || currentFilter==='contains' || currentFilter==='regex') ok = r.dataset.match===currentFilter;
    if (currentFilter==='on') ok = r.dataset.enabled==='1';
    if (currentFilter==='off') ok = r.dataset.enabled==='0';
    if (ok && q) ok = r.dataset.search.indexOf(q) >= 0;
    r.style.display = ok ? '' : 'none';
    if (ok) shown++;
  });
  document.getElementById('countLine').textContent =
    '共 ' + TOTAL + ' 条规则' + (shown!==TOTAL ? '，当前显示 ' + shown + ' 条' : '');
}
function applySort(){
  var mode = document.getElementById('sort').value;
  var body = document.getElementById('ruleBody');
  var rows = Array.prototype.slice.call(body.querySelectorAll('.rule-row'));
  rows.sort(function(a,b){
    if (mode==='match') return a.dataset.match < b.dataset.match ? -1 : 1;
    if (mode==='created') return (Number(b.dataset.created)||0) - (Number(a.dataset.created)||0);
    return Number(a.dataset.idx) - Number(b.dataset.idx);
  });
  rows.forEach(function(r){ body.appendChild(r); });
}
function syncAction(){
  var isGoto = document.getElementById('fActionType').value === 'goto';
  document.getElementById('gotoFields').style.display = isGoto ? '' : 'none';
  document.getElementById('textFields').style.display = isGoto ? 'none' : '';
}
var lastRuleField = null;
document.addEventListener('focusin', function(e){
  if (/^(INPUT|TEXTAREA)$/.test(e.target.tagName) && e.target.closest('#ruleModal')) lastRuleField = e.target;
});
function insertAtFocus(token){
  var el = lastRuleField;
  if (!el || !document.contains(el)) el = document.getElementById('fReply');
  if (!el) return;
  var s = el.value;
  var st = el.selectionStart != null ? el.selectionStart : s.length;
  var en = el.selectionEnd != null ? el.selectionEnd : st;
  el.value = s.slice(0, st) + token + s.slice(en);
  var pos = st + token.length;
  try { el.focus(); el.setSelectionRange(pos, pos); } catch(e) {}
}
function openAdd(){
  document.getElementById('modalTitle').textContent = '添加规则';
  document.getElementById('fIdx').value = '';
  document.getElementById('fKeywords').value = '';
  document.getElementById('fMatch').value = 'exact';
  document.getElementById('fActionType').value = 'text';
  document.getElementById('fReply').value = '';
  document.getElementById('fTarget').value = '';
  document.getElementById('fVars').value = '';
  document.getElementById('fAction').value = 'add';
  syncAction();
  document.getElementById('ruleModal').classList.add('open');
  document.getElementById('fKeywords').focus();
}
function openEdit(i){
  var r = RULES[i];
  document.getElementById('modalTitle').textContent = '编辑规则';
  document.getElementById('fIdx').value = i;
  document.getElementById('fKeywords').value = (r.keywords||[]).join(', ');
  document.getElementById('fMatch').value = r.match || 'exact';
  var isGoto = r.action === 'goto';
  document.getElementById('fActionType').value = isGoto ? 'goto' : 'text';
  document.getElementById('fReply').value = r.reply || '';
  document.getElementById('fTarget').value = r.target || '';
  document.getElementById('fVars').value = r.vars ? JSON.stringify(r.vars) : '';
  document.getElementById('fAction').value = 'update';
  syncAction();
  document.getElementById('ruleModal').classList.add('open');
}
function closeModal(){ document.getElementById('ruleModal').classList.remove('open'); }
function openDelete(i){
  document.getElementById('dIdx').value = i;
  document.getElementById('deleteText').textContent =
    '确定删除关键词「' + (RULES[i].keywords||[]).join(', ') + '」这条规则吗？';
  document.getElementById('deleteModal').classList.add('open');
}
function closeDelete(){ document.getElementById('deleteModal').classList.remove('open'); }
function copyReply(i){
  var r = RULES[i];
  var text = r.action === 'goto' ? ('跳转节点 ' + (r.target||'')) : (r.reply || '');
  function done(){ toast('已复制'); }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done, function(){ fallbackCopy(text); done(); });
  } else { fallbackCopy(text); done(); }
}
function fallbackCopy(text){
  var ta = document.createElement('textarea');
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); } catch(e) {}
  document.body.removeChild(ta);
}
function exportJson(){
  var blob = new Blob([JSON.stringify(EXPORT_DATA, null, 2)], {type:'application/json'});
  var a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'wx-robot-config.json';
  a.click();
  URL.revokeObjectURL(a.href);
  toast('已导出配置');
}
var pendingImport = null;
function importJson(input){
  var file = input.files[0];
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function(){
    try {
      var data = JSON.parse(reader.result);
      var rules = Array.isArray(data) ? data : data.rules;
      if (!Array.isArray(rules)) throw new Error('bad');
      var hasFeatures = !Array.isArray(data) && data.features && (data.features.nodes || data.features.root);
      pendingImport = {text: reader.result, count: rules.length, hasFeatures: !!hasFeatures};
      openImportModal();
    } catch(e) { toast('导入失败：JSON 格式不对'); }
  };
  reader.readAsText(file);
  input.value = '';
}
function openImportModal(){
  var p = pendingImport;
  if (!p) return;
  var msg = '文件里有 ' + p.count + ' 条规则，导入会覆盖当前规则（服务器会先自动备份一份）。';
  if (p.hasFeatures) msg += '\\n\\n这份文件还包含功能节点，可选择是否一并覆盖 features.json。';
  document.getElementById('importText').textContent = msg;
  var box = document.getElementById('importActions');
  box.innerHTML = '';
  function mk(label, cls, fn){
    var b = document.createElement('button');
    b.type = 'button'; b.className = cls || ''; b.textContent = label;
    b.addEventListener('click', fn);
    box.appendChild(b);
  }
  mk('取消', 'grey', closeImport);
  if (p.hasFeatures){
    mk('只导入规则', 'grey', function(){ doImport('0'); });
    mk('导入规则和节点', '', function(){ doImport('1'); });
  } else {
    mk('确认导入', '', function(){ doImport('0'); });
  }
  document.getElementById('importModal').classList.add('open');
}
function closeImport(){
  document.getElementById('importModal').classList.remove('open');
  pendingImport = null;
}
function doImport(withFeatures){
  if (!pendingImport) return;
  document.getElementById('importFeatures').value = withFeatures;
  document.getElementById('importJson').value = pendingImport.text;
  closeImport();
  document.getElementById('importForm').submit();
}
document.querySelectorAll('.modal-bg').forEach(function(m){
  m.addEventListener('click', function(e){ if (e.target===m) m.classList.remove('open'); });
});
applyFilter();
syncAction();
var MSG = __MSG_JSON__;
if (MSG) toast(MSG);
</script>

<script>
/* ============ 功能节点可视化编辑器 v2（芯片变量 / 拉取示例 / 实时预览） ============ */
var FEATURES = __FEATURES_JS__;
if (!FEATURES || typeof FEATURES !== 'object') FEATURES = {root:null, nodes:{}};
FEATURES.nodes = FEATURES.nodes || {};
var CSRF = "__CSRF__";
var TYPE_LABEL = {menu:'选项菜单', options:'接口清单选择', collect:'问用户一句', query:'查接口回数据', text:'回固定文字'};
var TYPE_HINT = {
  menu: '列出选项让用户点',
  options: '接口给名单，用户挑',
  collect: '问一句话，存回答',
  query: '查接口，可翻页',
  text: '回一段固定文字'
};
var TYPE_ORDER = ['menu','options','collect','query','text'];
var TYPE_ICONS = {
  menu: "<svg viewBox='0 0 24 24'><line x1='8' y1='6' x2='21' y2='6'/><line x1='8' y1='12' x2='21' y2='12'/><line x1='8' y1='18' x2='21' y2='18'/><circle cx='4' cy='6' r='1.3'/><circle cx='4' cy='12' r='1.3'/><circle cx='4' cy='18' r='1.3'/></svg>",
  options: "<svg viewBox='0 0 24 24'><rect x='3' y='4' width='18' height='16' rx='2.5'/><path d='M7 9.5l1.8 1.8L12 8'/><path d='M7 15.5h10'/></svg>",
  collect: "<svg viewBox='0 0 24 24'><path d='M12 20h9'/><path d='M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z'/></svg>",
  query: "<svg viewBox='0 0 24 24'><circle cx='11' cy='11' r='7'/><line x1='21' y1='21' x2='16.5' y2='16.5'/></svg>",
  text: "<svg viewBox='0 0 24 24'><path d='M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z'/><path d='M14 3v5h5'/><line x1='9' y1='13' x2='15' y2='13'/><line x1='9' y1='17' x2='15' y2='17'/></svg>"
};
var editing = null;
var jsonMode = false;
var sampleState = null;
var lastNodeFocus = null;
var previewTimer = null;

function $(id){ return document.getElementById(id); }
function je(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
function clone(o){ return JSON.parse(JSON.stringify(o)); }
function val(id){ var e=$(id); return e ? e.value : ''; }
function num(id, dft){ var n = parseInt(val(id),10); return isNaN(n) ? dft : n; }

function txt(id, v, ph, list){
  return "<input type='text' id='"+id+"' value='"+je(v)+"' placeholder='"+je(ph||'')+"'"+(list?" list='"+list+"'":'')+">";
}
function area(id, v, ph, rows, cls){
  return "<textarea id='"+id+"' rows='"+(rows||4)+"' class='"+(cls||'')+"' spellcheck='false' placeholder='"+je(ph||'')+"'>"+je(v==null?'':v)+"</textarea>";
}
function sel(id, options, cur){
  return "<select id='"+id+"'>" + options.map(function(o){
    return "<option value='"+je(o[0])+"'"+(String(cur==null?'':cur)===String(o[0])?' selected':'')+">"+je(o[1])+"</option>";
  }).join('') + "</select>";
}
function selCls(cls, id, options, cur){
  return "<select"+(id?" id='"+id+"'":'')+" class='"+cls+"'>" + options.map(function(o){
    return "<option value='"+je(o[0])+"'"+(String(cur==null?'':cur)===String(o[0])?' selected':'')+">"+je(o[1])+"</option>";
  }).join('') + "</select>";
}
/* 所有节点做成下拉：用户不用记 ID，选一个就行 */
function nodeOptions(cur){
  var opts = [['','还没接下一步'],['back','↩ 返回上一层']];
  if (FEATURES.root) opts.push(['root','← 回主菜单 (root)']);
  Object.keys(FEATURES.nodes).sort().forEach(function(id){
    var n = FEATURES.nodes[id] || {};
    var name = n.title ? n.title : (TYPE_LABEL[n.type] || id);
    opts.push([id, '→ ' + name + '（' + id + '）']);
  });
  if (cur && !opts.some(function(o){ return o[0]===cur; })) opts.push([cur, cur + '（旧值，已不存在）']);
  return opts;
}
function nodeSel(id, cur){ return sel(id, nodeOptions(cur), cur || ''); }
/* 新增节点时自动起个 ID，用户不用想名字 */
function autoId(type){
  var base = type || 'node', n = 1, id = base + '_' + n;
  while (FEATURES.nodes[id] || id === 'root'){ n++; id = base + '_' + n; }
  return id;
}
function guide(lines){
  return "<div class='guide'>" + lines.map(function(s){ return "<span class='step'>" + s + "</span>"; }).join('') + "</div>";
}
function numInput(id, v, min, max, step){
  return "<input type='number' id='"+id+"' min='"+min+"' max='"+max+"' step='"+step+"' value='"+(v==null?'':v)+"'>";
}
function fld(label, inner, hint){
  return "<div class='fld'><label>"+label+"</label>"+inner+(hint?"<div class='hint'>"+hint+"</div>":'')+"</div>";
}
function sec(t){ return "<div class='sec-title'>"+t+"</div>"; }
function adv(inner){
  return "<details class='adv'><summary>高级设置（备用地址 · 超时 · 缓存 · 请求头 · 粘性）</summary><div class='adv-body'>"+inner+"</div></details>";
}

function skeleton(type){
  if (type==='menu') return {type:'menu', title:'', items:[{key:'1',label:'',next:''}], footer:'回复序号进入｜回复「返回」上一层'};
  if (type==='options') return {type:'options', title:'', url:'', mirror:'', list:'data', label:'{data.name}', value:'{data.name}', save_as:'', next:'', size:10, timeout:3, cache_ttl:0, footer:'第 {page}/{pages} 页｜回复序号或名称选择', empty:''};
  if (type==='collect') return {type:'collect', prompt:'', tip:'', save_as:'', next:'', error:'', validators:{}};
  if (type==='query') return {type:'query', title:'', url:'', mirror:'', method:'GET', timeout:3, cache_ttl:0, template:'{data}', fallback:'暂时查不到，请稍后再试', paging:{mode:''}};
  return {type:'text', content:'', news:''};
}

function stickyBlock(n){
  var cur = n.sticky === true ? 'true' : (n.sticky === false ? 'false' : '');
  return fld('粘性：停在这一屏时，用户发的内容先交给本节点',
    sel('nfSticky', [['','按类型默认（menu/options/collect 粘，query/text 不粘）'],['true','粘住：发错给提示，不进关键词'],['false','不粘：认不出就交给关键词层']], cur),
    '主菜单 root 按浮层处理：认不出的输入仍可命中关键词。');
}

function itemRowHtml(it){
  it = it || {};
  return "<div class='mi-row'>"
    + "<input class='mi-key' value='"+je(it.key||'')+"' placeholder='序号'>"
    + "<input class='mi-label' value='"+je(it.label||'')+"' placeholder='菜单文字，如：查图书'>"
    + selCls('mi-next', '', nodeOptions(it.next), it.next || '')
    + "<button type='button' class='danger' onclick='this.parentNode.remove()'>删</button></div>";
}

function menuHtml(n){
  var items = (n.items && n.items.length) ? n.items : [{key:'1',label:'',next:''}];
  return guide(['菜单就是用户在微信里看到的一列选项，他回数字就能进入下一屏。',
                '<b>①</b> 每行填一句菜单文字；<b>②</b> 右边下拉选「点了去哪个节点」；<b>③</b> 序号可不填（默认按顺序）。'])
   + sec('菜单项')
   + "<div id='nfItems'>" + items.map(itemRowHtml).join('') + "</div>"
   + "<button type='button' class='grey' onclick='addItemRow()'>+ 加一个菜单项</button>"
   + adv(fld('底部提示 footer（可选，不填用默认）', txt('nfMenuFooter', n.footer||'', '回复序号进入｜回复「返回」上一层'))
         + stickyBlock(n));
}
function addItemRow(){ $('nfItems').insertAdjacentHTML('beforeend', itemRowHtml({})); }

function optionsHtml(n){
  return guide(['这一步会去接口拉一份名单，让用户在微信里挑一个。',
                '<b>①</b> 填接口地址；<b>②</b> 点「拉取示例数据」，系统自动认出名单在哪；<b>③</b> 选「显示用户看哪一列」和「点了之后进哪个节点」。'])
   + sec('接口地址')
   + fld('', txt('nfUrl', n.url, 'https://example.com/list.json'),
         '支持 {vars.x} 占位，例如填 {vars.省份} 会把用户上一步选的值代进去。')
   + "<div id='sampleSlot'></div>"
   + sec('用户看到什么')
   + fld('显示哪一列给用户看', txt('nfLabel', n.label||'{data.name}', '{data.name}'))
   + fld('每条的数量（每页几条）', numInput('nfSize', n.size||10, 1, 50, 1))
   + sec('选中后去哪个节点')
   + fld('', nodeSel('nfNext', n.next), '下拉里只有已经建好的节点；想新建就先保存本节点，再去加下一个。')
   + adv(
       fld('清单在哪一层 list（自动识别，一般不用改）', txt('nfList', n.list||'data', 'data.list 或 data'))
       + fld('提交值模板 value（一般不用改）', txt('nfValue', n.value||'{data.name}', '{data.id}；不填则用显示文字'))
       + fld('选中后保存为变量名 save_as（下一步要用就填）', txt('nfSaveAs', n.save_as||'', '如 cat，选中后 {vars.cat} 可用'))
       + fld('底部提示 footer（可选）', txt('nfFooter', n.footer||'', '第 {page}/{pages} 页｜回复序号或名称选择'))
       + fld('空清单提示 empty（可选）', txt('nfEmpty', n.empty||'', '暂无可选项'))
       + fld('备用地址 mirror（可选，双源竞速，先成功的用）', txt('nfMirror', n.mirror||'', 'https://备用地址/index.json'))
       + "<div class='grid2'>"
       + fld('超时秒数（上限 4）', numInput('nfTimeout', n.timeout||3, 0.5, 4, 0.5))
       + fld('缓存秒数 cache_ttl（0=不缓存）', numInput('nfCache', n.cache_ttl||0, 0, 100000, 1))
       + "</div>"
       + stickyBlock(n)
     );
}

function collectHtml(n){
  var v = n.validators || {};
  var enumRaw = (v.enum||[]).join('，');
  return guide(['只是想问用户一句话（比如手机号、地区名），把回答存下来给后面用。',
                '<b>①</b> 写清楚要问什么；<b>②</b> 想校验格式就在下面填（可留空）；<b>③</b> 选回答后去哪个节点。'])
   + sec('问什么')
   + fld('', area('nfPrompt', n.prompt, '请输入……', 3), '支持 {vars.x} 占位。')
   + fld('补充一句提示（可选）', txt('nfTip', n.tip||'', '如：回复「返回」可放弃'))
   + sec('回答存成什么、去哪')
   + fld('存成变量名（后面用 {vars.这里填的名字} 取）', txt('nfSaveAs', n.save_as||'', '如 phone'))
   + fld('', nodeSel('nfNext', n.next))
   + adv(sec('格式校验（都留空＝不校验）')
       + fld('正则校验（如手机号 ^1\\d{10}$）', txt('nfRegex', v.regex||'', '^1\\d{10}$'))
       + fld('只允许这几个值（逗号分隔）', txt('nfEnum', enumRaw, '小说，科技'))
       + fld('格式不对时回什么', txt('nfError', n.error||'', '格式不对，请重新输入'))
       + stickyBlock(n));
}

function queryHtml(n){
  var p = n.paging || {};
  var mode = p.list ? 'list' : (p.param ? 'param' : '');
  var headers = n.headers ? (typeof n.headers==='string' ? n.headers : JSON.stringify(n.headers,null,2)) : '';
  return guide(['这一步去接口取数据，把结果整理成一条消息回给用户。',
                '<b>①</b> 贴接口地址；<b>②</b> 点「拉取示例数据」；<b>③</b> 勾选要显示的字段、选翻页方式，其余不用管。'])
   + sec('① 接口地址')
   + fld('', txt('nfUrl', n.url, 'https://example.com/data.json?page={page}'),
         '支持 {vars.x}（用户上一步选的值）和 {page}（当前页码）。')
   + "<div id='sampleSlot'></div>"
   + sec('② 翻页方式')
   + "<input type='hidden' id='nfPageMode' value='"+je(mode)+"'>"
   + "<div class='pg-cards' id='pgCards'>"
   +   "<button type='button' class='pg-card"+(mode===''?' active':'')+"' data-mode=''>"
   +     "<span>不分页</span><span class='pc-hint'>接口一次就把全部结果给回来，直接回一条消息</span></button>"
   +   "<button type='button' class='pg-card"+(mode==='list'?' active':'')+"' data-mode='list'>"
   +     "<span>一次取回、本地翻页</span><span class='pc-hint'>最常用：整份数据取回来，机器人自己分页，回复数字翻页</span></button>"
   +   "<button type='button' class='pg-card"+(mode==='param'?' active':'')+"' data-mode='param'>"
   +     "<span>带页码去问接口</span><span class='pc-hint'>接口自己支持 page 参数时用，每翻一页重新请求一次</span></button>"
   + "</div>"
   + "<div id='pgList' style='display:"+(mode==='list'?'block':'none')+"'>"
   +   "<div class='fld'><label>显示哪些字段（勾选后自动排版）</label><div class='pick-grid' id='pickFields'><span class='hint' style='margin:0'>先点上面的「拉取示例数据」，这里会列出可选字段</span></div></div>"
   +   "<div class='grid2'>"
   +   fld('每页几条', numInput('pgSize', p.size||10, 1, 50, 1))
   +   fld('顶部那句（可选）', txt('pgHeader', p.header||'', '共 {total} 条'))
   +   "</div>"
   + "</div>"
   + "<div id='pgParam' style='display:"+(mode==='param'?'block':'none')+"'>"
   +   "<div class='grid2'>"
   +   fld('总页数字段', txt('pgPagesPath', p.pages_path||'data.pages', 'data.pages'))
   +   fld('总条数字段', txt('pgTotalPath', p.total_path||'data.total', 'data.total'))
   +   "</div>"
   +   fld('顶部那句（可选）', txt('pgHeader2', p.header||'', '共 {total} 条'))
   + "</div>"
   + "<div id='pgNoPaging' style='display:"+(mode===''?'block':'none')+"'>"
   +   fld('回复内容怎么写', area('nfTemplate', n.template||'{data}', '{data.title}：{data.price} 元', 3),
         '点下面的字段卡片可以插入 {data.字段}。')
   + "</div>"
   + adv(
       sec('技术细节（一般不用改）')
       + "<div class='grid2'>"
       + fld('每条怎么排版 item', area('pgItem', p.item||'{index}. {data.title}', '{index}. 《{data.title}》{data.author}', 2))
       + fld('列表数据在哪一层 list', txt('pgListPath', p.list||'items', 'items'))
       + "</div>"
       + fld('分页底部那句 footer', txt('pgFooter', p.footer||'第 {page}/{pages} 页｜回复数字翻页', '第 {page}/{pages} 页｜回复数字翻页'))
       + "<div class='grid2'>"
       + fld('请求方法 method', sel('nfMethod', [['GET','GET'],['POST','POST']], n.method||'GET'))
       + fld('超时秒数（上限 4）', numInput('nfTimeout', n.timeout||3, 0.5, 4, 0.5))
       + "</div>"
       + fld('备用地址 mirror（可选，双源竞速）', txt('nfMirror', n.mirror||''))
       + fld('缓存秒数 cache_ttl（0=不缓存）', numInput('nfCache', n.cache_ttl||0, 0, 100000, 1))
       + fld('请求头 headers（JSON，可选）', area('nfHeaders', headers, '{"Authorization":"Bearer xxx"}', 3, 'code'))
       + fld('接口失败 / 超时回什么', txt('nfFallback', n.fallback||'', '暂时查不到，请稍后再试'))
       + stickyBlock(n)
     );
}
function onPagingModeChange(v){
  var l=$('pgList'), p=$('pgParam'), n=$('pgNoPaging'), hid=$('nfPageMode');
  if (hid) hid.value = v;
  if (l) l.style.display = v==='list' ? 'block' : 'none';
  if (p) p.style.display = v==='param' ? 'block' : 'none';
  if (n) n.style.display = v==='' ? 'block' : 'none';
  var cards = document.querySelectorAll('#pgCards .pg-card');
  for (var i=0;i<cards.length;i++) cards[i].classList.toggle('active', cards[i].dataset.mode===v);
  schedulePreview();
}
document.addEventListener('click', function(e){
  var c = e.target.closest('#pgCards .pg-card');
  if (c) onPagingModeChange(c.dataset.mode || '');
});

function textHtml(n){
  var news = n.news ? JSON.stringify(n.news,null,2) : '';
  return fld('正文 content（支持 {vars.x}）', area('nfContent', n.content||'', '回复文字，链接直接贴', 8))
   + fld('图文消息 news（JSON 数组，可选；填了优先于正文）', area('nfNews', news, '[{"title":"标题","description":"摘要","picUrl":"https://...","url":"https://..."}]', 5, 'code'))
   + adv(stickyBlock(n));
}

function fieldsHtml(n){
  if (n.type==='menu') return menuHtml(n);
  if (n.type==='options') return optionsHtml(n);
  if (n.type==='collect') return collectHtml(n);
  if (n.type==='query') return queryHtml(n);
  return textHtml(n);
}

/* ---------- 类型卡片 ---------- */
function renderTypeCards(cur, disabled){
  $('nfTypeCards').innerHTML = TYPE_ORDER.map(function(t){
    return "<button type='button' class='type-card"+(t===cur?' active':'')+"' data-type='"+t+"'"+(disabled?' disabled':'')+">"
      + TYPE_ICONS[t] + "<span>"+TYPE_LABEL[t]+"</span>"
      + "<span class='tc-hint'>"+(TYPE_HINT[t]||'')+"</span></button>";
  }).join('');
}
$('nfTypeCards').addEventListener('click', function(e){
  var c = e.target.closest('.type-card');
  if (!c || c.disabled) return;
  var t = c.dataset.type;
  $('nfType').value = t;
  onTypeChange(t);
  renderTypeCards(t, !editing.isNew);
});

/* ---------- 变量芯片 ---------- */
function knownVars(){
  var out = [];
  function scan(n){
    if (n && n.save_as){
      out.push(['{vars.'+n.save_as+'}', n.save_as]);
      if (n.type==='options') out.push(['{vars.'+n.save_as+'_label}', n.save_as+' 显示文字']);
    }
  }
  if (FEATURES.root) scan(FEATURES.root);
  Object.keys(FEATURES.nodes).forEach(function(k){ scan(FEATURES.nodes[k]); });
  var cur = val('nfSaveAs');
  if (cur && !out.some(function(x){ return x[0]==='{vars.'+cur+'}'; })) out.push(['{vars.'+cur+'}', cur]);
  return out;
}
function collectDataFields(){
  var set = {};
  if (sampleState){
    sampleState.paths.forEach(function(p){ (p.fields||[]).forEach(function(f){ set[f]=1; }); });
    if (sampleState.data && typeof sampleState.data==='object' && !Array.isArray(sampleState.data)){
      Object.keys(sampleState.data).forEach(function(k){ set[k]=1; });
    }
  }
  return Object.keys(set);
}
function renderChips(){
  var box = $('chipBar');
  if (!box) return;
  function group(title, items){
    if (!items.length) return '';
    return "<span class='chip group'>"+title+"</span>" + items.map(function(it){
      return "<button type='button' class='chip' data-token='"+je(it[0])+"' title='"+je(it[1]||'')+"'>"+je(it[0])+"</button>";
    }).join('');
  }
  var html = '';
  html += group('通用', [['{keyword}','用户原话'],['{index}','序号'],['{page}','当前页'],['{pages}','总页数'],['{total}','总条数']]);
  html += group('已保存变量', knownVars());
  if (sampleState) html += group('示例字段', collectDataFields().slice(0,12).map(function(f){ return ['{data.'+f+'}', f]; }));
  html += group('正则跳转', [['{0}','整段匹配'],['{1}','第 1 捕获组'],['{2}','第 2 捕获组']]);
  box.innerHTML = html;
}
$('chipBar').addEventListener('click', function(e){
  var b = e.target.closest('button.chip');
  if (b) insertNodeToken(b.dataset.token);
});
$('nodeModal').addEventListener('focusin', function(e){
  if (/^(INPUT|TEXTAREA)$/.test(e.target.tagName) && !e.target.disabled) lastNodeFocus = e.target;
});
function insertNodeToken(token){
  var el = lastNodeFocus;
  if (!el || !document.contains(el) || el.disabled){
    el = document.querySelector('#nfFields textarea:not([disabled]), #nfFields input[type=text]:not([disabled])');
  }
  if (!el){ toast('先点一下要填写的输入框'); return; }
  var s = el.value;
  var st = el.selectionStart != null ? el.selectionStart : s.length;
  var en = el.selectionEnd != null ? el.selectionEnd : st;
  el.value = s.slice(0, st) + token + s.slice(en);
  var pos = st + token.length;
  try { el.focus(); el.setSelectionRange(pos, pos); } catch(e) {}
  el.dispatchEvent(new Event('input', {bubbles:true}));
  schedulePreview();
}

/* ---------- 拉取示例数据 ---------- */
function mountSampleSlot(){
  var slot = $('sampleSlot');
  if (!slot) return;
  slot.innerHTML =
    "<div class='sample-box'>"
    + "<div class='sample-head'>"
    + "<button type='button' class='ghost sm' data-act='fetch-sample'>"
    + "<svg width='13' height='13' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'><circle cx='11' cy='11' r='7'/><line x1='21' y1='21' x2='16.5' y2='16.5'/></svg>"
    + "拉取示例数据</button>"
    + "<span class='sample-status' id='sampleStatus'>填好地址后点这里，自动识别列表和字段</span>"
    + "</div>"
    + "<div id='sampleFields'></div>"
    + "<details class='sample-json' id='sampleJsonWrap' style='display:none'><summary class='muted' style='cursor:pointer'>查看返回的示例 JSON</summary><pre id='sampleJson'></pre></details>"
    + "</div>";
}
function setSampleStatus(msg, ok){
  var s = $('sampleStatus');
  if (s){ s.textContent = msg; s.className = 'sample-status' + (ok===true?' ok':(ok===false?' err':'')); }
}
function findPathInfo(path){
  if (!sampleState) return null;
  for (var i=0;i<sampleState.paths.length;i++){ if (sampleState.paths[i].path===path) return sampleState.paths[i]; }
  return null;
}
function doFetchSample(btn){
  var url = val('nfUrl').trim();
  if (!url){ toast('先填请求地址'); return; }
  var fd = new FormData();
  fd.append('csrf', CSRF);
  fd.append('action', 'features_fetch_sample');
  fd.append('url', url);
  fd.append('method', val('nfMethod') || 'GET');
  fd.append('headers', val('nfHeaders') || '');
  fd.append('timeout', val('nfTimeout') || 4);
  fd.append('sample_vars', val('previewVars') || '{}');
  var oldHtml = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = "<span class='spin'></span> 拉取中";
  fetch('/admin', {method:'POST', body:fd, credentials:'same-origin'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      btn.disabled = false; btn.innerHTML = oldHtml;
      if (!j.ok){ setSampleStatus('拉取失败：' + j.error, false); toast('拉取失败：' + j.error); return; }
      sampleState = {data:j.data, paths:j.paths||[], url:j.url};
      setSampleStatus('成功：识别到 ' + (j.paths||[]).length + ' 个列表，可在下方快速填充', true);
      renderSampleFields(); renderChips(); renderPreview();
    })
    .catch(function(err){
      btn.disabled = false; btn.innerHTML = oldHtml;
      setSampleStatus('请求失败：' + err, false);
    });
}
function renderSampleFields(){
  var box = $('sampleFields');
  if (!box || !sampleState) return;
  var type = $('nfType').value;
  var h = '';
  if (sampleState.paths.length){
    h += "<div class='field-grid'><div class='fld'><label>列表数据路径（数组在哪一层）</label><select id='spListPath'>"
      + sampleState.paths.map(function(p){
          return "<option value='"+je(p.path)+"'>"+(p.path || '（根数组）')+"（"+p.count+" 条"+(p.fields.length ? '，字段：'+p.fields.join('/') : '')+"）</option>";
        }).join('')
      + "</select></div>";
    if (type==='options'){
      h += "<div class='fld'><label>显示文字用哪个字段</label><select id='spLabelField'></select></div>"
         + "<div class='fld'><label>提交值用哪个字段</label><select id='spValueField'></select></div>";
    }
    h += "</div>";
  }
  var allFields = collectDataFields();
  if (allFields.length && type!=='options'){
    h += "<div class='fld'><label>"+(type==='query'?'插入字段到「回复内容怎么写」（点一下插入）':'返回里的字段（点击插入到当前输入框）')+"</label><div class='chips'>"
      + allFields.slice(0,24).map(function(f){
          return "<button type='button' class='chip' data-act='sp-field' data-token='{data."+je(f)+"}'>{data."+je(f)+"}</button>";
        }).join('')
      + "</div></div>";
  }
  box.innerHTML = h;

  var cur = type==='options' ? (val('nfList') || 'data') : (val('pgListPath') || 'items');
  var selPath = $('spListPath');
  if (selPath){
    var exists = sampleState.paths.some(function(p){ return p.path===cur; });
    if (!exists && sampleState.paths.length){
      cur = sampleState.paths[0].path;
      // 配置里的路径在返回中不存在时，才同步成探测到的第一个数组
      if (type==='options'){ var li0=$('nfList'); if (li0) li0.value=cur; }
      else { var pi0=$('pgListPath'); if (pi0) pi0.value=cur; }
    }
    selPath.value = cur;
    if (type==='options'){ fillOptionFields(cur); autoFillFromPath(cur); }
    else {
      fillFieldPicker(cur);
      var it = $('pgItem');
      if (it && (!it.value.trim() || /^\\{index\\}\\s/.test(it.value.trim()))) rebuildItemTpl();
      schedulePreview();
    }
  }
  var jw = $('sampleJsonWrap');
  if (jw){
    jw.style.display = '';
    $('sampleJson').textContent = JSON.stringify(sampleState.data, null, 2).slice(0, 1800);
  }
}
function fillOptionFields(path){
  var info = findPathInfo(path);
  var fields = info ? info.fields : [];
  var lf = $('spLabelField'), vf = $('spValueField');
  if (!lf || !vf) return;
  var opts = fields.map(function(f){ return "<option value='"+je(f)+"'>"+je(f)+"</option>"; }).join('');
  lf.innerHTML = opts; vf.innerHTML = opts;
  lf.value = fields.indexOf('name')>=0 ? 'name' : (fields[0]||'');
  vf.value = fields.indexOf('id')>=0 ? 'id' : (fields[0]||'');
}
function fillItemChips(path){
  var info = findPathInfo(path);
  var box = $('pickFields');
  if (!box) return;
  var fields = (info && info.fields) || [];
  if (!fields.length){
    box.innerHTML = "<span class='hint' style='margin:0'>这个列表里没读到字段，可在高级设置里手写模板</span>";
    return;
  }
  var used = pickedFields();
  var guess = used.length ? used : fields.slice(0, Math.min(2, fields.length));
  box.innerHTML = fields.map(function(f){
    var on = guess.indexOf(f) >= 0;
    return "<label class='pick"+(on?' on':'')+"'><input type='checkbox' value='"+je(f)+"'"+(on?' checked':'')+">"
      + je(f) + "</label>";
  }).join('') + "<span class='hint' style='margin:0;width:100%'>勾几个就显示几个，顺序按这里排；想加书名号之类的细节，展开下面的高级设置改就行</span>";
}
function pickedFields(){
  var it = $('pgItem');
  if (!it) return [];
  var out = [], re = /\\{data\\.([^}]+)\\}/g, m;
  while ((m = re.exec(it.value))) out.push(m[1]);
  return out;
}
function rebuildItemTpl(){
  var box = $('pickFields'), it = $('pgItem');
  if (!box || !it) return;
  var picked = [];
  box.querySelectorAll('input[type=checkbox]').forEach(function(cb){
    if (cb.checked) picked.push(cb.value);
    var lab = cb.closest('.pick'); if (lab) lab.classList.toggle('on', cb.checked);
  });
  if (!picked.length) return;
  it.value = '{index}. ' + picked.map(function(f){ return '{data.'+f+'}'; }).join(' · ');
  schedulePreview();
}
function autoFillFromPath(path){
  var info = findPathInfo(path);
  if (!info || !info.fields || !info.fields.length) return;
  var f0 = info.fields[0];
  var type = $('nfType').value;
  if (type==='options'){
    // 只在为空或仍是骨架默认值时自动填充，绝不覆盖用户写过的模板
    if (!val('nfLabel').trim() || val('nfLabel')==='{data.name}') $('nfLabel').value = '{data.'+f0+'}';
    var idf = info.fields.indexOf('id')>=0 ? 'id' : f0;
    if (!val('nfValue').trim() || val('nfValue')==='{data.name}') $('nfValue').value = '{data.'+idf+'}';
    var lf=$('spLabelField'), vf=$('spValueField');
    if (lf) lf.value = f0;
    if (vf) vf.value = idf;
  } else if (type==='query'){
    var item = $('pgItem');
    if (item && (!item.value.trim() || item.value === '{index}. {data.title}')){
      item.value = '{index}. {data.'+f0+'}';
    }
  }
  schedulePreview();
}
$('nfFields').addEventListener('click', function(e){
  var b = e.target.closest('[data-act]');
  if (!b) return;
  var act = b.dataset.act;
  if (act==='fetch-sample') doFetchSample(b);
  else if (act==='sp-field') insertNodeToken(b.dataset.token);
  else if (act==='sp-item-field'){
    var item = $('pgItem');
    if (item){
      lastNodeFocus = item;
      insertNodeToken('{data.' + b.dataset.field + '}');
    }
  }
});
$('nfFields').addEventListener('change', function(e){
  var t = e.target;
  if (t.id==='spListPath'){
    var type = $('nfType').value;
    if (type==='options'){
      $('nfList').value = t.value;
      fillOptionFields(t.value);
      autoFillFromPath(t.value);
    } else {
      var pg = $('pgListPath'); if (pg) pg.value = t.value;
      fillItemChips(t.value);
      rebuildItemTpl();
    }
  } else if (t.closest && t.closest('#pickFields')){
    rebuildItemTpl();
  } else if (t.id==='spLabelField' && t.value){
    $('nfLabel').value = '{data.' + t.value + '}'; schedulePreview();
  } else if (t.id==='spValueField' && t.value){
    $('nfValue').value = '{data.' + t.value + '}'; schedulePreview();
  }
});

/* ---------- 轻量模板渲染（仅用于弹窗预览，规则与服务端一致） ---------- */
function jgetPath(root, path){
  if (root==null || !path) return root;
  var cur = root;
  String(path).split('.').forEach(function(seg){
    if (!seg || cur==null) return;
    var m = seg.match(/^([^\\[\\]]*)((?:\\[\\d+\\])*)$/);
    if (!m) return;
    var key = m[1], idxs = m[2];
    if (key){
      if (typeof cur!=='object' || Array.isArray(cur)) return;
      cur = cur[key];
    }
    var re = /\\[(\\d+)\\]/g, mm;
    while ((mm = re.exec(idxs))){
      var i = parseInt(mm[1],10);
      cur = Array.isArray(cur) ? cur[i] : undefined;
    }
  });
  return cur;
}
function tplRender(str, ctx){
  return String(str==null?'':str).replace(/\\{([^{}]+)\\}/g, function(_, expr){
    expr = expr.trim();
    if (/^\\d+$/.test(expr)){
      var g = ctx.groups || [];
      return g[parseInt(expr,10)] != null ? g[parseInt(expr,10)] : '';
    }
    if (expr==='keyword') return ctx.keyword || '';
    if (expr==='page' || expr==='pages' || expr==='total' || expr==='index'){
      return ctx[expr] != null ? ctx[expr] : '';
    }
    var v = jgetPath(ctx, expr);
    if (v==null) return '';
    if (typeof v==='object') return JSON.stringify(v);
    return v;
  });
}
function sampleRows(path){
  if (!sampleState) return null;
  var v = jgetPath(sampleState.data, path);
  return Array.isArray(v) ? v : null;
}
function computePages(total, size){ return Math.max(1, Math.ceil(total / Math.max(1, size))); }
function previewVars(){
  var vars = {};
  var raw = val('previewVars').trim();
  if (raw){
    try { vars = JSON.parse(raw); } catch(e){ return {__error:e.message}; }
  }
  knownVars().forEach(function(pair){
    var m = pair[0].match(/\\{vars\\.([^}]+)\\}/);
    if (!m) return;
    var full = m[1];
    if (vars[full] != null) return;
    if (/_label$/.test(full)){
      var base = full.replace(/_label$/, '');
      vars[full] = vars[base] != null ? vars[base] : '示例选项';
    } else {
      vars[full] = '示例值';
    }
  });
  return vars;
}
function renderPreview(){
  var box = $('nfPreview');
  if (!box || !editing) return;
  var type = $('nfType').value;
  var pv = previewVars();
  if (pv.__error){ box.textContent = '预览变量 JSON 解析失败：' + pv.__error; return; }
  var ctx = {vars:pv, data:null, page:1, pages:1, total:0, index:1, keyword:'小说', groups:['小说','小说']};
  var lines = [];
  try {
    if (type==='menu'){
      if (val('nfTitle')) lines.push(val('nfTitle'));
      document.querySelectorAll('#nfItems .mi-row').forEach(function(r, i){
        var k = r.querySelector('.mi-key').value.trim() || String(i+1);
        var lb = r.querySelector('.mi-label').value.trim() || '（未填文字）';
        lines.push(k + '. ' + tplRender(lb, ctx));
      });
      if (val('nfMenuFooter')) lines.push(tplRender(val('nfMenuFooter'), ctx));
    } else if (type==='options'){
      if (val('nfTitle')) lines.push(tplRender(val('nfTitle'), ctx));
      var rows = sampleRows(val('nfList') || 'data');
      var size = num('nfSize', 10);
      if (rows){
        var infoO = findPathInfo(val('nfList') || 'data');
        var totalO = infoO ? infoO.count : rows.length;
        ctx.total = totalO; ctx.pages = computePages(totalO, size);
        rows.slice(0, size).forEach(function(r, i){
          var c = clone(ctx); c.data = r; c.index = i+1;
          lines.push((i+1) + '. ' + tplRender(val('nfLabel') || '{data.name}', c));
        });
        if (val('nfFooter')) lines.push(tplRender(val('nfFooter'), ctx));
        if (infoO && infoO.count > rows.length) lines.push('（示例仅回传前 ' + rows.length + ' 条，实际共 ' + infoO.count + ' 条）');
      } else {
        lines.push('（填好地址并点「拉取示例数据」后，这里预览清单）');
        if (val('nfFooter')) lines.push(tplRender(val('nfFooter'), ctx));
      }
    } else if (type==='collect'){
      lines.push(tplRender(val('nfPrompt'), ctx));
      if (val('nfTip')) lines.push(tplRender(val('nfTip'), ctx));
    } else if (type==='query'){
      var mode = val('nfPageMode');
      if (mode==='list'){
        var rows2 = sampleRows(val('pgListPath') || 'items');
        var size2 = num('pgSize', 10);
        if (rows2){
          var info2 = findPathInfo(val('pgListPath') || 'items');
          var total2 = info2 ? info2.count : rows2.length;
          ctx.total = total2; ctx.pages = computePages(total2, size2);
          if (val('pgHeader')) lines.push(tplRender(val('pgHeader'), ctx));
          rows2.slice(0, size2).forEach(function(r, i){
            var c = clone(ctx); c.data = r; c.index = i+1;
            lines.push(tplRender(val('pgItem') || '{data}', c));
          });
          if (val('pgFooter')) lines.push(tplRender(val('pgFooter'), ctx));
          if (info2 && info2.count > rows2.length) lines.push('（示例仅回传前 ' + rows2.length + ' 条，实际共 ' + info2.count + ' 条）');
        } else {
          lines.push('（拉取示例数据后预览列表；也可以先写好下面的模板）');
        }
      } else {
        var tpl = val('nfTemplate') || '';
        if (sampleState){
          ctx.data = sampleState.data;
          lines.push(tplRender(tpl || '{data}', ctx));
        } else if (tpl && tpl.indexOf('{data') === -1){
          lines.push(tplRender(tpl, ctx));
        } else {
          lines.push('（点「拉取示例数据」后，这里按模板渲染真实字段）');
        }
      }
    } else {
      lines.push(tplRender(val('nfContent'), ctx));
    }
  } catch(e){
    lines.push('预览出错：' + e.message);
  }
  box.innerHTML = '';
  var user = document.createElement('div');
  user.className = 'bubble user';
  user.textContent = ctx.keyword;
  var bot = document.createElement('div');
  bot.className = 'bubble';
  bot.textContent = lines.join('\\n');
  box.appendChild(user);
  box.appendChild(bot);
}
function schedulePreview(){
  clearTimeout(previewTimer);
  previewTimer = setTimeout(renderPreview, 160);
}
$('nfFields').addEventListener('input', schedulePreview);
$('nfFields').addEventListener('change', schedulePreview);
$('previewVars').addEventListener('input', schedulePreview);

/* ---------- 弹窗开关 / 类型切换 ---------- */
function showModal(){
  var d = editing.draft;
  sampleState = null;
  $('nodeModalTitle').textContent = editing.isRoot ? '编辑主菜单（root）' : (editing.isNew ? '新增节点' : '编辑节点 ' + editing.id);
  $('nfId').value = editing.isRoot ? 'root' : (editing.id || autoId(d.type));
  $('nfId').disabled = !editing.isNew;
  $('nfType').innerHTML = TYPE_ORDER.map(function(t){
    return "<option value='"+t+"'>"+TYPE_LABEL[t]+'（'+t+'）</option>';
  }).join('');
  $('nfType').value = d.type || 'text';
  $('nfType').disabled = !editing.isNew;
  renderTypeCards(d.type || 'text', !editing.isNew);
  $('nfTitle').value = d.title || '';
  $('nfFields').innerHTML = fieldsHtml(d);
  mountSampleSlot();
  renderChips();
  $('nodeModal').classList.add('open');
  renderPreview();
}
function closeNodeModal(){ $('nodeModal').classList.remove('open'); }

function collectCommon(){
  editing.draft.title = $('nfTitle').value.trim();
  var st = $('nfSticky');
  if (st) editing.draft.sticky = st.value==='' ? undefined : (st.value==='true');
}
function onTypeChange(t){
  collectCommon();
  var title = editing.draft.title;
  var sticky = editing.draft.sticky;
  editing.draft = skeleton(t);
  editing.draft.title = title;
  if (sticky !== undefined) editing.draft.sticky = sticky;
  // 新建节点时，ID 跟着类型自动换个更贴切的名字；用户手动改过就不动它
  if (editing && editing.isNew){
    var cur = val('nfId');
    if (!cur || /^(menu|options|collect|query|text)_\\d+$/.test(cur)) $('nfId').value = autoId(t);
  }
  $('nfFields').innerHTML = fieldsHtml(editing.draft);
  mountSampleSlot();
  renderChips();
  renderPreview();
}

function parseJsonOrThrow(id, label){
  var raw = val(id).trim();
  if (!raw) return undefined;
  try { return JSON.parse(raw); }
  catch(e){ throw new Error(label + ' 的 JSON 格式不对：' + e.message); }
}

function readTypeInto(type, node){
  if (type==='menu'){
    var items=[];
    var rows=document.querySelectorAll('#nfItems .mi-row');
    for (var i=0;i<rows.length;i++){
      var key=rows[i].querySelector('.mi-key').value.trim();
      var label=rows[i].querySelector('.mi-label').value.trim();
      var next=rows[i].querySelector('.mi-next').value.trim();
      if (!label) return '第 '+(i+1)+' 个菜单项没有文字';
      items.push({key:key||String(i+1), label:label, next:next||'none'});
    }
    if (!items.length) return '菜单至少要有一个菜单项';
    node.items=items;
    var f=val('nfMenuFooter').trim(); if (f) node.footer=f;
    return '';
  }
  if (type==='options'){
    node.url=val('nfUrl').trim(); if(!node.url) return '选项清单必须填请求地址 URL';
    var m=val('nfMirror').trim(); if(m) node.mirror=m;
    node.list=val('nfList').trim()||'data';
    node.label=val('nfLabel').trim()||'{data}';
    node.value=val('nfValue').trim()||'{data}';
    var sa=val('nfSaveAs').trim(); if(sa) node.save_as=sa;
    node.next=val('nfNext').trim(); if(!node.next) return '选项清单必须填「选中后进入节点 next」';
    node.size=num('nfSize',10); node.timeout=num('nfTimeout',3); node.cache_ttl=num('nfCache',0);
    var ft=val('nfFooter').trim(); if(ft) node.footer=ft;
    var em=val('nfEmpty').trim(); if(em) node.empty=em;
    return '';
  }
  if (type==='collect'){
    node.prompt=val('nfPrompt').trim(); if(!node.prompt) return '收集节点必须填提问语';
    var tip=val('nfTip').trim(); if(tip) node.tip=tip;
    var sa2=val('nfSaveAs').trim(); if(sa2) node.save_as=sa2;
    node.next=val('nfNext').trim(); if(!node.next) return '收集节点必须填「校验通过后进入 next」';
    var v={};
    var rx=val('nfRegex').trim(); if(rx) v.regex=rx;
    var en=val('nfEnum').trim();
    if(en) v.enum=en.split(/[,，]/).map(function(s){return s.trim();}).filter(Boolean);
    if(Object.keys(v).length) node.validators=v;
    var er=val('nfError').trim(); if(er) node.error=er;
    return '';
  }
  if (type==='query'){
    node.url=val('nfUrl').trim(); if(!node.url) return '查询节点必须填请求地址 URL';
    var m2=val('nfMirror').trim(); if(m2) node.mirror=m2;
    node.method=val('nfMethod')||'GET';
    node.timeout=num('nfTimeout',3); node.cache_ttl=num('nfCache',0);
    var hd=parseJsonOrThrow('nfHeaders','请求头'); if(hd && Object.keys(hd).length) node.headers=hd;
    var tpl=val('nfTemplate'); if(tpl.trim()) node.template=tpl;
    var mode=val('nfPageMode');
    if(mode==='list'){
      node.paging={list:val('pgListPath').trim()||'items', item:val('pgItem').trim()||'{data}',
        size:num('pgSize',10), header:val('pgHeader').trim(), footer:val('pgFooter').trim()};
      if(!node.paging.header) delete node.paging.header;
      if(!node.paging.footer) delete node.paging.footer;
    } else if(mode==='param'){
      node.paging={param:'{page}', pages_path:val('pgPagesPath').trim()||'data.pages',
        total_path:val('pgTotalPath').trim()||'data.total',
        header:val('pgHeader2').trim(), footer:val('pgFooter').trim()};
      if(!node.paging.header) delete node.paging.header;
      if(!node.paging.footer) delete node.paging.footer;
    }
    var fb=val('nfFallback').trim(); if(fb) node.fallback=fb;
    return '';
  }
  var content=val('nfContent');
  var news=parseJsonOrThrow('nfNews','图文消息');
  if(!content.trim() && !(news && news.length)) return '文本节点要填正文或图文消息';
  if(content.trim()) node.content=content;
  if(news && news.length) node.news=news;
  return '';
}

function saveNode(){
  try {
    collectCommon();
    var type=$('nfType').value;
    var id=$('nfId').value.trim();
    if (editing.isNew){
      if(!id) id = autoId(type);
      if(!/^[A-Za-z0-9_.-]+$/.test(id)){ toast('节点标识只能用英文、数字、下划线、点、连字符'); return; }
      if(id==='root'){ toast('root 是保留标识，主菜单请点列表第一行的「编辑」'); return; }
      if(FEATURES.nodes[id]){ toast('这个节点标识已经被占用了，换一个（右上角可以改）'); return; }
    } else {
      id = editing.isRoot ? 'root' : editing.id;
    }
    var node={type:type};
    if(editing.draft.title) node.title=editing.draft.title;
    var err=readTypeInto(type, node);
    if(err){ toast(err); return; }
    if(editing.draft.sticky !== undefined) node.sticky=editing.draft.sticky;
    if(editing.isRoot){ FEATURES.root=node; }
    else if(editing.isNew){ FEATURES.nodes[id]=node; }
    else { delete FEATURES.nodes[editing.id]; FEATURES.nodes[id]=node; }
    closeNodeModal(); renderNodeList(); syncHidden();
    toast('节点已暂存，点右上角「保存到服务器」生效');
  } catch(e){ toast(e.message); }
}

function allIds(){ var ids=Object.keys(FEATURES.nodes); if(FEATURES.root) ids.unshift('root'); return ids; }
function nodeSummary(n){
  if(!n) return '';
  if(n.type==='menu') return (n.items||[]).length+' 个菜单项';
  if(n.type==='options' || n.type==='collect') return '→ '+(n.next||'（未配）');
  if(n.type==='query'){
    var pg=n.paging ? (n.paging.list?'本地分页':(n.paging.param?'接口分页':'不分页')) : '不分页';
    return pg+(n.url?' · '+String(n.url).replace(/^https?:\\/\\//,'').slice(0,42):'');
  }
  return (n.content||'').replace(/\\s+/g,' ').slice(0,42);
}
/* ---------- 竖向步骤流 ---------- */
function nodeLabel(id){
  if(!id) return '';
  if(id==='root') return '主菜单';
  if(id==='back') return '返回上一层';
  if(id==='none') return '';
  var n = FEATURES.nodes[id];
  return n && n.title ? n.title : (n ? (TYPE_LABEL[n.type]||id) : id+'（不存在）');
}
function flowCardHtml(id, isRoot, seen, isLast, fromTxt){
  var n = isRoot ? FEATURES.root : FEATURES.nodes[id];
  if(!n) return '';
  var idx = seen.count = (seen.count||0) + 1;
  var title = n.title || (n.type==='text' ? (n.content||'').slice(0,16) : TYPE_LABEL[n.type]);
  var acts = "<button type='button' class='ghost' data-act='node-edit' data-id='"+je(id)+"' data-root='"+(isRoot?1:0)+"'>编辑</button>";
  if(!isRoot) acts += "<button type='button' class='grey' data-act='node-del' data-id='"+je(id)+"'>删除</button>";

  var sum = '';
  var branch = '';
  if(n.type==='menu'){
    var items = n.items || [];
    sum = '用户回复序号进入下一屏，共 '+items.length+' 项';
    branch = "<div class='flow-branch'>";
    items.forEach(function(it,i){
      var key = it.key || String(i+1);
      var tgt = it.next && it.next!=='none' ? it.next : '';
      branch += "<div><span class='bs-key'>"+je(key)+"</span>"+je(it.label||'（未填文字）')
        + (tgt ? " <span class='muted'>→ "+je(nodeLabel(tgt))+"</span> <span class='bs-tag'>"+je(tgt)+"</span>"
                : " <span class='muted'>· 还没接下一步</span> <button type='button' class='sm ghost' data-act='wiz-item' data-id='"+je(id)+"' data-root='"+(isRoot?1:0)+"' data-item='"+i+"'>＋ 接上</button>")
        + "</div>";
    });
    branch += "</div>";
  } else if(n.type==='options'){
    sum = '从接口拉名单：<code>'+je(String(n.url||'（没填地址）').slice(0,64))+'</code>';
    branch = "<div class='flow-branch'><span class='muted'>用户选中后</span> "
      + (n.next ? "→ "+je(nodeLabel(n.next)) : "还没接下一步 <button type='button' class='sm ghost' data-act='wiz-node' data-id='"+je(id)+"'>＋ 接上</button>") + "</div>";
  } else if(n.type==='collect'){
    sum = '问：'+je(String(n.prompt||'（没填问题）').slice(0,60));
    branch = "<div class='flow-branch'><span class='muted'>回答后</span> "
      + (n.next ? "→ "+je(nodeLabel(n.next)) : "还没接下一步 <button type='button' class='sm ghost' data-act='wiz-node' data-id='"+je(id)+"'>＋ 接上</button>") + "</div>";
  } else if(n.type==='query'){
    var p = n.paging || {};
    var modeTxt = p.list ? '一次取回本地翻页' : (p.param ? '带页码问接口' : '不分页');
    sum = '查接口：<code>'+je(String(n.url||'（没填地址）').slice(0,64))+'</code> · '+je(modeTxt);
    branch = (p.list || p.param)
      ? "<div class='flow-branch'><span class='muted'>翻页都在本屏内完成，用户回复数字即可</span></div>" : '';
  } else {
    sum = je(String(n.content||'（空）').replace(/\\s+/g,' ').slice(0,70));
  }

  return "<div class='flow-step"+(isLast?' is-last':'')+"'>"
    + "<div class='flow-card"+(isRoot?' is-root':'')+"'>"
    +   (fromTxt ? "<div class='flow-from'>↳ "+je(fromTxt)+"</div>" : "")
    +   "<div class='flow-head'>"
    +     "<span class='flow-idx'>第 "+idx+" 步</span>"
    +     "<span class='flow-name'>"+je(title)+"</span>"
    +     "<span class='type-badge t-"+je(n.type)+"'>"+je(TYPE_LABEL[n.type]||n.type)+"</span>"
    +     (isRoot ? "<span class='tag tag-goto'>主菜单</span>" : "")
    +     "<span class='flow-acts'>"+acts+"</span>"
    +   "</div>"
    +   "<div class='flow-sum'>"+sum+"</div>"
    +   branch
    + "</div></div>";
}
function renderFlow(){
  var box = $('flowView');
  if(!box) return;
  var html = '';
  var seen = {ids:{}, count:0};
  if(!FEATURES.root){
    html = "<div class='flow-empty'>"
      + "<div class='fe-ico'>🧭</div>"
      + "<h3>还没有流程，从第一屏开始搭</h3>"
      + "<p>主菜单就是用户发「菜单」时看到的那一屏。先建它，再一步一步往下接。</p>"
      + "<button type='button' id='flowStart'>开始搭建（向导）</button>"
      + "</div>";
  } else {
    var queue = [{id:'root', isRoot:true, depth:0}];
    var order = [];
    var fromMap = {};
    while (queue.length && order.length < 40){
      var cur = queue.shift();
      if (seen.ids[cur.id]) continue;
      seen.ids[cur.id] = 1;
      order.push(cur);
      var n = cur.isRoot ? FEATURES.root : FEATURES.nodes[cur.id];
      if (!n) continue;
      var kids = [];
      var who = nodeLabel(cur.id);
      if (n.type==='menu'){
        (n.items||[]).forEach(function(it,i){
          if (it.next && it.next!=='none' && it.next!=='back'){
            kids.push({id:it.next, isRoot:false});
            if(!fromMap[it.next]) fromMap[it.next] = '接在「'+who+'」第 '+(it.key||String(i+1))+' 项之后';
          }
        });
      } else if (n.next && n.next!=='none' && n.next!=='back'){
        kids.push({id:n.next, isRoot:false});
        if(!fromMap[n.next]) fromMap[n.next] = '接在「'+who+'」之后';
      }
      queue = kids.concat(queue);
    }
    html = order.map(function(it,i){
      return flowCardHtml(it.id, it.isRoot, seen, i===order.length-1, it.isRoot ? '' : (fromMap[it.id]||''));
    }).join('');
    html += "<div class='flow-add'><button type='button' data-act='wiz-root'>＋ 在主菜单里加一项</button></div>";
    var orphans = Object.keys(FEATURES.nodes).filter(function(id){ return !seen.ids[id]; }).sort();
    if (orphans.length){
      html += "<div class='flow-branch' style='margin-left:34px'><b>还没接进流程的节点（"+orphans.length+" 个）</b><br>"
        + orphans.slice(0,12).map(function(id){
            return "<span class='bs-key'>"+je(nodeLabel(id))+"</span> <span class='bs-tag'>"+je(id)+"</span> "
              + "<button type='button' class='sm ghost' data-act='node-edit' data-id='"+je(id)+"' data-root='0'>编辑</button>";
          }).join('<br>')
        + (orphans.length>12 ? '<br>…' : '') + "</div>";
    }
  }
  box.innerHTML = html;
  $('nodeCountLine').textContent = allIds().length ? '共 '+allIds().length+' 个节点' : '';
  var dl=$('nfNodeList');
  if(dl) dl.innerHTML=allIds().map(function(id){ return "<option value='"+je(id)+"'>"; }).join('');
  var st = $('flowStart');
  if (st) st.addEventListener('click', function(){ openWizardStart(); });
}
function renderNodeList(){ renderFlow(); }
function openNodeAdd(){ openWizardStart(); }
function openNodeEdit(id,isRoot){
  var n=isRoot ? FEATURES.root : FEATURES.nodes[id];
  if(!n) return;
  editing={isNew:false,id:id,isRoot:isRoot,draft:clone(n)};
  showModal();
}

/* ================================================================
   分步向导：一次只问一件事，问完自动把节点接进流程
   ================================================================ */
var wiz = null;
var WIZ_TYPE_ORDER = ['menu','options','collect','query','text'];
function openWizardStart(){ startWizard({parentId:'', itemIndex:null, mode: FEATURES.root ? 'child' : 'root'}); }
function startWizard(cfg){
  wiz = {
    step: 1,
    mode: cfg.mode || 'child',          // root=建主菜单 / child=接在某个节点后面 / loose=单独建
    parentId: cfg.parentId || '',
    parentRoot: !!cfg.parentRoot,
    itemIndex: (cfg.itemIndex==null ? null : cfg.itemIndex),
    itemLabel: cfg.itemLabel || '',
    type: cfg.mode==='root' ? 'menu' : '',
    title: '', body: '', url: '', saveAs: '', again: true
  };
  $('wizModal').classList.add('open');
  renderWiz();
}
function closeWiz(){ $('wizModal').classList.remove('open'); wiz = null; }
function wizParentNode(){
  if(!wiz || !wiz.parentId) return null;
  return wiz.parentRoot ? FEATURES.root : FEATURES.nodes[wiz.parentId];
}
function wizStepNames(){
  return wiz && wiz.mode==='root' ? ['第一步做什么','写主菜单','之后怎么办'] : ['这一步做什么','填最关键的一项','后面还要接吗'];
}
function renderWizSteps(){
  var names = wizStepNames();
  var html = '';
  names.forEach(function(nm,i){
    var st = (i+1) < wiz.step ? 'done' : ((i+1)===wiz.step ? 'on' : '');
    html += "<span class='ws "+st+"'><i>"+(i+1)+"</i>"+nm+"</span>";
    if (i < names.length-1) html += "<span class='wsep'></span>";
  });
  $('wizSteps').innerHTML = html;
  $('wizBack').style.visibility = wiz.step>1 ? 'visible' : 'hidden';
  $('wizNext').textContent = wiz.step===3 ? '完成' : '下一步';
}
function renderWiz(){
  renderWizSteps();
  var b = $('wizBody');
  if (wiz.step===1){
    b.innerHTML = "<p class='wiz-q'>这一步用户会看到什么？</p>"
      + "<p class='wiz-sub'>先选形状，细节后面还能改。</p>"
      + "<div class='wiz-choices'>" + WIZ_TYPE_ORDER.map(function(t){
          var dis = (wiz.mode==='root' && t!=='menu');
          return "<button type='button' class='wiz-choice"+(wiz.type===t?' on':'')+"' data-wt='"+t+"'"
            + (dis?" disabled style='opacity:.45'":"")+">"
            + "<span class='wc-ico'>"+TYPE_ICONS[t]+"</span>"
            + "<span><span class='wc-t'>"+TYPE_LABEL[t]+"</span><span class='wc-d'>"+(TYPE_HINT[t]||'')+"</span></span></button>";
        }).join('') + "</div>";
  } else if (wiz.step===2){
    var t = wiz.type;
    var q = '', sub = '', field = '';
    if (t==='menu'){
      q = wiz.mode==='root' ? '主菜单上有哪几项？' : '这一屏的菜单上有哪几项？';
      sub = '一行写一项，序号自动排；先不用管每一项通向哪里，下一屏再一个个接。';
      field = "<textarea id='wizBodyInput' rows='5' spellcheck='false' placeholder='查图书\\n关于本机器人'>"+je(wiz.body)+"</textarea>";
    } else if (t==='text'){
      q = '要回给用户什么话？';
      sub = '直接写，可以换行；链接直接贴。';
      field = "<textarea id='wizBodyInput' rows='5' spellcheck='false' placeholder='例如：暂时没有这项数据，回复「菜单」看其他功能。'>"+je(wiz.body)+"</textarea>";
    } else if (t==='collect'){
      q = '要问用户什么？';
      sub = '用户回复的内容会存下来，后面步骤可以引用。';
      field = "<input type='text' id='wizBodyInput' value='"+je(wiz.body)+"' placeholder='请输入手机号'>"
        + "<label style='margin-top:14px'>存成变量名（可选，英文）</label>"
        + "<input type='text' id='wizSaveAs' value='"+je(wiz.saveAs)+"' placeholder='phone'>";
    } else if (t==='options' || t==='query'){
      q = '接口地址是什么？';
      sub = '支持 {vars.x} 占位。填完点下面的「拉取出数据」，系统自己认字段、自己排分页。';
      field = "<input type='text' id='wizBodyInput' value='"+je(wiz.url)+"' placeholder='https://example.com/list.json'>"
        + "<div class='sample-box' style='margin-top:12px'>"
        +   "<div class='sample-head'>"
        +   "<button type='button' class='ghost sm' data-act='wiz-sample'><svg width='13' height='13' viewBox='0 0 24 24' fill='none' stroke='currentColor' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'><circle cx='11' cy='11' r='7'/><line x1='21' y1='21' x2='16.5' y2='16.5'/></svg> 拉取出数据</button>"
        +   "<span class='sample-status' id='wizSampleStatus'>可选：点一下就能自动认出列表和字段</span>"
        +   "</div><div id='wizSampleFields'></div>"
        + "</div>";
    }
    var labelField = '';
    if (wiz.mode==='child' && wiz.parentId && wiz.itemIndex===null){
      var pn = wizParentNode();
      if (pn && pn.type==='menu'){
        labelField = "<label style='margin-top:14px'>这一项在菜单里叫什么</label>"
          + "<input type='text' id='wizLabelInput' value='"+je(wiz.itemLabel)+"' placeholder='如：查图书'>";
      }
    }
    b.innerHTML = "<p class='wiz-q'>"+q+"</p><p class='wiz-sub'>"+sub+"</p>" + field + labelField;
    setTimeout(function(){
      var el = $('wizBodyInput'); if (el) el.focus();
    }, 60);
  } else {
    var hasMenu = wiz.type==='menu';
    b.innerHTML = "<p class='wiz-q'>"+(hasMenu?'接下来把菜单项接上吗？':'这一步之后还要接吗？')+"</p>"
      + "<p class='wiz-sub'>"+(hasMenu?'菜单每一项都可以单独往下接，先接第一项也行。':'不加的话，这一步就是终点：回完就结束。')+"</p>"
      + "<div class='wiz-choices'>"
      +   "<button type='button' class='wiz-choice"+(wiz.again?' on':'')+"' data-wa='1'>"
      +     "<span class='wc-ico'>"+TYPE_ICONS.collect+"</span>"
      +     "<span><span class='wc-t'>继续，接着加下一步</span><span class='wc-d'>保存后自动带着新节点继续问，一路把流程串完</span></span></button>"
      +   "<button type='button' class='wiz-choice"+(wiz.again?'':' on')+"' data-wa='0'>"
      +     "<span class='wc-ico'>"+TYPE_ICONS.text+"</span>"
      +     "<span><span class='wc-t'>先到这里</span><span class='wc-d'>保存并回到流程视图，之后想接再点「＋ 接上」</span></span></button>"
      + "</div>";
  }
}
$('wizBody').addEventListener('click', function(e){
  var c = e.target.closest('.wiz-choice');
  if (c && !c.disabled){
    if (c.dataset.wt){ wiz.type = c.dataset.wt; renderWiz(); }
    else if (c.dataset.wa){ wiz.again = c.dataset.wa === '1'; renderWiz(); }
    return;
  }
  var f = e.target.closest("[data-act='wiz-sample']");
  if (f) wizFetch(f);
});
/* 向导里的一键识别：拉一次接口，把列表路径和字段记下来 */
function wizFetch(btn){
  var i1 = $('wizBodyInput');
  if (i1) wiz.url = i1.value.trim();
  if (!wiz.url){ toast('先填接口地址'); return; }
  var fd = new FormData();
  fd.append('csrf', CSRF);
  fd.append('action', 'features_fetch_sample');
  fd.append('url', wiz.url);
  fd.append('method', 'GET');
  fd.append('headers', '');
  fd.append('timeout', '4');
  fd.append('sample_vars', '{}');
  var old = btn.innerHTML;
  btn.disabled = true; btn.innerHTML = "<span class='spin'></span> 拉取中";
  fetch('/admin', {method:'POST', body:fd, credentials:'same-origin'})
    .then(function(r){ return r.json(); })
    .then(function(j){
      btn.disabled = false; btn.innerHTML = old;
      var st = $('wizSampleStatus');
      if (!j.ok){
        if (st){ st.textContent = '拉取失败：' + j.error; st.className = 'sample-status err'; }
        toast('拉取失败：' + j.error);
        return;
      }
      var paths = j.paths || [];
      wiz.detected = {data:j.data, paths:paths, url:j.url};
      var p = paths[0];
      if (st){
        st.textContent = p ? ('成功：认出 '+p.count+' 条数据，字段 '+p.fields.slice(0,4).join(' / ')) : '拉到数据了，但没找到列表（可以保存后进详情手改）';
        st.className = 'sample-status ' + (p ? 'ok' : 'err');
      }
      var box = $('wizSampleFields');
      if (box && p){
        box.innerHTML = "<div class='hint' style='margin:6px 0 0'>保存后："
          + (wiz.type==='query' ? '把这一屏排成 10 条一页，用户回数字翻页' : '把这个列表直接摆给用户挑')
          + "。想改细节保存后点「编辑」。</div>";
      }
    })
    .catch(function(err){
      btn.disabled = false; btn.innerHTML = old;
      toast('请求失败：' + err);
    });
}
function wizCollect(){
  var i1 = $('wizBodyInput');
  if (i1) wiz.body = i1.value;
  var i2 = $('wizSaveAs');
  if (i2) wiz.saveAs = i2.value.trim();
  var i3 = $('wizLabelInput');
  if (i3) wiz.itemLabel = i3.value.trim();
  if (wiz.type==='options' || wiz.type==='query') wiz.url = (i1 ? i1.value.trim() : wiz.url);
}
function wizPrev(){
  if (!wiz || wiz.step<=1) return;
  wizCollect();
  wiz.step--;
  renderWiz();
}
function wizGo(){
  if (!wiz) return;
  if (wiz.step===1){
    if (!wiz.type){ toast('先选一下这一步做什么'); return; }
    wiz.step = 2; renderWiz(); return;
  }
  if (wiz.step===2){
    wizCollect();
    if (wiz.type==='menu'){
      if (!wiz.body.trim()){ toast('至少写一行菜单文字'); return; }
    } else if (wiz.type==='options' || wiz.type==='query'){
      if (!wiz.url){ toast('先填接口地址'); return; }
    } else if (wiz.type==='collect' || wiz.type==='text'){
      if (!wiz.body.trim()){ toast('这一项还不能空着'); return; }
    }
    if (wiz.mode==='child' && wizParentNode() && wizParentNode().type==='menu'
        && wiz.itemIndex===null && !wiz.itemLabel){
      toast('写一下这一项在菜单里叫什么'); return;
    }
    wiz.step = 3; renderWiz(); return;
  }
  // 第三步：完成
  var newId = buildNodeFromWiz();
  if (!newId) return;
  var again = wiz.again, type = wiz.type;
  closeWiz(); renderFlow(); syncHidden();
  toast('已加一步，记得点右上角「保存到服务器」');
  if (again){
    // 菜单：接着接第一项；其他类型：接着往下一屏接
    var nextCfg = {mode:'child', parentId:newId};
    if (type==='menu'){
      nextCfg.itemIndex = 0;
      nextCfg.itemLabel = '';
    }
    startWizard(nextCfg);
  }
}
function buildNodeFromWiz(){
  var t = wiz.type;
  var node = skeleton(t);
  var lines = String(wiz.body||'').split(/\\r?\\n/).map(function(s){ return s.trim(); }).filter(Boolean);
  if (t==='menu'){
    node.items = lines.map(function(lb,i){ return {key:String(i+1), label:lb, next:'none'}; });
    node.footer = '回复序号进入｜回复「返回」上一层';
  } else if (t==='text'){
    node.content = wiz.body;
  } else if (t==='collect'){
    node.prompt = wiz.body;
    if (wiz.saveAs) node.save_as = wiz.saveAs;
  } else if (t==='options'){
    node.url = wiz.url; node.next = '';
    var op = wiz.detected && wiz.detected.paths[0];
    node.list = op ? (op.path || 'data') : 'data';
  } else if (t==='query'){
    node.url = wiz.url;
    var dp = wiz.detected && wiz.detected.paths[0];
    if (dp){
      var fs = (dp.fields || []).filter(function(f){ return f.indexOf('id')<0; }).slice(0, 2);
      if (!fs.length) fs = (dp.fields || []).slice(0, 2);
      node.paging = {
        list: dp.path || 'items',
        size: 10,
        item: '{index}. ' + fs.map(function(f){ return '{data.' + f + '}'; }).join(' · ')
      };
    } else {
      node.paging = {};
    }
  }
  var parent = wizParentNode();
  var newId;
  if (wiz.mode==='root' || !FEATURES.root){
    newId = 'root';
    FEATURES.root = node;
  } else {
    newId = autoId(t);
    FEATURES.nodes[newId] = node;
  }
  // 接线
  if (parent && newId !== 'root'){
    if (parent.type==='menu'){
      if (!Array.isArray(parent.items)) parent.items = [];
      if (wiz.itemIndex==null){
        parent.items.push({key:String(parent.items.length+1), label:(wiz.itemLabel||nodeTitleOf(node)), next:newId});
      } else if (parent.items[wiz.itemIndex]){
        parent.items[wiz.itemIndex].next = newId;
      } else {
        parent.items.push({key:String(parent.items.length+1), label:(wiz.itemLabel||nodeTitleOf(node)), next:newId});
      }
    } else {
      parent.next = newId;
    }
  }
  return newId;
}
function nodeTitleOf(n){
  if (!n) return '';
  if (n.title) return n.title;
  if (n.type==='menu') return '菜单';
  if (n.type==='text') return String(n.content||'').slice(0,10) || '文案';
  if (n.type==='collect') return String(n.prompt||'').slice(0,10) || '提问';
  return TYPE_LABEL[n.type] || '节点';
}
/* 流程卡片上的按钮 */
$('flowView').addEventListener('click', function(e){
  var b = e.target.closest('[data-act]');
  if (!b) return;
  var act = b.dataset.act, id = b.dataset.id, isRoot = b.dataset.root==='1';
  if (act==='node-edit') openNodeEdit(id, isRoot);
  else if (act==='node-del') deleteNode(id);
  else if (act==='wiz') startWizard({mode:'child', parentId:id, parentRoot:isRoot, itemIndex:null});
  else if (act==='wiz-item') startWizard({mode:'child', parentId:id, parentRoot:isRoot, itemIndex:Number(b.dataset.item)});
  else if (act==='wiz-root') startWizard({mode:'child', parentId:'root', parentRoot:true, itemIndex:null});
});
var pendingCopyId = null;
function copyNode(id){
  pendingCopyId = id;
  var input = $('copyNodeId');
  input.value = id + '_copy';
  $('nodeCopyModal').classList.add('open');
  setTimeout(function(){ input.focus(); input.select(); }, 60);
}
function closeNodeCopy(){
  $('nodeCopyModal').classList.remove('open');
  pendingCopyId = null;
}
function confirmCopyNode(){
  if (!pendingCopyId) return;
  var nid = ($('copyNodeId').value || '').trim();
  if (!nid){ toast('请填写新节点 ID'); return; }
  if (!/^[A-Za-z0-9_.-]+$/.test(nid) || FEATURES.nodes[nid]){ toast('ID 不合法或已存在'); return; }
  FEATURES.nodes[nid] = clone(FEATURES.nodes[pendingCopyId]);
  closeNodeCopy();
  renderNodeList(); syncHidden();
  toast('已复制为 ' + nid);
}
$('nodeCopyOk').addEventListener('click', confirmCopyNode);
$('copyNodeId').addEventListener('keydown', function(e){
  if (e.key === 'Enter'){ e.preventDefault(); confirmCopyNode(); }
});
function findRefs(id){
  var refs=[];
  function scan(owner,n){
    if(!n || typeof n!=='object') return;
    if(n.next===id) refs.push(owner+'.next');
    (n.items||[]).forEach(function(it,i){ if(it && it.next===id) refs.push(owner+'.items['+i+']'); });
  }
  if(FEATURES.root) scan('root', FEATURES.root);
  Object.keys(FEATURES.nodes).forEach(function(k){ scan(k, FEATURES.nodes[k]); });
  try {
    (typeof RULES!=='undefined' ? RULES : []).forEach(function(r,i){
      if(r && r.action==='goto' && r.target===id) refs.push('关键词规则第 '+(i+1)+' 条「'+(r.keywords||[]).join(',')+'」');
    });
  } catch(e){}
  return refs;
}
var pendingDeleteId = null;
function deleteNode(id){
  var refs = findRefs(id);
  var msg = '确定删除节点「' + id + '」吗？';
  if (refs.length) msg += '\\n\\n仍有 ' + refs.length + ' 处引用它：\\n- ' + refs.slice(0,8).join('\\n- ') + (refs.length>8 ? '\\n- …' : '') + '\\n删除后这些流程可能报错，建议先改引用。';
  $('nodeDeleteText').textContent = msg;
  pendingDeleteId = id;
  $('nodeDeleteModal').classList.add('open');
}
function closeNodeDelete(){
  $('nodeDeleteModal').classList.remove('open');
  pendingDeleteId = null;
}
$('nodeDeleteOk').addEventListener('click', function(){
  if (!pendingDeleteId) return;
  delete FEATURES.nodes[pendingDeleteId];
  closeNodeDelete();
  renderNodeList(); syncHidden();
  toast('已删除（记得保存到服务器）');
});
function syncHidden(){
  var s=JSON.stringify(FEATURES,null,2);
  $('featuresJsonHidden').value=s;
  if(!jsonMode) $('featuresJsonVisible').value=s;
}
function toggleMode(){
  if(!jsonMode){
    $('featuresJsonVisible').value=JSON.stringify(FEATURES,null,2);
    $('visualMode').style.display='none';
    $('jsonMode').style.display='';
    $('modeToggle').textContent='切回可视化编辑';
    jsonMode=true;
  } else {
    var parsed;
    try { parsed=JSON.parse($('featuresJsonVisible').value); }
    catch(e){ toast('JSON 解析失败：'+e.message); return; }
    if(!parsed || typeof parsed!=='object'){ toast('顶层必须是对象'); return; }
    parsed.nodes=parsed.nodes||{};
    FEATURES=parsed;
    renderNodeList(); syncHidden();
    $('jsonMode').style.display='none';
    $('visualMode').style.display='';
    $('modeToggle').textContent='切换到 JSON 高级模式';
    jsonMode=false;
  }
}

$('addNodeBtn').addEventListener('click', openNodeAdd);
$('modeToggle').addEventListener('click', toggleMode);
$('featuresForm').addEventListener('submit', function(){
  if(jsonMode){ $('featuresJsonHidden').value=$('featuresJsonVisible').value; }
  else { syncHidden(); }
});

/* ---------- 侧边导航：高亮 + 自动展开折叠区 ---------- */
(function initNav(){
  var links = Array.prototype.slice.call(document.querySelectorAll('.nav-item'));
  links.forEach(function(a){
    a.addEventListener('click', function(){
      links.forEach(function(x){ x.classList.toggle('active', x === a); });
      var el = document.getElementById(a.getAttribute('href').slice(1));
      if (!el) return;
      var d = el.tagName === 'DETAILS' ? el : el.querySelector('details');
      if (d) d.open = true;
    });
  });
  var ids = ['sec-rules','sec-features','sec-test','sec-sessions','sec-settings','sec-password'];
  if ('IntersectionObserver' in window){
    var obs = new IntersectionObserver(function(entries){
      entries.forEach(function(en){
        if (!en.isIntersecting) return;
        links.forEach(function(a){
          a.classList.toggle('active', a.getAttribute('href') === '#' + en.target.id);
        });
      });
    }, {rootMargin:'-15% 0px -75% 0px'});
    ids.forEach(function(id){ var el=$(id); if (el) obs.observe(el); });
  }
})();

(function initEditor(){
  var dl=document.createElement('datalist');
  dl.id='nfNodeList';
  document.body.appendChild(dl);
  renderNodeList();
  syncHidden();
})();
</script>
"""
    values = {
        "__CSRF__": csrf,
        "__ROWS__": rows,
        "__PROBLEMS__": problems_html,
        "__FEATURES_JSON__": esc(features_json),
        "__FEATURES_JS__": json.dumps(features, ensure_ascii=False).replace("</", "<\\/"),
        "__NODE_OPTIONS__": node_options,
        "__SESSION_COUNT__": str(session.count()),
        "__SESSION_ROWS__": session_rows,
        "__TEST_IN__": esc(test_in),
        "__TEST_RESULT__": esc(test_result),
        "__HELP__": esc(s["help"]),
        "__WELCOME__": esc(s["welcome"]),
        "__UNKNOWN__": esc(s["unknown"]),
        "__STUCK__": esc(s.get("stuck", "")),
        "__NON_TEXT_OPTIONS__": non_text_opts,
        "__RULES_JSON__": rules_json,
        "__EXPORT_JSON__": export_json,
        "__TOTAL__": str(len(rules_store["rules"])),
        "__MSG_JSON__": json.dumps(msg, ensure_ascii=False),
        "__VERSION__": config.VERSION,
    }
    return admin_page(render_page(body, values))


def setup_app(app):
    """把后台蓝图挂上去，并配置 cookie 与 session 密钥。"""
    app.secret_key = hashlib.sha256(f"{config.TOKEN}:{config.AES_KEY}:admin".encode()).hexdigest()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=config.COOKIE_SECURE,
                      PERMANENT_SESSION_LIFETIME=timedelta(days=7))
    app.register_blueprint(bp)
    return app
