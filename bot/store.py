"""rules.json 与 features.json 的读写、备份、格式化。"""
import json
import shutil
import threading
import time
from datetime import datetime

from . import config

_lock = threading.RLock()
_last_good_rules = None
_last_good_features = None


# ---------------------------------------------------------------- 规则

def _normalize_settings(raw):
    settings = dict(config.DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for key in ("help", "welcome", "unknown", "non_text", "stuck"):
            if key in raw:
                settings[key] = raw[key]
    if settings.get("non_text") not in ("silent", "help"):
        settings["non_text"] = "silent"
    return settings


def load_store():
    """读 rules.json。损坏时备份原文件并回退到上一份可用数据。"""
    global _last_good_rules
    try:
        data = json.loads(config.RULES_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
            raise ValueError("rules 字段缺失或不是列表")
        store = {"rules": data["rules"], "settings": _normalize_settings(data.get("settings"))}
        _last_good_rules = store
        return store
    except FileNotFoundError:
        return {"rules": [], "settings": dict(config.DEFAULT_SETTINGS)}
    except Exception as e:
        print(f"rules.json 读取失败：{e}", flush=True)
        _backup_corrupt(config.RULES_FILE, "rules")
        if _last_good_rules is not None:
            return _last_good_rules
        return {"rules": [], "settings": dict(config.DEFAULT_SETTINGS)}


def save_store(store):
    with _lock:
        _write_json(config.RULES_FILE, store)


def _write_json(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _backup_corrupt(path, tag):
    try:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copyfile(path, config.DATA_DIR / f"{tag}.corrupt.{ts}.json")
        print(f"已备份损坏文件为 {tag}.corrupt.*.json", flush=True)
    except Exception:
        pass


def backup_rules(tag="import"):
    """复制一份 rules.json，只保留最近 BACKUP_KEEP 份。"""
    if not config.RULES_FILE.exists():
        return None
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = config.DATA_DIR / f"rules.backup.{tag}.{ts}.json"
    try:
        shutil.copyfile(config.RULES_FILE, dest)
    except Exception as e:
        print(f"备份 rules.json 失败：{e}", flush=True)
        return None
    backups = sorted(config.DATA_DIR.glob("rules.backup.*.json"),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[config.BACKUP_KEEP:]:
        try:
            old.unlink()
        except Exception:
            pass
    return dest.name


# ---------------------------------------------------------------- 功能（节点）

def load_features():
    """读 features.json：{"root": 节点, "nodes": {id: 节点}}。"""
    global _last_good_features
    try:
        data = json.loads(config.FEATURES_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("顶层必须是对象")
        nodes = data.get("nodes") if isinstance(data.get("nodes"), dict) else {}
        root = data.get("root") if isinstance(data.get("root"), dict) else None
        result = {"root": root, "nodes": {str(k): v for k, v in nodes.items() if isinstance(v, dict)}}
        _last_good_features = result
        return result
    except FileNotFoundError:
        return {"root": None, "nodes": {}}
    except Exception as e:
        print(f"features.json 读取失败：{e}", flush=True)
        _backup_corrupt(config.FEATURES_FILE, "features")
        if _last_good_features is not None:
            return _last_good_features
        return {"root": None, "nodes": {}}


def save_features(features):
    with _lock:
        _write_json(config.FEATURES_FILE, features)


def all_nodes(features):
    """把 root 一起并进节点表，方便按 id 查。"""
    nodes = dict(features.get("nodes") or {})
    if isinstance(features.get("root"), dict):
        nodes.setdefault("root", features["root"])
    return nodes


def node_of(features, node_id):
    return all_nodes(features).get(node_id)


# ---------------------------------------------------------------- 导出

def export_payload():
    return {"rules": load_store(), "features": load_features(), "saved_at": int(time.time())}
