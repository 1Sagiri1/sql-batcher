import argparse
import json
import mimetypes
import os
import re
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

# 确保以 `python src/bridge_server.py` 启动时也能正确导入 `src.*`
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.db_exec import clear_engine_cache, test_connection
from src.executor import RunExecutor
from src.profiles import ProfileStore, resolve_profiles_path
from src.storage import DataStore, resolve_data_dir


HOST = "127.0.0.1"
PORT = int(os.environ.get("SQL_BATCHER_PORT") or os.environ.get("BQT_PORT") or "8765")

STATIC_FILES = {
    "/": "frontend/index.html",
    "/index.html": "frontend/index.html",
    "/app.js": "frontend/app.js",
    "/styles.css": "frontend/styles.css",
}


def safe_filename(name):
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "result")).strip()
    return (cleaned or "result")[:80]


def resolve_bom_needed(encoding_mode, user_agent):
    if encoding_mode == "utf8bom":
        return True
    if encoding_mode == "utf8":
        return False
    ua = str(user_agent or "").lower()
    is_mac = "macintosh" in ua or "mac os x" in ua or "iphone" in ua or "ipad" in ua
    return not is_mac


class AppContext:
    def __init__(self, base_dir=BASE_DIR, batch_runner=None):
        self.base_dir = Path(base_dir)
        self.profile_store = ProfileStore(resolve_profiles_path(self.base_dir))
        self.store = DataStore(resolve_data_dir(self.base_dir))
        if batch_runner is not None:
            self.executor = RunExecutor(self.store, self.profile_store, batch_runner=batch_runner)
        else:
            self.executor = RunExecutor(self.store, self.profile_store)
        self.executor.recover_on_startup()


def make_handler_class(ctx: AppContext):
    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code, payload):
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self):
            content_length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(content_length) if content_length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _serve_static(self, rel_path):
            target = (ctx.base_dir / rel_path).resolve()
            if not target.exists() or not target.is_file():
                self._send_json(404, {"ok": False, "message": "静态文件不存在"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            if rel_path.endswith(".js"):
                mime = "application/javascript; charset=utf-8"
            elif rel_path.endswith(".css"):
                mime = "text/css; charset=utf-8"
            elif rel_path.endswith(".html"):
                mime = "text/html; charset=utf-8"
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _stream_file_download(self, file_path, download_name, content_type, prepend_bytes=b""):
            file_size = file_path.stat().st_size + len(prepend_bytes)
            ascii_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", download_name) or "export"
            utf8_name = quote(download_name)
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(file_size))
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{utf8_name}",
            )
            self.end_headers()
            if prepend_bytes:
                self.wfile.write(prepend_bytes)
            with file_path.open("rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in STATIC_FILES:
                self._serve_static(STATIC_FILES[path])
                return

            try:
                if path == "/api/health":
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/profiles":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "profiles": ctx.profile_store.list_public(),
                            "load_error": ctx.profile_store.get_load_error(),
                        },
                    )
                    return

                if path == "/api/settings":
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "settings": ctx.store.get_settings(),
                            "disk_usage_bytes": ctx.store.get_disk_usage_bytes(),
                        },
                    )
                    return

                if path == "/api/tasks":
                    profile_ids = {p["id"] for p in ctx.profile_store.list_public()}
                    tasks = ctx.store.list_tasks()
                    enriched = []
                    for t in tasks:
                        runs = ctx.store.list_runs_for_task(t["id"])
                        enriched.append(
                            {
                                **t,
                                "profile_missing": bool(t["profile_id"]) and t["profile_id"] not in profile_ids,
                                "runs": runs,
                            }
                        )
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "tasks": enriched,
                            "disk_usage_bytes": ctx.store.get_disk_usage_bytes(),
                        },
                    )
                    return

                m_run = re.fullmatch(r"/api/tasks/([^/]+)/runs/([^/]+)", path)
                if m_run:
                    task_id, run_id = unquote(m_run.group(1)), unquote(m_run.group(2))
                    manifest = ctx.store.get_run_manifest(task_id, run_id)
                    if not manifest:
                        self._send_json(404, {"ok": False, "message": "运行记录不存在"})
                        return
                    self._send_json(200, {"ok": True, "run": manifest})
                    return

                m_export = re.fullmatch(r"/api/tasks/([^/]+)/runs/([^/]+)/export", path)
                if m_export:
                    task_id, run_id = unquote(m_export.group(1)), unquote(m_export.group(2))
                    manifest = ctx.store.get_run_manifest(task_id, run_id)
                    if not manifest:
                        self._send_json(404, {"ok": False, "message": "运行记录不存在"})
                        return
                    if manifest.get("status") != "completed":
                        self._send_json(409, {"ok": False, "message": "仅允许导出已完成的运行"})
                        return

                    fmt = (qs.get("format", ["csv"])[0] or "csv").lower()
                    encoding = (qs.get("encoding", ["auto"])[0] or "auto").lower()
                    task_name = safe_filename(manifest.get("snapshot", {}).get("name") or "task")
                    base_name = f"{task_name}_{run_id}"

                    if fmt == "xlsx":
                        tmp_xlsx = ctx.store.build_xlsx_temp_file(task_id, run_id)
                        try:
                            self._stream_file_download(
                                tmp_xlsx,
                                f"{base_name}.xlsx",
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            )
                        finally:
                            if tmp_xlsx.exists():
                                tmp_xlsx.unlink()
                        return

                    result_csv = ctx.store.merge_run_parts(task_id, run_id)
                    bom = b"\xef\xbb\xbf" if resolve_bom_needed(encoding, self.headers.get("User-Agent")) else b""
                    self._stream_file_download(
                        result_csv,
                        f"{base_name}.csv",
                        "text/csv; charset=utf-8",
                        prepend_bytes=bom,
                    )
                    return

                self._send_json(404, {"ok": False, "message": f"未找到接口: {path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "message": str(exc)})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                payload = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"ok": False, "message": f"JSON 解析失败: {exc}"})
                return

            try:
                if path == "/api/profiles/reload":
                    load_err = ""
                    try:
                        ctx.profile_store.reload()
                        clear_engine_cache()
                    except Exception as exc:
                        load_err = str(exc)

                    profiles = ctx.profile_store.list_public()
                    test_results = {}
                    for full_prof in ctx.profile_store.list_all():
                        pid = full_prof["id"]
                        try:
                            ok = test_connection(full_prof)
                            test_results[pid] = {"ok": bool(ok), "message": "连接成功" if ok else "连接失败"}
                        except Exception as exc:
                            test_results[pid] = {"ok": False, "message": str(exc)}
                    self._send_json(
                        200,
                        {
                            "ok": not bool(load_err),
                            "profiles": profiles,
                            "test_results": test_results,
                            "load_error": load_err or ctx.profile_store.get_load_error(),
                        },
                    )
                    return

                m_test = re.fullmatch(r"/api/profiles/([^/]+)/test", path)
                if m_test:
                    pid = unquote(m_test.group(1))
                    profile = ctx.profile_store.get(pid)
                    if not profile:
                        self._send_json(404, {"ok": False, "message": f"未找到配置: {pid}"})
                        return
                    ok = test_connection(profile)
                    self._send_json(200, {"ok": bool(ok), "message": "连接成功" if ok else "连接失败"})
                    return

                if path == "/api/settings":
                    settings = ctx.store.update_settings(payload)
                    ctx.executor.set_global_max_workers(settings["global_max_workers"])
                    self._send_json(200, {"ok": True, "settings": settings})
                    return

                if path == "/api/tasks":
                    task = ctx.store.create_task(payload)
                    self._send_json(201, {"ok": True, "task": {**task, "runs": [], "profile_missing": False}})
                    return

                m_start_run = re.fullmatch(r"/api/tasks/([^/]+)/runs", path)
                if m_start_run:
                    task_id = unquote(m_start_run.group(1))
                    keys = payload.get("keys") or []
                    if not isinstance(keys, list):
                        self._send_json(400, {"ok": False, "message": "keys 必须是数组"})
                        return
                    run = ctx.executor.start_run(task_id, keys)
                    self._send_json(201, {"ok": True, "run": run})
                    return

                m_pause = re.fullmatch(r"/api/tasks/([^/]+)/runs/([^/]+)/pause", path)
                if m_pause:
                    task_id, run_id = unquote(m_pause.group(1)), unquote(m_pause.group(2))
                    run = ctx.executor.pause_run(task_id, run_id)
                    self._send_json(200, {"ok": True, "run": run})
                    return

                m_resume = re.fullmatch(r"/api/tasks/([^/]+)/runs/([^/]+)/resume", path)
                if m_resume:
                    task_id, run_id = unquote(m_resume.group(1)), unquote(m_resume.group(2))
                    run = ctx.executor.resume_run(task_id, run_id)
                    self._send_json(200, {"ok": True, "run": run})
                    return

                self._send_json(404, {"ok": False, "message": f"未找到接口: {path}"})
            except ValueError as exc:
                self._send_json(400, {"ok": False, "message": str(exc)})
            except Exception as exc:
                self._send_json(500, {"ok": False, "message": str(exc)})

        def do_PUT(self):
            path = urlparse(self.path).path
            try:
                payload = self._read_json_body()
            except Exception as exc:
                self._send_json(400, {"ok": False, "message": f"JSON 解析失败: {exc}"})
                return

            try:
                if path == "/api/settings":
                    settings = ctx.store.update_settings(payload)
                    ctx.executor.set_global_max_workers(settings["global_max_workers"])
                    self._send_json(200, {"ok": True, "settings": settings})
                    return

                m_task = re.fullmatch(r"/api/tasks/([^/]+)", path)
                if m_task:
                    task_id = unquote(m_task.group(1))
                    updated = ctx.store.update_task(task_id, payload)
                    if not updated:
                        self._send_json(404, {"ok": False, "message": "任务不存在"})
                        return
                    self._send_json(200, {"ok": True, "task": updated})
                    return

                self._send_json(404, {"ok": False, "message": f"未找到接口: {path}"})
            except Exception as exc:
                self._send_json(500, {"ok": False, "message": str(exc)})

        def do_DELETE(self):
            path = urlparse(self.path).path
            m_task = re.fullmatch(r"/api/tasks/([^/]+)", path)
            if not m_task:
                self._send_json(404, {"ok": False, "message": f"未找到接口: {path}"})
                return
            task_id = unquote(m_task.group(1))
            for run in ctx.store.list_runs_for_task(task_id):
                if run.get("status") == "running":
                    ctx.executor.pause_run(task_id, run["run_id"])
            deleted = ctx.store.delete_task(task_id)
            if not deleted:
                self._send_json(404, {"ok": False, "message": "任务不存在"})
                return
            self._send_json(200, {"ok": True})

        def log_message(self, format, *args):
            return

    return Handler


def create_server(host=HOST, port=PORT, base_dir=BASE_DIR, batch_runner=None):
    ctx = AppContext(base_dir=base_dir, batch_runner=batch_runner)
    return ThreadingHTTPServer((host, port), make_handler_class(ctx)), ctx


def main():
    parser = argparse.ArgumentParser(description="sql-batcher 本地服务")
    parser.add_argument("--host", default=HOST, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=PORT, help="监听端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="启动时不自动打开浏览器")
    args = parser.parse_args()

    server, _ = create_server(host=args.host, port=args.port)
    url = f"http://{args.host}:{args.port}/"
    print(f"sql-batcher running: {url}")
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        threading.Timer(0.3, webbrowser.open, args=[url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
