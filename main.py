"""薄入口：装配 Flask、挂回调与后台、起服务。

环境变量：
  WX_MP_APPID / WX_MP_TOKEN / WX_MP_AES_KEY   公众号三项（Token 必填）
  SERVER_PORT / PORT                          监听端口，默认 5001
  WXROBOT_DATA_DIR                            数据目录（默认项目根）
  WXROBOT_DB                                  SQLite 文件路径（默认 数据目录/bot.sqlite3）
  ALLOW_PRIVATE_URLS=1                        本地调试放开内网地址（线上别开）
  COOKIE_SECURE=1                             后台 Cookie 只走 HTTPS
"""
import os
import secrets

from flask import Flask

from bot_module import config
from bot_module.adapters import wechat
from bot_module.api import admin
from bot_module.db import models as db
from bot_module.engine import core


def create_app(data_dir=None, db_path=None):
    if data_dir or db_path:
        if data_dir:
            config.DATA_DIR = __import__("pathlib").Path(data_dir)
        db.set_db_path(db_path or (config.DATA_DIR / "bot.sqlite3"))
    app = Flask(__name__, static_folder=None)
    app.secret_key = os.environ.get("WXROBOT_SECRET") or secrets.token_hex(16)
    app.config["JSON_AS_ASCII"] = False
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = config.COOKIE_SECURE
    db.init_db()
    app.register_blueprint(admin.bp)
    app.register_blueprint(wechat.bp)
    app.jinja_env.auto_reload = True
    return app


app = create_app()


def main():
    missing = [k for k, v in [("WX_MP_APPID", config.APPID), ("WX_MP_TOKEN", config.TOKEN)] if not v]
    if missing:
        raise SystemExit(f"缺少环境变量: {', '.join(missing)}")
    port = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or 5001)
    mode = "安全/兼容模式（含加密）" if config.AES_KEY else "仅明文模式"
    print(f"wx-mp-robot v{config.VERSION} on 0.0.0.0:{port} "
          f"admin=/admin wechat=/wechat health=/health db={config.DB_FILE}", flush=True)
    print(f"消息模式：{mode}", flush=True)
    app.run(host="0.0.0.0", port=port, threaded=True)


if __name__ == "__main__":
    main()
