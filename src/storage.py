import csv
import json
import os
import shutil
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import xlsxwriter


EXCEL_MAX_DATA_ROWS = 1048575  # 1048576 - 1 header row
DEFAULT_XLSX_SHEET_ROWS = 1000000
DEFAULT_GLOBAL_MAX_WORKERS = 16


def resolve_data_dir(base_dir):
    env_dir = (os.environ.get("SQL_BATCHER_DATA_DIR") or os.environ.get("BQT_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(base_dir) / "data"


def clamp_int(value, min_val, max_val, default_val):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default_val
    return max(min_val, min(max_val, parsed))


def atomic_write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def atomic_read_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


class DataStore:
    """持久化管理任务定义、全局设置、运行 manifest、分片 CSV 与结果文件。"""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        self.results_dir = self.data_dir / "results"
        self.tasks_path = self.data_dir / "tasks.json"
        self.settings_path = self.data_dir / "settings.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self._tasks_lock = threading.RLock()
        self._run_locks_guard = threading.Lock()
        self._run_locks = {}

    def _get_run_lock(self, task_id, run_id):
        key = f"{task_id}/{run_id}"
        with self._run_locks_guard:
            lock = self._run_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._run_locks[key] = lock
            return lock

    # --- Settings ---
    def get_settings(self):
        with self._tasks_lock:
            raw = atomic_read_json(self.settings_path, {}) or {}
            env_workers = (
                os.environ.get("SQL_BATCHER_GLOBAL_MAX_WORKERS")
                or os.environ.get("BQT_GLOBAL_MAX_WORKERS")
                or ""
            ).strip()
            default_workers = clamp_int(env_workers, 1, 64, DEFAULT_GLOBAL_MAX_WORKERS) if env_workers else DEFAULT_GLOBAL_MAX_WORKERS
            global_max_workers = clamp_int(raw.get("global_max_workers"), 1, 64, default_workers)
            return {"global_max_workers": global_max_workers}

    def update_settings(self, patch):
        with self._tasks_lock:
            current = self.get_settings()
            if "global_max_workers" in patch:
                current["global_max_workers"] = clamp_int(patch["global_max_workers"], 1, 64, current["global_max_workers"])
            atomic_write_json(self.settings_path, current)
            return current

    # --- Tasks ---
    def _normalize_task(self, raw, fallback_index=1):
        return {
            "id": str(raw.get("id") or uuid.uuid4()),
            "name": str(raw.get("name") or f"任务 {fallback_index}").strip() or f"任务 {fallback_index}",
            "profile_id": str(raw.get("profile_id") or "").strip(),
            "file_name": str(raw.get("file_name") or "").strip(),
            "sql": str(raw.get("sql") or "SELECT * FROM source_data WHERE 1=1 AND id IN ({})"),
            "batch_size": clamp_int(raw.get("batch_size"), 1, 100000, 3000),
            "concurrency": clamp_int(raw.get("concurrency"), 1, 64, 4),
            "max_retries": clamp_int(raw.get("max_retries"), 0, 20, 0),
            "export_type": "xlsx" if raw.get("export_type") == "xlsx" else "csv",
            "csv_encoding": raw.get("csv_encoding") if raw.get("csv_encoding") in {"auto", "utf8", "utf8bom"} else "auto",
            "xlsx_sheet_rows": clamp_int(raw.get("xlsx_sheet_rows"), 1, EXCEL_MAX_DATA_ROWS, DEFAULT_XLSX_SHEET_ROWS),
            "created_at": raw.get("created_at") or int(time.time() * 1000),
        }

    def list_tasks(self):
        with self._tasks_lock:
            items = atomic_read_json(self.tasks_path, []) or []
            return [self._normalize_task(t, i) for i, t in enumerate(items, start=1)]

    def get_task(self, task_id):
        for task in self.list_tasks():
            if task["id"] == task_id:
                return task
        return None

    def create_task(self, payload=None):
        with self._tasks_lock:
            tasks = self.list_tasks()
            new_task = self._normalize_task(payload or {}, len(tasks) + 1)
            tasks.append(new_task)
            atomic_write_json(self.tasks_path, tasks)
            return new_task

    def update_task(self, task_id, patch):
        with self._tasks_lock:
            tasks = self.list_tasks()
            updated = None
            for idx, task in enumerate(tasks):
                if task["id"] == task_id:
                    merged = {**task, **(patch or {}), "id": task_id}
                    updated = self._normalize_task(merged, idx + 1)
                    tasks[idx] = updated
                    break
            if updated is None:
                return None
            atomic_write_json(self.tasks_path, tasks)
            return updated

    def delete_task(self, task_id):
        # TODO: [#待做task] 删任务联动清磁盘 + 运行记录清理：
        # 1. delete_task() 移除任务后，先确保没有运行中的协调线程，再用 shutil.rmtree(self.results_dir / str(task_id), ignore_errors=True) 删除对应的结果目录，避免产生孤儿目录。
        # 2. 新增 delete_run(task_id, run_id)：获取 run 锁并校验 status != "running" 后，删除对应的 run_dir(task_id, run_id)。
        # 3. 新增 cleanup_orphan_results() / prune_old_runs()：扫描 results_dir 下不在 tasks.json 中的孤儿目录，或按任务只保留最近 N 次运行。
        with self._tasks_lock:
            tasks = self.list_tasks()
            new_tasks = [t for t in tasks if t["id"] != task_id]
            if len(new_tasks) == len(tasks):
                return False
            atomic_write_json(self.tasks_path, new_tasks)
            return True

    # --- Runs & Manifest ---
    def run_dir(self, task_id, run_id):
        return self.results_dir / str(task_id) / str(run_id)

    def parts_dir(self, task_id, run_id):
        return self.run_dir(task_id, run_id) / "parts"

    def manifest_path(self, task_id, run_id):
        return self.run_dir(task_id, run_id) / "manifest.json"

    def keys_path(self, task_id, run_id):
        return self.run_dir(task_id, run_id) / "keys.csv"

    def result_csv_path(self, task_id, run_id):
        return self.run_dir(task_id, run_id) / "result.csv"

    def part_path(self, task_id, run_id, batch_index):
        return self.parts_dir(task_id, run_id) / f"part-{int(batch_index):06d}.csv"

    def create_run(self, task, keys):
        clean_keys = [str(k).strip() for k in (keys or []) if str(k).strip()]
        if not clean_keys:
            raise ValueError("查询键列表不能为空")

        now_ms = int(time.time() * 1000)
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        run_id = f"{ts_str}_{uuid.uuid4().hex[:6]}"
        rdir = self.run_dir(task["id"], run_id)
        pdir = self.parts_dir(task["id"], run_id)
        pdir.mkdir(parents=True, exist_ok=True)

        # 保存 keys.csv
        with self.keys_path(task["id"], run_id).open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["key"])
            for k in clean_keys:
                writer.writerow([k])

        batch_size = clamp_int(task.get("batch_size"), 1, 100000, 3000)
        total_keys = len(clean_keys)
        total_batches = (total_keys + batch_size - 1) // batch_size

        manifest = {
            "run_id": run_id,
            "task_id": task["id"],
            "status": "running",
            "pause_reason": "",
            "snapshot": {
                "name": task["name"],
                "profile_id": task["profile_id"],
                "file_name": task.get("file_name", ""),
                "sql": task["sql"],
                "batch_size": batch_size,
                "concurrency": clamp_int(task.get("concurrency"), 1, 64, 4),
                "max_retries": clamp_int(task.get("max_retries"), 0, 20, 0),
                "export_type": task.get("export_type", "csv"),
                "csv_encoding": task.get("csv_encoding", "auto"),
                "xlsx_sheet_rows": clamp_int(task.get("xlsx_sheet_rows"), 1, EXCEL_MAX_DATA_ROWS, DEFAULT_XLSX_SHEET_ROWS),
            },
            "total_keys": total_keys,
            "done_keys": 0,
            "total_batches": total_batches,
            "done_batches": 0,
            "result_rows_count": 0,
            "completed_batches": [],
            "failed_batches": [],
            "columns": [],
            "merged": False,
            "result_file": "",
            "result_size_bytes": 0,
            "created_at": now_ms,
            "started_at": now_ms,
            "ended_at": None,
            "elapsed_ms": 0,
        }
        atomic_write_json(self.manifest_path(task["id"], run_id), manifest)
        return manifest

    def get_run_manifest(self, task_id, run_id):
        lock = self._get_run_lock(task_id, run_id)
        with lock:
            return atomic_read_json(self.manifest_path(task_id, run_id), None)

    def save_run_manifest(self, task_id, run_id, manifest):
        lock = self._get_run_lock(task_id, run_id)
        with lock:
            atomic_write_json(self.manifest_path(task_id, run_id), manifest)

    def update_run_manifest(self, task_id, run_id, updater):
        lock = self._get_run_lock(task_id, run_id)
        with lock:
            manifest = atomic_read_json(self.manifest_path(task_id, run_id), None)
            if manifest is None:
                return None
            updater(manifest)
            atomic_write_json(self.manifest_path(task_id, run_id), manifest)
            return manifest

    def load_run_batches(self, task_id, run_id):
        manifest = self.get_run_manifest(task_id, run_id)
        if not manifest:
            raise FileNotFoundError("运行记录不存在")
        batch_size = manifest["snapshot"]["batch_size"]
        kpath = self.keys_path(task_id, run_id)
        keys = []
        with kpath.open("r", encoding="utf-8", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            for row in reader:
                if row:
                    keys.append(row[0])
        return [keys[i : i + batch_size] for i in range(0, len(keys), batch_size)]

    def write_part(self, task_id, run_id, batch_index, columns, rows):
        ppath = self.part_path(task_id, run_id, batch_index)
        ppath.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".part-{batch_index:06d}.", suffix=".tmp", dir=str(ppath.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                if columns:
                    writer = csv.writer(f, lineterminator="\n")
                    writer.writerow(columns)
                    for row in rows:
                        writer.writerow(["" if row.get(col) is None else row.get(col) for col in columns])
            os.replace(tmp_name, ppath)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def part_exists(self, task_id, run_id, batch_index):
        return self.part_path(task_id, run_id, batch_index).exists()

    def list_runs_for_task(self, task_id):
        tdir = self.results_dir / str(task_id)
        if not tdir.exists():
            return []
        runs = []
        for entry in tdir.iterdir():
            if not entry.is_dir():
                continue
            mpath = entry / "manifest.json"
            if mpath.exists():
                manifest = atomic_read_json(mpath, None)
                if manifest:
                    runs.append(manifest)
        runs.sort(key=lambda r: r.get("created_at", 0), reverse=True)
        return runs

    def list_all_runs(self):
        if not self.results_dir.exists():
            return []
        runs = []
        for task_dir in self.results_dir.iterdir():
            if not task_dir.is_dir():
                continue
            runs.extend(self.list_runs_for_task(task_dir.name))
        return runs

    def get_disk_usage_bytes(self):
        if not self.results_dir.exists():
            return 0
        total = 0
        for root, _, files in os.walk(self.results_dir):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return total

    # --- Merge & Export ---
    def merge_run_parts(self, task_id, run_id):
        lock = self._get_run_lock(task_id, run_id)
        with lock:
            manifest = atomic_read_json(self.manifest_path(task_id, run_id), None)
            if not manifest:
                raise FileNotFoundError("运行记录不存在")
            if manifest.get("status") != "completed":
                raise RuntimeError("仅允许导出已完成的运行")

            final_csv = self.result_csv_path(task_id, run_id)
            if manifest.get("merged") and final_csv.exists():
                return final_csv

            total_batches = int(manifest.get("total_batches", 0))
            expected_rows = int(manifest.get("result_rows_count", 0))
            columns = list(manifest.get("columns") or [])

            fd, tmp_name = tempfile.mkstemp(prefix=".result.", suffix=".tmp", dir=str(final_csv.parent))
            copied_rows = 0
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as out_f:
                    writer = csv.writer(out_f, lineterminator="\r\n")
                    header_written = False
                    if columns:
                        writer.writerow(columns)
                        header_written = True

                    for idx in range(total_batches):
                        ppath = self.part_path(task_id, run_id, idx)
                        if not ppath.exists():
                            raise RuntimeError(f"缺少分片文件 part-{idx:06d}.csv，无法合并")
                        if ppath.stat().st_size == 0:
                            continue
                        with ppath.open("r", encoding="utf-8", newline="") as in_f:
                            reader = csv.reader(in_f)
                            part_header = next(reader, None)
                            if part_header and not header_written:
                                writer.writerow(part_header)
                                columns = part_header
                                header_written = True
                            for row in reader:
                                writer.writerow(row)
                                copied_rows += 1

                if copied_rows != expected_rows:
                    raise RuntimeError(f"合并校验失败：期望 {expected_rows} 行，实际合并 {copied_rows} 行")

                os.replace(tmp_name, final_csv)
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise

            manifest["columns"] = columns
            manifest["merged"] = True
            manifest["result_file"] = "result.csv"
            manifest["result_size_bytes"] = final_csv.stat().st_size
            atomic_write_json(self.manifest_path(task_id, run_id), manifest)

            pdir = self.parts_dir(task_id, run_id)
            if pdir.exists():
                shutil.rmtree(pdir, ignore_errors=True)
            return final_csv

    def build_xlsx_temp_file(self, task_id, run_id):
        result_csv = self.merge_run_parts(task_id, run_id)
        manifest = self.get_run_manifest(task_id, run_id)
        sheet_row_limit = clamp_int(
            manifest.get("snapshot", {}).get("xlsx_sheet_rows"),
            1,
            EXCEL_MAX_DATA_ROWS,
            DEFAULT_XLSX_SHEET_ROWS,
        )

        fd, tmp_xlsx = tempfile.mkstemp(prefix="bqt_export_", suffix=".xlsx")
        os.close(fd)
        try:
            wb = xlsxwriter.Workbook(tmp_xlsx, {"constant_memory": True})
            with result_csv.open("r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                header = next(reader, None) or list(manifest.get("columns") or [])
                sheet_idx = 1
                ws = wb.add_worksheet(f"Sheet{sheet_idx}")
                row_in_sheet = 0
                if header:
                    ws.write_row(0, 0, header)
                    row_in_sheet = 1
                data_rows_in_sheet = 0

                for row in reader:
                    if data_rows_in_sheet >= sheet_row_limit:
                        sheet_idx += 1
                        ws = wb.add_worksheet(f"Sheet{sheet_idx}")
                        row_in_sheet = 0
                        if header:
                            ws.write_row(0, 0, header)
                            row_in_sheet = 1
                        data_rows_in_sheet = 0
                    ws.write_row(row_in_sheet, 0, row)
                    row_in_sheet += 1
                    data_rows_in_sheet += 1
            wb.close()
            return Path(tmp_xlsx)
        except Exception:
            if os.path.exists(tmp_xlsx):
                os.unlink(tmp_xlsx)
            raise
