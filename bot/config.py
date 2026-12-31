"""全局配置与常量。所有路径、上限、环境变量集中在这里。"""
import os
from pathlib import Path

VERSION = "0.3.0"

BASE_DIR = Path(__file__).resolve().parent.parent
# 数据目录：测试或容器部署时可用 WXROBOT_DATA_DIR 指到别处，隔离运行时数据
DATA_DIR = Path(os.environ.get("WXROBOT_DATA_DIR") or BASE_DIR)

RULES_FILE = DATA_DIR / "rules.json"
FEATURES_FILE = DATA_DIR / "features.json"
ADMIN_FILE = DATA_DIR / "admin.json"
BACKUP_KEEP = 10

APPID = os.environ.get("WX_MP_APPID", "")
TOKEN = os.environ.get("WX_MP_TOKEN", "")
AES_KEY = os.environ.get("WX_MP_AES_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")
# 本地调试专用：允许请求内网地址（默认关闭）
ALLOW_PRIVATE_URLS = os.environ.get("ALLOW_PRIVATE_URLS", "").strip().lower() in ("1", "true", "yes", "on")

DEFAULT_HELP = "发送关键词获取对应回复，发送「菜单」查看功能，发送「帮助」查看说明。"
DEFAULT_SETTINGS = {
    "help": DEFAULT_HELP,
    "welcome": "欢迎关注！\n" + DEFAULT_HELP,
    "unknown": "暂时不能理解你说的这个内容。回复「菜单」查看可用功能。",
    "non_text": "silent",
    "stuck": "没听懂。回复「返回」上一层，回复「菜单」回主菜单。",
}

HELP_TRIGGERS = ("帮助", "help", "?", "？")

# 微信被动回复单条文本上限 2048 字节，留余量
MAX_TEXT_BYTES = 1900
MAX_FETCH_BYTES = 256 * 1024
MAX_TIMEOUT = 4.0
DEFAULT_TIMEOUT = 3.0

SESSION_TTL = 600      # 会话 10 分钟不动自动清空
MAX_STACK = 5          # 栈深上限
SEEN_TTL = 300         # MsgId 去重窗口
SEEN_MAX = 3000

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50

# 节点类型的 sticky 默认值：true=正在等输入，不让关键词抢
STICKY_DEFAULT = {"menu": True, "options": True, "collect": True, "query": False, "text": False}

PAGE_NEXT = ("下一页", "下页", "下", "next")
PAGE_PREV = ("上一页", "上页", "上", "prev")


def clamp_timeout(value):
    try:
        t = float(value)
    except (TypeError, ValueError):
        t = DEFAULT_TIMEOUT
    return max(0.5, min(t, MAX_TIMEOUT))


def clamp_size(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = DEFAULT_PAGE_SIZE
    return max(1, min(n, MAX_PAGE_SIZE))
