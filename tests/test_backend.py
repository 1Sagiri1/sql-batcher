import csv
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import openpyxl

from src.bridge_server import create_server
from src.db_exec import build_parameterized_mysql_query, escape_sql_literal, format_sql_literal
from src.executor import RunExecutor
from src.profiles import ProfileStore
from src.storage import DataStore
from tools.profiles_convert import export_yaml_to_json, import_json_to_yaml


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.profiles_yaml = self.base / "profiles.yaml"
        self.profiles_yaml.write_text(
            """profiles:
  - id: db1
    name: 测试库
    dbType: mysql
    host: 127.0.0.1
    port: 3306
    username: tester
    password: secret_password
    database: demo
""",
            encoding="utf-8",
        )
        self.data_dir = self.base / "data"
        self.profile_store = ProfileStore(self.profiles_yaml)
        self.store = DataStore(self.data_dir)

    def tearDown(self):
        self.tmp.cleanup()

    def test_profiles_public_strips_password_and_convert_roundtrip(self):
        pub = self.profile_store.list_public()
        self.assertEqual(len(pub), 1)
        self.assertEqual(pub[0]["id"], "db1")
        self.assertEqual(pub[0]["username"], "tester")
        self.assertNotIn("password", pub[0])

        json_out = self.base / "exported.json"
        yaml_out = self.base / "reimported.yaml"
        self.assertEqual(export_yaml_to_json(self.profiles_yaml, json_out), 1)
        self.assertEqual(import_json_to_yaml(json_out, yaml_out), 1)

        reloaded = ProfileStore(yaml_out).list_all()
        self.assertEqual(reloaded[0]["password"], "secret_password")
        self.assertEqual(reloaded[0]["id"], "db1")

    def test_sql_parameterization_and_escaping(self):
        q1, p1 = build_parameterized_mysql_query("SELECT * FROM t WHERE id IN ({})", ["a'b", "c\\d"])
        self.assertEqual(q1, "SELECT * FROM t WHERE id IN (:bqt_v0, :bqt_v1)")
        self.assertEqual(p1, {"bqt_v0": "a'b", "bqt_v1": "c\\d"})

        q2, p2 = build_parameterized_mysql_query("SELECT * FROM t WHERE id IN ({{values}})", ["1"])
        self.assertEqual(q2, "SELECT * FROM t WHERE id IN (:bqt_v0)")
        self.assertEqual(p2, {"bqt_v0": "1"})

        self.assertEqual(escape_sql_literal("a'b\\c\n"), "a\\'b\\\\c\\n")
        lit = format_sql_literal("SELECT * FROM t WHERE id IN ({})", ["a'b\\"])
        self.assertEqual(lit, "SELECT * FROM t WHERE id IN ('a\\'b\\\\')")

    def test_merge_and_xlsx_multisheet_split(self):
        task = self.store.create_task(
            {
                "name": "导出测试",
                "profile_id": "db1",
                "batch_size": 2,
                "xlsx_sheet_rows": 2,
            }
        )
        manifest = self.store.create_run(task, ["k1", "k2", "k3", "k4", "k5"])
        run_id = manifest["run_id"]
        cols = ["id", "val"]
        self.store.write_part(task["id"], run_id, 0, cols, [{"id": "k1", "val": 10}, {"id": "k2", "val": 20}])
        self.store.write_part(task["id"], run_id, 1, cols, [{"id": "k3", "val": 30}, {"id": "k4", "val": 40}])
        self.store.write_part(task["id"], run_id, 2, cols, [{"id": "k5", "val": 50}])

        self.store.update_run_manifest(
            task["id"],
            run_id,
            lambda m: m.update(
                {
                    "status": "completed",
                    "columns": cols,
                    "done_batches": 3,
                    "done_keys": 5,
                    "result_rows_count": 5,
                }
            ),
        )

        result_csv = self.store.merge_run_parts(task["id"], run_id)
        self.assertTrue(result_csv.exists())
        self.assertFalse(self.store.parts_dir(task["id"], run_id).exists())

        with result_csv.open("r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 6)  # 1 header + 5 rows

        tmp_xlsx = self.store.build_xlsx_temp_file(task["id"], run_id)
        try:
            wb = openpyxl.load_workbook(tmp_xlsx)
            # 5 rows with sheet_row_limit=2 -> 3 sheets (2, 2, 1)
            self.assertEqual(wb.sheetnames, ["Sheet1", "Sheet2", "Sheet3"])
            self.assertEqual(wb["Sheet1"].max_row, 3)  # header + 2
            self.assertEqual(wb["Sheet2"].max_row, 3)  # header + 2
            self.assertEqual(wb["Sheet3"].max_row, 2)  # header + 1
            wb.close()
        finally:
            if tmp_xlsx.exists():
                tmp_xlsx.unlink()

    def test_executor_failure_pause_and_resume(self):
        task = self.store.create_task(
            {
                "name": "并发续传",
                "profile_id": "db1",
                "batch_size": 1,
                "concurrency": 2,
                "max_retries": 0,
            }
        )
        fail_once = {"done": False}
        lock = threading.Lock()

        def mock_runner(profile, sql_template, values):
            k = values[0]
            with lock:
                if k == "k2" and not fail_once["done"]:
                    fail_once["done"] = True
                    raise RuntimeError("模拟网络抖动")
            return [{"k": k, "ok": 1}], ["k", "ok"]

        executor = RunExecutor(self.store, self.profile_store, batch_runner=mock_runner)
        run = executor.start_run(task["id"], ["k1", "k2", "k3"])
        run_id = run["run_id"]

        # Wait for coordinator to pause on failure
        for _ in range(50):
            m = self.store.get_run_manifest(task["id"], run_id)
            if m["status"] == "paused" and not executor.is_run_active(task["id"], run_id):
                break
            time.sleep(0.05)

        paused = self.store.get_run_manifest(task["id"], run_id)
        self.assertEqual(paused["status"], "paused")
        self.assertTrue(len(paused["failed_batches"]) >= 1)
        self.assertIn("失败", paused["pause_reason"])

        # Resume should re-run failed batch and finish
        executor.resume_run(task["id"], run_id)
        for _ in range(50):
            m = self.store.get_run_manifest(task["id"], run_id)
            if m["status"] == "completed" and not executor.is_run_active(task["id"], run_id):
                break
            time.sleep(0.05)

        completed = self.store.get_run_manifest(task["id"], run_id)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["done_batches"], 3)
        self.assertEqual(completed["result_rows_count"], 3)

    def test_executor_retry_succeeds_and_startup_recovery(self):
        task = self.store.create_task(
            {"name": "重试测试", "profile_id": "db1", "batch_size": 1, "max_retries": 2}
        )
        attempts = {"count": 0}

        def flaky_runner(profile, sql_template, values):
            attempts["count"] += 1
            if attempts["count"] <= 2:
                raise RuntimeError("瞬时错误")
            return [{"k": values[0]}], ["k"]

        executor = RunExecutor(self.store, self.profile_store, batch_runner=flaky_runner)
        run = executor.start_run(task["id"], ["k1"])
        for _ in range(60):
            m = self.store.get_run_manifest(task["id"], run["run_id"])
            if m["status"] == "completed" and not executor.is_run_active(task["id"], run["run_id"]):
                break
            time.sleep(0.05)

        m = self.store.get_run_manifest(task["id"], run["run_id"])
        self.assertEqual(m["status"], "completed")
        self.assertEqual(attempts["count"], 3)

        # Simulate unclean shutdown: force status=running and run recover_on_startup
        self.store.update_run_manifest(task["id"], run["run_id"], lambda x: x.update({"status": "running"}))
        executor.recover_on_startup()
        recovered = self.store.get_run_manifest(task["id"], run["run_id"])
        self.assertEqual(recovered["status"], "paused")
        self.assertEqual(recovered["pause_reason"], "服务重启")

    def test_http_server_same_origin_and_api_flow(self):
        # TODO: [FastAPI 迁移思路 - 用 TestClient 替代真实起端口线程]
        # 1. 从 fastapi.testclient 导入 TestClient，配合工厂函数 create_app(base_dir=self.base, batch_runner=mock_runner) 构造 client = TestClient(app)。
        # 2. 用 with TestClient(app) as client: 还能自动触发 FastAPI 的 lifespan 启动与关闭逻辑。
        # 3. 将下面的 urlopen / Request 改为 client.get(...) / client.post(...)，继续回归校验同源无 CORS 头、密码脱敏、任务执行轮询、CSV 导出及 409 状态码。
        (self.base / "frontend").mkdir(parents=True, exist_ok=True)
        (self.base / "frontend" / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        old_env_p = os.environ.get("BQT_PROFILES_PATH")
        old_env_d = os.environ.get("BQT_DATA_DIR")
        os.environ["BQT_PROFILES_PATH"] = str(self.profiles_yaml)
        os.environ["BQT_DATA_DIR"] = str(self.data_dir)
        try:
            def mock_runner(profile, sql_template, values):
                return [{"id": v} for v in values], ["id"]

            server, ctx = create_server(host="127.0.0.1", port=0, base_dir=self.base, batch_runner=mock_runner)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                # 1. Static file has no CORS header
                with urlopen(f"http://127.0.0.1:{port}/") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))
                    self.assertEqual(resp.read().decode("utf-8"), "<html>ok</html>")

                # 2. Profiles endpoint omits password
                with urlopen(f"http://127.0.0.1:{port}/api/profiles") as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertNotIn("password", data["profiles"][0])

                # 3. Create task and start run
                req_task = Request(
                    f"http://127.0.0.1:{port}/api/tasks",
                    data=json.dumps({"name": "API任务", "profile_id": "db1", "batch_size": 2}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_task) as resp:
                    task_id = json.loads(resp.read().decode("utf-8"))["task"]["id"]

                req_run = Request(
                    f"http://127.0.0.1:{port}/api/tasks/{task_id}/runs",
                    data=json.dumps({"keys": ["1", "2", "3"]}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req_run) as resp:
                    run_id = json.loads(resp.read().decode("utf-8"))["run"]["run_id"]

                for _ in range(50):
                    with urlopen(f"http://127.0.0.1:{port}/api/tasks/{task_id}/runs/{run_id}") as resp:
                        r = json.loads(resp.read().decode("utf-8"))["run"]
                        if r["status"] == "completed":
                            break
                    time.sleep(0.05)

                # 4. Export CSV
                with urlopen(f"http://127.0.0.1:{port}/api/tasks/{task_id}/runs/{run_id}/export?format=csv") as resp:
                    csv_body = resp.read().decode("utf-8-sig")
                    self.assertIn("id", csv_body)
                    self.assertIn("3", csv_body)

                # 5. Exporting paused run returns 409
                ctx.store.update_run_manifest(task_id, run_id, lambda m: m.update({"status": "paused"}))
                with self.assertRaises(HTTPError) as err_ctx:
                    urlopen(f"http://127.0.0.1:{port}/api/tasks/{task_id}/runs/{run_id}/export?format=csv")
                self.assertEqual(err_ctx.exception.code, 409)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            if old_env_p is None:
                os.environ.pop("BQT_PROFILES_PATH", None)
            else:
                os.environ["BQT_PROFILES_PATH"] = old_env_p
            if old_env_d is None:
                os.environ.pop("BQT_DATA_DIR", None)
            else:
                os.environ["BQT_DATA_DIR"] = old_env_d


if __name__ == "__main__":
    unittest.main()
