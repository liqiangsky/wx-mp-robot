"""微信公众号自动回复机器人（通用版 · 配置驱动）

- 关键词规则存 rules.json（全匹配 / 模糊 / 正则；可回复文本，也可跳转功能节点）
- 功能流程存 features.json：五种积木 menu / options / collect / query / text，
  多级下钻、分页、接口查询全部在后台配置，加业务不改代码
- 会话按 openid 记一条栈（只存内存），支持「返回」回上一层、「菜单」回主菜单
- 后台 /admin：规则、文案、功能节点 JSON、会话调试、测试对话
- 回调 /wx_mp_cb：明文 / 兼容 / 安全三种模式自动判别；按 MsgId 去重
- 探活 /health

环境变量（不写死密钥）：
  WX_MP_APPID     公众号 AppID（安全模式下也作为 ReceiveId 校验）
  WX_MP_TOKEN     服务器配置 Token（必填）
  WX_MP_AES_KEY   EncodingAESKey 43 位（不填＝只支持明文/兼容模式）
  SERVER_PORT / PORT   监听端口，默认 5001
  COOKIE_SECURE   设为 1 时后台 Cookie 只走 HTTPS；默认 0
  ALLOW_PRIVATE_URLS  设为 1 时允许节点请求内网地址（仅本地调试）
  WXROBOT_DATA_DIR    运行时数据目录（默认项目根目录）
"""
import os

from flask import Flask

from bot import admin, config, dispatch, fetch, store, wechat

VERSION = config.VERSION

# 兼容旧引用（smoke_test 与外部脚本可能按模块名取）
BASE_DIR = config.BASE_DIR
DATA_DIR = config.DATA_DIR
RULES_FILE = config.RULES_FILE
FEATURES_FILE = config.FEATURES_FILE
ADMIN_FILE = config.ADMIN_FILE
BACKUP_KEEP = config.BACKUP_KEEP
APPID, TOKEN, AES_KEY, COOKIE_SECURE = config.APPID, config.TOKEN, config.AES_KEY, config.COOKIE_SECURE

app = Flask(__name__)
admin.setup_app(app)
app.register_blueprint(wechat.bp)


# ---------------------------------------------------------------- 兼容包装

def load_store():
    return store.load_store()


def save_store(s):
    return store.save_store(s)


def backup_rules(tag="import"):
    return store.backup_rules(tag)


def load_features():
    return store.load_features()


def crypto():
    return wechat.crypto()


def handle_text(s, raw):
    """旧接口：走完整裁决（命令层+会话层+关键词层），返回文本或 {"news"}。"""
    return dispatch.handle_message(s, store.load_features(), "compat:test", raw)


def main():
    missing = [k for k, v in [("WX_MP_APPID", APPID), ("WX_MP_TOKEN", TOKEN)] if not v]
    if missing:
        raise SystemExit(f"缺少环境变量: {', '.join(missing)}")
    port = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or 5001)
    mode = "安全/兼容模式（含加密）" if AES_KEY else "仅明文模式（未配置 WX_MP_AES_KEY，加密消息将被忽略）"
    features = store.load_features()
    print(f"wx-mp-robot v{VERSION} listening on 0.0.0.0:{port} "
          f"path=/wx_mp_cb admin=/admin health=/health cookie_secure={COOKIE_SECURE}", flush=True)
    print(f"消息模式：{mode}", flush=True)
    print(f"数据目录：{config.DATA_DIR}｜功能节点 {len(features['nodes'])} 个", flush=True)
    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
