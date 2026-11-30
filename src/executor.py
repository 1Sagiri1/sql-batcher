import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from src.db_exec import execute_batch


class _DynamicLimiter:
    """支持运行时动态调整全局最大并发槽位的信号量。"""

    def __init__(self, limit):
        self._cond = threading.Condition()
        self._limit = max(1, int(limit))
        self._active = 0

    def set_limit(self, new_limit):
        with self._cond:
            self._limit = max(1, int(new_limit))
            self._cond.notify_all()

    def get_limit(self):
        with self._cond:
            return self._limit

    def acquire(self):
        with self._cond:
            while self._active >= self._limit:
                self._cond.wait(timeout=0.2)
            self._active += 1

    def release(self):
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()


class _RunController:
    def __init__(self):
        self.pause_requested = False
        self.user_pause_reason = ""
        self.auto_pause_reason = ""
        self.thread = None


class RunExecutor:
    """管理运行生命周期：并发派发批次、失败重试、暂停与断点续传。"""

    def __init__(self, store, profile_store, batch_runner=execute_batch):
        self.store = store
        self.profile_store = profile_store
        self.batch_runner = batch_runner
        settings = self.store.get_settings()
        self._limiter = _DynamicLimiter(settings["global_max_workers"])
        self._pool = ThreadPoolExecutor(max_workers=64, thread_name_prefix="bqt-worker")
        self._active_lock = threading.Lock()
        self._active_runs = {}  # (task_id, run_id) -> _RunController

    def set_global_max_workers(self, max_workers):
        self._limiter.set_limit(max_workers)

    def recover_on_startup(self):
        now_ms = int(time.time() * 1000)
        for manifest in self.store.list_all_runs():
            if manifest.get("status") == "running":
                task_id = manifest["task_id"]
                run_id = manifest["run_id"]
                def _mark_paused(m):
                    if m.get("status") == "running":
                        seg_start = int(m.get("started_at") or now_ms)
                        m["elapsed_ms"] = int(m.get("elapsed_ms") or 0) + max(0, now_ms - seg_start)
                        m["status"] = "paused"
                        m["pause_reason"] = "服务重启"
                        m["ended_at"] = now_ms
                self.store.update_run_manifest(task_id, run_id, _mark_paused)

    def is_run_active(self, task_id, run_id):
        with self._active_lock:
            return (task_id, run_id) in self._active_runs

    def start_run(self, task_id, keys):
        task = self.store.get_task(task_id)
        if not task:
            raise ValueError("任务不存在")
        profile = self.profile_store.get(task["profile_id"])
        if not profile:
            raise ValueError("任务绑定的数据库配置不存在或已缺失")

        manifest = self.store.create_run(task, keys)
        run_id = manifest["run_id"]
        batches = self.store.load_run_batches(task_id, run_id)
        pending_indices = list(range(len(batches)))
        self._launch_coordinator(task_id, run_id, batches, pending_indices)
        return self.store.get_run_manifest(task_id, run_id)

    def pause_run(self, task_id, run_id):
        manifest = self.store.get_run_manifest(task_id, run_id)
        if not manifest:
            raise ValueError("运行记录不存在")
        with self._active_lock:
            controller = self._active_runs.get((task_id, run_id))
        if controller:
            controller.pause_requested = True
            controller.user_pause_reason = "用户暂停"
            return self.store.get_run_manifest(task_id, run_id)

        if manifest.get("status") == "running":
            now_ms = int(time.time() * 1000)
            def _pause(m):
                if m.get("status") == "running":
                    seg_start = int(m.get("started_at") or now_ms)
                    m["elapsed_ms"] = int(m.get("elapsed_ms") or 0) + max(0, now_ms - seg_start)
                    m["status"] = "paused"
                    m["pause_reason"] = "用户暂停"
                    m["ended_at"] = now_ms
            return self.store.update_run_manifest(task_id, run_id, _pause)
        return manifest

    def resume_run(self, task_id, run_id):
        manifest = self.store.get_run_manifest(task_id, run_id)
        if not manifest:
            raise ValueError("运行记录不存在")
        if manifest.get("status") != "paused":
            raise ValueError("仅已暂停的运行可以继续")
        if self.is_run_active(task_id, run_id):
            return manifest

        profile_id = manifest["snapshot"]["profile_id"]
        profile = self.profile_store.get(profile_id)
        if not profile:
            raise ValueError("配置缺失，无法继续运行")

        batches = self.store.load_run_batches(task_id, run_id)
        total_batches = len(batches)
        failed_indices = []
        seen = set()
        for fb in manifest.get("failed_batches") or []:
            idx = int(fb.get("batch_index"))
            if 0 <= idx < total_batches and idx not in seen:
                failed_indices.append(idx)
                seen.add(idx)

        remaining_indices = [
            i for i in range(total_batches)
            if i not in seen and not self.store.part_exists(task_id, run_id, i)
        ]
        pending_indices = failed_indices + remaining_indices

        now_ms = int(time.time() * 1000)
        def _mark_running(m):
            m["status"] = "running"
            m["pause_reason"] = ""
            m["failed_batches"] = []
            m["started_at"] = now_ms
            m["ended_at"] = None
        updated = self.store.update_run_manifest(task_id, run_id, _mark_running)

        if not pending_indices:
            def _mark_done(m):
                m["status"] = "completed"
                m["ended_at"] = now_ms
            return self.store.update_run_manifest(task_id, run_id, _mark_done)

        self._launch_coordinator(task_id, run_id, batches, pending_indices)
        return updated

    def _launch_coordinator(self, task_id, run_id, batches, pending_indices):
        controller = _RunController()
        with self._active_lock:
            self._active_runs[(task_id, run_id)] = controller
        t = threading.Thread(
            target=self._run_coordinator,
            args=(task_id, run_id, batches, pending_indices, controller),
            daemon=True,
            name=f"bqt-coord-{run_id}",
        )
        controller.thread = t
        t.start()

    def _execute_one_batch(self, task_id, run_id, batch_index, chunk, profile, sql_template, max_retries, controller):
        last_err = None
        for attempt in range(max_retries + 1):
            if controller.pause_requested and attempt > 0:
                raise RuntimeError("运行已请求暂停，停止重试")
            self._limiter.acquire()
            try:
                rows, columns = self.batch_runner(profile, sql_template, chunk)
            except Exception as exc:
                last_err = exc
                if attempt < max_retries and not controller.pause_requested:
                    time.sleep(min(2.0, 0.3 * (attempt + 1)))
                    continue
                raise last_err
            finally:
                self._limiter.release()

            if not columns and rows:
                columns = list(rows[0].keys())
            self.store.write_part(task_id, run_id, batch_index, columns, rows)
            return batch_index, len(chunk), columns, len(rows)

    def _run_coordinator(self, task_id, run_id, batches, pending_indices, controller):
        segment_start_ms = int(time.time() * 1000)
        try:
            manifest = self.store.get_run_manifest(task_id, run_id)
            snapshot = manifest["snapshot"]
            profile = self.profile_store.get(snapshot["profile_id"])
            if not profile:
                raise RuntimeError("配置缺失")

            concurrency = max(1, min(int(snapshot.get("concurrency") or 4), self._limiter.get_limit()))
            max_retries = max(0, int(snapshot.get("max_retries") or 0))
            sql_template = snapshot["sql"]

            queue = list(pending_indices)
            in_flight = {}  # future -> batch_index

            while queue or in_flight:
                while queue and len(in_flight) < concurrency and not controller.pause_requested:
                    b_idx = queue.pop(0)
                    chunk = batches[b_idx]
                    fut = self._pool.submit(
                        self._execute_one_batch,
                        task_id,
                        run_id,
                        b_idx,
                        chunk,
                        profile,
                        sql_template,
                        max_retries,
                        controller,
                    )
                    in_flight[fut] = b_idx

                if not in_flight:
                    break

                done_futs, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    b_idx = in_flight.pop(fut)
                    try:
                        _, chunk_len, cols, row_count = fut.result()
                        def _on_success(m):
                            completed = set(m.get("completed_batches") or [])
                            if b_idx not in completed:
                                completed.add(b_idx)
                                m["completed_batches"] = sorted(completed)
                                m["done_batches"] = len(completed)
                                m["done_keys"] = int(m.get("done_keys") or 0) + chunk_len
                                m["result_rows_count"] = int(m.get("result_rows_count") or 0) + row_count
                            if cols and not m.get("columns"):
                                m["columns"] = list(cols)
                        self.store.update_run_manifest(task_id, run_id, _on_success)
                    except Exception as exc:
                        err_msg = str(exc)
                        controller.pause_requested = True
                        if not controller.auto_pause_reason:
                            controller.auto_pause_reason = f"批次 #{b_idx + 1} 失败: {err_msg}"
                        def _on_fail(m):
                            failed = list(m.get("failed_batches") or [])
                            if not any(item.get("batch_index") == b_idx for item in failed):
                                failed.append({"batch_index": b_idx, "error": err_msg})
                            m["failed_batches"] = failed
                        self.store.update_run_manifest(task_id, run_id, _on_fail)

            now_ms = int(time.time() * 1000)
            def _finalize(m):
                m["elapsed_ms"] = int(m.get("elapsed_ms") or 0) + max(0, now_ms - segment_start_ms)
                m["ended_at"] = now_ms
                if controller.pause_requested or (m.get("failed_batches") or []):
                    m["status"] = "paused"
                    m["pause_reason"] = controller.auto_pause_reason or controller.user_pause_reason or "用户暂停"
                else:
                    m["status"] = "completed"
                    m["pause_reason"] = ""
            self.store.update_run_manifest(task_id, run_id, _finalize)
        except Exception as exc:
            now_ms = int(time.time() * 1000)
            def _on_crash(m):
                m["elapsed_ms"] = int(m.get("elapsed_ms") or 0) + max(0, now_ms - segment_start_ms)
                m["status"] = "paused"
                m["pause_reason"] = f"执行异常: {exc}"
                m["ended_at"] = now_ms
            self.store.update_run_manifest(task_id, run_id, _on_crash)
        finally:
            with self._active_lock:
                self._active_runs.pop((task_id, run_id), None)
