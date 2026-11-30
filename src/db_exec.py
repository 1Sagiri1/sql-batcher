import hashlib
import json
import threading
from urllib.parse import quote_plus

from sqlalchemy import create_engine, text

try:
    import clickhouse_connect
except Exception:  # pragma: no cover - optional dependency at runtime
    clickhouse_connect = None

from src.profiles import normalize_db_type


DEFAULT_DIALECT = "mysql"
DEFAULT_DRIVER = "pymysql"

_POOL_LOCK = threading.Lock()
_ENGINE_CACHE = {}


def _profile_fingerprint(profile):
    relevant = {
        "dbType": normalize_db_type(profile.get("dbType")),
        "host": profile.get("host", ""),
        "port": str(profile.get("port", "")),
        "username": profile.get("username", ""),
        "password": profile.get("password", ""),
        "database": profile.get("database", ""),
        "secure": bool(profile.get("secure", False)),
    }
    raw = json.dumps(relevant, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_conn_url(profile):
    username = quote_plus(str(profile.get("username") or ""))
    password = quote_plus(str(profile.get("password") or ""))
    host = profile.get("host") or "127.0.0.1"
    port = profile.get("port") or ""
    database = profile.get("database") or ""
    if port:
        return f"{DEFAULT_DIALECT}+{DEFAULT_DRIVER}://{username}:{password}@{host}:{port}/{database}"
    return f"{DEFAULT_DIALECT}+{DEFAULT_DRIVER}://{username}:{password}@{host}/{database}"


def _get_mysql_engine(profile):
    fp = _profile_fingerprint(profile)
    with _POOL_LOCK:
        engine = _ENGINE_CACHE.get(fp)
        if engine is None:
            engine = create_engine(
                build_conn_url(profile),
                pool_pre_ping=True,
                pool_size=16,
                max_overflow=16,
                pool_recycle=1800,
            )
            _ENGINE_CACHE[fp] = engine
        return engine


def create_clickhouse_client(profile):
    if clickhouse_connect is None:
        raise RuntimeError("未安装 clickhouse-connect，请先执行 pip install clickhouse-connect")

    host = str(profile.get("host") or "127.0.0.1")
    port_raw = profile.get("port") or "8123"
    username = str(profile.get("username") or "default")
    password = str(profile.get("password") or "")
    database = str(profile.get("database") or "default")
    secure = bool(profile.get("secure", False))

    try:
        port = int(str(port_raw).strip()) if str(port_raw).strip() else 8123
    except ValueError as exc:
        raise ValueError(f"ClickHouse 端口非法: {port_raw}") from exc

    return clickhouse_connect.get_client(
        host=host,
        port=port,
        username=username,
        password=password,
        database=database,
        secure=secure,
    )


def clear_engine_cache():
    with _POOL_LOCK:
        for engine in _ENGINE_CACHE.values():
            try:
                engine.dispose()
            except Exception:
                pass
        _ENGINE_CACHE.clear()


def escape_sql_literal(value):
    """转义单引号与反斜杠（适用于 ClickHouse/MySQL 字面量），防止反斜杠破坏引号边界。"""
    text_val = str(value)
    return (
        text_val.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\0", "\\0")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def build_parameterized_mysql_query(sql_template, values):
    """将 {} / {{values}} 替换为命名绑定参数 :bqt_v0, :bqt_v1, ...，由驱动安全绑定。"""
    params = {}
    placeholders = []
    for idx, val in enumerate(values):
        key = f"bqt_v{idx}"
        params[key] = str(val)
        placeholders.append(f":{key}")
    in_clause = ", ".join(placeholders)

    query = str(sql_template or "")
    if "{}" in query:
        query = query.replace("{}", in_clause)
    elif "{{values}}" in query:
        query = query.replace("{{values}}", in_clause)
    return query, params


def format_sql_literal(sql_template, values):
    """将 {} / {{values}} 替换为转义后的单引号字面量列表。"""
    in_values = ", ".join(f"'{escape_sql_literal(v)}'" for v in values)
    query = str(sql_template or "")
    if "{}" in query:
        return query.replace("{}", in_values)
    if "{{values}}" in query:
        return query.replace("{{values}}", in_values)
    return query


def test_connection(profile):
    db_type = normalize_db_type(profile.get("dbType"))
    if db_type == "clickhouse":
        client = create_clickhouse_client(profile)
        try:
            result = client.query("SELECT 1 AS ok")
            rows = result.result_rows or []
            return bool(rows and int(rows[0][0]) == 1)
        finally:
            client.close()

    engine = create_engine(build_conn_url(profile), pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            result = conn.execute(text("SELECT 1 AS ok"))
            row = result.fetchone()
            return bool(row and int(row[0]) == 1)
    finally:
        engine.dispose()


def execute_batch(profile, sql_template, values):
    db_type = normalize_db_type(profile.get("dbType"))

    if db_type == "clickhouse":
        query = format_sql_literal(sql_template, values)
        client = create_clickhouse_client(profile)
        try:
            result = client.query(query)
            keys = list(result.column_names or [])
            rows = result.result_rows or []
            return [dict(zip(keys, row)) for row in rows], keys
        finally:
            client.close()

    query, params = build_parameterized_mysql_query(sql_template, values)
    engine = _get_mysql_engine(profile)
    with engine.connect() as conn:
        result = conn.execute(text(query), params)
        rows = result.fetchall()
        keys = list(result.keys())
        return [dict(zip(keys, row)) for row in rows], keys
