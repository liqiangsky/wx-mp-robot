"""全局配置：路径、口令、上限、默认设置。

所有可变项都能用环境变量覆盖，代码里不写死任何业务与密钥。
"""
import os
from pathlib import Path

VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("WXROBOT_DATA_DIR") or BASE_DIR)
DB_FILE = Path(os.environ.get("WXROBOT_DB") or (DATA_DIR / "bot.sqlite3"))

# 微信
APPID = os.environ.get("WX_MP_APPID", "")
TOKEN = os.environ.get("WX_MP_TOKEN", "")
AES_KEY = os.environ.get("WX_MP_AES_KEY", "")
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")

# 本地调试专用：允许节点请求内网/回环地址（默认关闭，线上别开）
ALLOW_PRIVATE_URLS = os.environ.get("ALLOW_PRIVATE_URLS", "").strip().lower() in ("1", "true", "yes", "on")

# 引擎护栏
MAX_STEPS = 20              # 单条消息最多连续执行多少个自动节点
MAX_TEXT_BYTES = 1900       # 微信被动回复单条文本上限（2048 字节留余量）
MAX_FETCH_BYTES = 256 * 1024
MAX_TIMEOUT = 4.0           # 后台可填的最大超时（微信 5 秒红线）
DEFAULT_TIMEOUT = 3.0
SESSION_TTL = 600           # 会话多久不动自动失效
SEEN_TTL = 300              # MsgId 去重窗口
SEEN_MAX = 3000
DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
MAX_TRACE_SNAPSHOT = 2000   # 变量快照落库前的截断长度
LOG_KEEP_DAYS = 30

# 调试窗固定用户，和真实用户完全隔离
DEBUG_USER_ID = "debug:local"

# 全局设置默认值，后台「全局设置」页可改
DEFAULT_SETTINGS = {
    "exit_words": "退出|结束|取消|exit",
    "back_words": "返回|上一级|back|0",
    "menu_words": "菜单|主菜单|menu|首页",
    "help_words": "帮助|help|?|？",
    "ttl": "600",
    "http_timeout": "3",
    "menu_flow": "",          # 发「菜单」时启动的流程 id，留空则找 match_type=menu 的触发器
    "welcome": "欢迎关注！发送「菜单」看看能做什么。",
    "help": "发「菜单」看功能，发「返回」上一页，发「退出」结束当前流程。",
    "unknown": "暂时没理解这句话。发「菜单」看看能做什么。",
    "non_text": "help",       # 收到图片/语音等非文本：help=回帮助，silent=不回
    "http_user_agent": "Mozilla/5.0 (compatible; wx-mp-robot/1.0)",
}

# 节点类型 → 是否「暂停等用户输入」
WAIT_TYPES = ("ask", "menu", "list")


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


def words(key, settings=None):
    """把设置里的 `退出|结束` 拆成列表。"""
    raw = (settings or DEFAULT_SETTINGS).get(key, DEFAULT_SETTINGS.get(key, ""))
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [x.strip() for x in str(raw).replace(",", "|").replace("，", "|").split("|") if x.strip()]
