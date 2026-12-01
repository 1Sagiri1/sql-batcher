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
# TODO: [FastAPI 迁移思路 - 替换标准库 HTTP 模块]
# 1. 后续可移除 BaseHTTPRequestHandler / ThreadingHTTPServer 与手动 URL 解析（parse_qs / unquote / re）。
# 2. 改为引入 FastAPI、Depends、Header、HTTPException、Query、StaticFiles、FileResponse、StreamingResponse、Pydantic BaseModel 等。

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
    # TODO: [FastAPI 迁移思路 - 生命周期 lifespan 与依赖注入]
    # 1. 使用 @asynccontextmanager 定义 async def lifespan(app: FastAPI):
    #    - 在 yield 之前初始化 AppContext（挂到 app.state.ctx）并调用 recover_on_startup()。
    #    - 在 yield 之后执行资源清理（例如关闭 executor 线程池、调用 clear_engine_cache() 释放数据库连接池）。
    # 2. 定义依赖函数 def get_ctx(request: Request) -> AppContext: return request.app.state.ctx，供各个路由通过 Depends(get_ctx) 获取上下文。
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
    # TODO: [FastAPI 迁移思路 - Pydantic 模型校验与统一异常处理]
    # 1. 在模块顶层用 Pydantic BaseModel 定义请求体模型，替代手动 _read_json_body() 和手写字段校验：
    #    - SettingsUpdatePayload（global_max_workers 等）
    #    - TaskCreatePayload / TaskUpdatePayload（name、profile_id、sql、batch_size、concurrency、max_retries 等）
    #    - StartRunPayload（keys: list[str]）
    # 2. 路由函数直接 return dict 或返回 JSONResponse（需要自定义状态码如 201 时），替代手动 _send_json()。
    # 3. 用 HTTPException + 自定义 @app.exception_handler 统一把校验/业务异常转为 {"ok": False, "message": ...} 格式，保持与前端协议一致。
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
            # TODO: [FastAPI 迁移思路 - 静态文件托管]
            # 1. 将 "/" 路由用 FileResponse("frontend/index.html") 返回，或用 app.mount("/", StaticFiles(directory=..., html=True)) 托管前端目录。
            # 2. 注意保持同源访问且不额外加 CORS 头；同时确保前端引用的 "./styles.css" 和 "./app.js" 路径可直接命中。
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
            # TODO: [FastAPI 迁移思路 - 流式文件下载]
            # 1. 用生成器函数按块（如 256KB）yield prepend_bytes 和文件内容，交给 StreamingResponse 返回，替代手写 self.wfile.write 循环。
            # 2. 保留 Content-Disposition（含 filename* UTF-8 编码）响应头；若导出的是临时 xlsx 文件，可结合 BackgroundTask 在流发送完成后再 unlink 删除临时文件。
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
            # TODO: [FastAPI 迁移思路 - GET 路由与路径/查询参数]
            # 把下面的 path 分发与正则匹配拆成独立的 @app.get(...) 路由函数：
            # - @app.get("/api/health") / @app.get("/api/profiles") / @app.get("/api/settings") / @app.get("/api/tasks")
            # - @app.get("/api/tasks/{task_id}/runs/{run_id}")：直接声明路径参数 task_id: str, run_id: str（替代 re.fullmatch + unquote）
            # - @app.get("/api/tasks/{task_id}/runs/{run_id}/export")：用查询参数 format: str = "csv", encoding: str = "auto" 和 Header user_agent 替代 parse_qs
            # 注意：与静态托管挂载顺序上，API 路由必须注册在 app.mount("/", StaticFiles(...)) 之前，避免被静态托管拦截。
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
            # TODO: [FastAPI 迁移思路 - POST 路由与请求体校验]
            # 拆分为独立的 @app.post(...) 路由（建议用 APIRouter(prefix="/api") 统一管理前缀）：
            # - /api/profiles/reload、/api/profiles/{pid}/test
            # - /api/settings、/api/tasks（status_code=201）
            # - /api/tasks/{task_id}/runs（接收 StartRunPayload，status_code=201，自动校验 keys 为 list）
            # - /api/tasks/{task_id}/runs/{run_id}/pause 与 /resume
            # 参数校验交由 Pydantic，缺失资源或状态冲突抛出 HTTPException(404/409/400)。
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
            # TODO: [FastAPI 迁移思路 - PUT / PATCH 路由]
            # 拆分为 @app.put("/api/settings") 与 @app.put("/api/tasks/{task_id}")，入参用 Pydantic 模型接收；
            # 也可顺便对比学习局部更新用 @app.patch("/api/tasks/{task_id}") 与全量更新 @app.put 的差异（需同步调整前端请求方法或保留双路由兼容）。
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
            # TODO: [FastAPI 迁移思路 - DELETE 路由]
            # 改写为 @app.delete("/api/tasks/{task_id}")：先暂停该任务下 running 状态的运行，再删除任务；不存在时抛出 HTTPException(status_code=404, detail="任务不存在")。
            # TODO: [#待做task] 补充运行记录删除与结果目录清理接口：
            # 1. 新增 DELETE /api/tasks/{task_id}/runs/{run_id}：若该 run 正在运行先返回 409 或先暂停，再调用 store.delete_run() 删除磁盘目录并返回最新 disk_usage_bytes。
            # 2. 新增 POST /api/results/cleanup：一键清理已删任务遗留的孤儿目录或过期运行缓存，避免 data/results/ 无限堆积。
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
    # TODO: [FastAPI 迁移思路 - 应用工厂与 uvicorn 启动 + /docs 调试]
    # 1. 新增 create_app(base_dir=BASE_DIR, batch_runner=None) -> FastAPI，在内部创建 FastAPI(title="sql-batcher", lifespan=...) 并挂载所有路由和静态文件。
    # 2. main() 中保留 argparse（--host、--port、--no-browser）和自动打开浏览器逻辑，改用 uvicorn.run(app, host=args.host, port=args.port) 启动服务。
    # 3. 启动后访问 http://127.0.0.1:8765/docs 即可打开自动生成的 Swagger UI 接口文档，逐一调试各接口。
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
