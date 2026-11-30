import os
import re
import threading
from pathlib import Path

import yaml


def normalize_db_type(value):
    text_value = str(value or "").strip().lower()
    if text_value in {"clickhouse", "ch"} or "clickhouse" in text_value:
        return "clickhouse"
    return "mysql"


def default_port(db_type):
    return "8123" if normalize_db_type(db_type) == "clickhouse" else "3306"


def _slugify_id(name, fallback_index):
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(name or "").strip()).strip("_").lower()
    return slug or f"profile_{fallback_index}"


def normalize_profile(raw, index=1):
    if not isinstance(raw, dict):
        raise ValueError("配置项必须是字典对象")
    db_type = normalize_db_type(
        raw.get("dbType")
        or raw.get("db_type")
        or raw.get("type")
        or raw.get("dialect")
        or raw.get("DIALECT")
        or "mysql"
    )
    name = str(raw.get("name") or raw.get("database") or f"配置{index}").strip()
    profile_id = str(raw.get("id") or "").strip() or _slugify_id(name, index)
    host = str(raw.get("host") or raw.get("HOST") or "127.0.0.1").strip()
    port_raw = raw.get("port") if raw.get("port") is not None else raw.get("PORT")
    port = str(port_raw).strip() if port_raw not in (None, "") else default_port(db_type)
    username = str(raw.get("username") or raw.get("USERNAME") or "").strip()
    password = "" if raw.get("password") is None and raw.get("PASSWORD") is None else str(
        raw.get("password") if raw.get("password") is not None else raw.get("PASSWORD")
    )
    database = str(raw.get("database") or raw.get("DATABASE") or "").strip()
    secure_raw = str(raw.get("secure") if raw.get("secure") is not None else raw.get("SECURE") or "").strip().lower()
    secure = secure_raw in {"1", "true", "yes", "on"}

    item = {
        "id": profile_id,
        "name": name,
        "dbType": db_type,
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "database": database,
    }
    if db_type == "clickhouse":
        item["secure"] = secure
    return item


def to_public_profile(profile):
    """返回不含密码的连接概况，供前端只读展示。"""
    pub = {
        "id": profile["id"],
        "name": profile["name"],
        "dbType": profile["dbType"],
        "host": profile["host"],
        "port": profile["port"],
        "username": profile["username"],
        "database": profile["database"],
    }
    if profile["dbType"] == "clickhouse":
        pub["secure"] = bool(profile.get("secure", False))
    return pub


def parse_yaml_profiles(yaml_text):
    data = yaml.safe_load(yaml_text) if yaml_text else None
    if data is None:
        return []
    if isinstance(data, dict):
        items = data.get("profiles") or []
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("profiles.yaml 根节点必须是列表或包含 profiles 列表的对象")

    if not isinstance(items, list):
        raise ValueError("profiles 字段必须是数组")

    seen_ids = set()
    result = []
    for idx, raw in enumerate(items, start=1):
        norm = normalize_profile(raw, idx)
        if norm["id"] in seen_ids:
            norm["id"] = f"{norm['id']}_{idx}"
        seen_ids.add(norm["id"])
        result.append(norm)
    return result


def dump_profiles_yaml(profiles):
    normalized = [normalize_profile(p, i) for i, p in enumerate(profiles, start=1)]
    return yaml.safe_dump(
        {"profiles": normalized},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )


class ProfileStore:
    """线程安全的 YAML 连接配置管理器。"""

    def __init__(self, yaml_path):
        self.yaml_path = Path(yaml_path)
        self._lock = threading.RLock()
        self._profiles = []
        self._load_error = ""
        self.reload()

    def reload(self):
        with self._lock:
            if not self.yaml_path.exists():
                self._profiles = []
                self._load_error = f"未找到配置文件 {self.yaml_path.name}，请参考 profiles.example.yaml 创建"
                return []
            try:
                text = self.yaml_path.read_text(encoding="utf-8")
                self._profiles = parse_yaml_profiles(text)
                self._load_error = ""
            except Exception as exc:
                self._load_error = f"读取 {self.yaml_path.name} 失败: {exc}"
                raise
            return list(self._profiles)

    def get_load_error(self):
        with self._lock:
            return self._load_error

    def list_public(self):
        with self._lock:
            return [to_public_profile(p) for p in self._profiles]

    def list_all(self):
        with self._lock:
            return [dict(p) for p in self._profiles]

    def get(self, profile_id):
        with self._lock:
            for p in self._profiles:
                if p["id"] == profile_id:
                    return dict(p)
            return None


def resolve_profiles_path(base_dir):
    env_path = (os.environ.get("SQL_BATCHER_PROFILES_PATH") or os.environ.get("BQT_PROFILES_PATH") or "").strip()
    if env_path:
        return Path(env_path)
    return Path(base_dir) / "profiles.yaml"
