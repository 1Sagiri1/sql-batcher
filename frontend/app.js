const THEME_STORAGE_KEY = "sql_batcher_theme";
const LARGE_ROW_THRESHOLD = 200000;
const EXCEL_MAX_DATA_ROWS = 1048575;
const XLSX_CDN = "https://cdn.jsdelivr.net/npm/xlsx@0.18.5/+esm";
const DUCKDB_CDN = "https://cdn.jsdelivr.net/npm/@duckdb/duckdb-wasm@1.29.0/+esm";

let XLSX = null;
let duckdb = null;

const state = {
  profiles: [],
  profileLoadError: "",
  activeProfileId: "",
  profileTestResults: {},
  fileContexts: [],
  activeFileId: "",
  tasks: [],
  activeTaskId: "",
  settings: { global_max_workers: 16 },
  diskUsageBytes: 0,
  pollTimer: null,
  saveTimers: new Map()
  // TODO: [#待做task] 报错长文本折叠：在这里补充状态字段（例如 expandedRunReasons: new Set()）记录已展开的 run_id，避免轮询重渲染 renderTaskRunsList() 时折叠状态被重置
};

const els = {
  appHealth: document.getElementById("appHealth"),
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  diskUsageBadge: document.getElementById("diskUsageBadge"),
  reloadProfilesBtn: document.getElementById("reloadProfilesBtn"),
  profileLoadAlert: document.getElementById("profileLoadAlert"),
  profileTabs: document.getElementById("profileTabs"),
  roProfileName: document.getElementById("roProfileName"),
  roProfileType: document.getElementById("roProfileType"),
  roProfileHost: document.getElementById("roProfileHost"),
  roProfilePort: document.getElementById("roProfilePort"),
  roProfileUser: document.getElementById("roProfileUser"),
  roProfileDatabase: document.getElementById("roProfileDatabase"),
  testProfileBtn: document.getElementById("testProfileBtn"),
  testProfileStatus: document.getElementById("testProfileStatus"),
  dataFileInput: document.getElementById("dataFileInput"),
  dropZone: document.getElementById("dropZone"),
  fileMeta: document.getElementById("fileMeta"),
  importedFilesList: document.getElementById("importedFilesList"),
  sheetSelect: document.getElementById("sheetSelect"),
  previewTable: document.getElementById("previewTable"),
  selectedColumnMeta: document.getElementById("selectedColumnMeta"),
  globalMaxWorkersInput: document.getElementById("globalMaxWorkersInput"),
  saveGlobalWorkersBtn: document.getElementById("saveGlobalWorkersBtn"),
  addTaskBtn: document.getElementById("addTaskBtn"),
  runAllBtn: document.getElementById("runAllBtn"),
  globalProgressBar: document.getElementById("globalProgressBar"),
  globalProgressText: document.getElementById("globalProgressText"),
  globalProgressMeta: document.getElementById("globalProgressMeta"),
  taskGrid: document.getElementById("taskGrid"),
  taskDetailPanel: document.getElementById("taskDetailPanel"),
  detailTaskTitle: document.getElementById("detailTaskTitle"),
  detailSaveHint: document.getElementById("detailSaveHint"),
  detailRunBtn: document.getElementById("detailRunBtn"),
  deleteActiveTaskBtn: document.getElementById("deleteActiveTaskBtn"),
  detailProfileWarning: document.getElementById("detailProfileWarning"),
  detailName: document.getElementById("detailName"),
  detailProfileId: document.getElementById("detailProfileId"),
  detailFileId: document.getElementById("detailFileId"),
  detailBatchSize: document.getElementById("detailBatchSize"),
  detailConcurrency: document.getElementById("detailConcurrency"),
  detailMaxRetries: document.getElementById("detailMaxRetries"),
  detailExportType: document.getElementById("detailExportType"),
  detailCsvEncoding: document.getElementById("detailCsvEncoding"),
  detailXlsxSheetRows: document.getElementById("detailXlsxSheetRows"),
  detailSql: document.getElementById("detailSql"),
  taskRunsList: document.getElementById("taskRunsList")
};

boot();

async function boot() {
  try {
    initTheme();
    bindEvents();
    await Promise.all([fetchProfiles(), fetchSettings(), fetchTasks()]);
    renderProfiles();
    renderImportedFiles();
    renderSheetPreview();
    renderTaskGrid();
    renderTaskDetail();
    renderGlobalProgress();
    syncPolling();
    window.__APP_READY = true;
    if (els.appHealth) {
      els.appHealth.textContent = "工作台已就绪";
      els.appHealth.className = "app-health ok";
    }
  } catch (error) {
    console.error("Boot failed:", error);
    window.__APP_BOOT_ERROR = safeErrorMessage(error, "初始化失败");
    if (els.appHealth) {
      els.appHealth.textContent = `初始化失败: ${window.__APP_BOOT_ERROR}`;
      els.appHealth.className = "app-health err";
    }
  }
}

function initTheme() {
  const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  applyTheme(current, false);
}

function applyTheme(theme, persist = true) {
  const next = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  if (els.themeToggleBtn) {
    els.themeToggleBtn.setAttribute("aria-checked", next === "dark" ? "true" : "false");
  }
  if (persist) {
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch (_) {}
  }
}

function toggleTheme() {
  const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  applyTheme(current === "dark" ? "light" : "dark", true);
}

function bindEvents() {
  if (els.themeToggleBtn) {
    els.themeToggleBtn.addEventListener("click", toggleTheme);
  }
  els.reloadProfilesBtn.addEventListener("click", reloadProfilesAndTest);
  els.testProfileBtn.addEventListener("click", testActiveProfileConnection);

  els.profileTabs.addEventListener("click", (event) => {
    const tab = event.target.closest(".tab");
    if (!tab) return;
    state.activeProfileId = tab.dataset.id || "";
    renderProfiles();
  });

  els.dataFileInput.addEventListener("change", async (event) => {
    const [file] = event.target.files || [];
    if (file) await importDataFile(file);
    event.target.value = "";
  });

  ["dragenter", "dragover"].forEach((type) => {
    els.dropZone.addEventListener(type, (event) => {
      event.preventDefault();
      els.dropZone.classList.add("dragging");
    });
  });

  ["dragleave", "drop"].forEach((type) => {
    els.dropZone.addEventListener(type, (event) => {
      event.preventDefault();
      els.dropZone.classList.remove("dragging");
    });
  });

  els.dropZone.addEventListener("drop", async (event) => {
    const [file] = event.dataTransfer?.files || [];
    if (file) await importDataFile(file);
  });

  document.querySelectorAll("input[name='hasHeader']").forEach((input) => {
    input.addEventListener("change", () => {
      const fileCtx = getActiveFileContext();
      if (!fileCtx) return;
      fileCtx.hasHeader = input.value === "true";
      renderSheetPreview();
      renderImportedFiles();
    });
  });

  els.sheetSelect.addEventListener("change", () => {
    const fileCtx = getActiveFileContext();
    if (fileCtx) {
      fileCtx.activeSheetIndex = Number(els.sheetSelect.value || 0);
    }
    renderSheetPreview();
  });

  els.previewTable.addEventListener("click", (event) => {
    const th = event.target.closest("th[data-col-index]");
    if (!th) return;
    const fileCtx = getActiveFileContext();
    if (!fileCtx) return;
    fileCtx.selectedColumnIndex = Number(th.dataset.colIndex);
    renderSheetPreview();
    renderImportedFiles();
    renderTaskGrid();
  });

  els.importedFilesList.addEventListener("click", (event) => {
    const delBtn = event.target.closest("[data-file-del-id]");
    if (delBtn) {
      event.preventDefault();
      event.stopPropagation();
      removeImportedFile(delBtn.dataset.fileDelId || "");
      return;
    }
    const row = event.target.closest("[data-file-id]");
    if (!row) return;
    setActiveFile(row.dataset.fileId || "");
  });

  els.saveGlobalWorkersBtn.addEventListener("click", saveGlobalSettings);
  els.addTaskBtn.addEventListener("click", createNewTask);
  els.runAllBtn.addEventListener("click", runAllTasksInParallel);

  els.taskGrid.addEventListener("click", onTaskGridClick);
  els.detailRunBtn.addEventListener("click", () => {
    if (state.activeTaskId) startNewRun(state.activeTaskId);
  });
  els.deleteActiveTaskBtn.addEventListener("click", () => {
    if (state.activeTaskId) deleteTask(state.activeTaskId);
  });

  const detailInputs = [
    els.detailName,
    els.detailProfileId,
    els.detailFileId,
    els.detailBatchSize,
    els.detailConcurrency,
    els.detailMaxRetries,
    els.detailExportType,
    els.detailCsvEncoding,
    els.detailXlsxSheetRows,
    els.detailSql
  ];
  detailInputs.forEach((el) => {
    el.addEventListener("input", onDetailFieldChange);
    el.addEventListener("change", onDetailFieldChange);
  });

  els.taskRunsList.addEventListener("click", onRunsListClick);
}

// --- API Helpers ---
async function apiRequest(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options
  });
  let data = {};
  try {
    data = await resp.json();
  } catch (_) {
    data = { ok: false, message: `HTTP ${resp.status}` };
  }
  if (!resp.ok || data.ok === false) {
    throw new Error(data.message || `请求失败 (${resp.status})`);
  }
  return data;
}

async function fetchProfiles() {
  const data = await apiRequest("/api/profiles");
  state.profiles = data.profiles || [];
  state.profileLoadError = data.load_error || "";
  if (!state.profiles.some((p) => p.id === state.activeProfileId)) {
    state.activeProfileId = state.profiles[0]?.id || "";
  }
}

async function fetchSettings() {
  const data = await apiRequest("/api/settings");
  state.settings = data.settings || { global_max_workers: 16 };
  state.diskUsageBytes = Number(data.disk_usage_bytes || 0);
  if (els.globalMaxWorkersInput) {
    els.globalMaxWorkersInput.value = String(state.settings.global_max_workers || 16);
  }
  renderDiskUsage();
}

async function fetchTasks() {
  const data = await apiRequest("/api/tasks");
  state.tasks = data.tasks || [];
  state.diskUsageBytes = Number(data.disk_usage_bytes || 0);
  if (!state.tasks.some((t) => t.id === state.activeTaskId)) {
    state.activeTaskId = state.tasks[0]?.id || "";
  }
  renderDiskUsage();
}

// --- Profiles (Read-only) ---
function getActiveProfile() {
  return state.profiles.find((p) => p.id === state.activeProfileId) || null;
}

function renderProfiles() {
  if (state.profileLoadError) {
    els.profileLoadAlert.textContent = state.profileLoadError;
    els.profileLoadAlert.classList.remove("hidden");
  } else {
    els.profileLoadAlert.classList.add("hidden");
  }

  if (state.profiles.length === 0) {
    els.profileTabs.innerHTML = '<span class="muted-hint">暂无可用配置</span>';
  } else {
    els.profileTabs.innerHTML = state.profiles
      .map((profile) => {
        const active = profile.id === state.activeProfileId ? "active" : "";
        const testRes = state.profileTestResults[profile.id];
        const dotClass = testRes ? (testRes.ok ? "ok" : "err") : "";
        return `<button type="button" class="tab ${active}" data-id="${escapeAttr(profile.id)}">
          <span class="dot ${dotClass}"></span>
          ${escapeHtml(profile.name || profile.id)}
        </button>`;
      })
      .join("");
  }

  const profile = getActiveProfile();
  if (!profile) {
    els.roProfileName.textContent = "-";
    els.roProfileType.textContent = "-";
    els.roProfileHost.textContent = "-";
    els.roProfilePort.textContent = "-";
    els.roProfileUser.textContent = "-";
    els.roProfileDatabase.textContent = "-";
    setProfileTestStatus("未测试", "");
    return;
  }

  els.roProfileName.textContent = `${profile.name} (${profile.id})`;
  els.roProfileType.textContent = profile.dbType === "clickhouse" ? "ClickHouse" : "MySQL";
  els.roProfileHost.textContent = profile.host || "-";
  els.roProfilePort.textContent = profile.port || "-";
  els.roProfileUser.textContent = profile.username || "-";
  els.roProfileDatabase.textContent = profile.database || "-";

  const testRes = state.profileTestResults[profile.id];
  if (!testRes) {
    setProfileTestStatus("未测试", "");
  } else {
    setProfileTestStatus(testRes.ok ? "连接成功" : `连接失败: ${testRes.message}`, testRes.ok ? "ok" : "err");
  }
}

function setProfileTestStatus(text, statusClass) {
  els.testProfileStatus.textContent = text;
  els.testProfileStatus.className = `test-status ${statusClass || ""}`.trim();
}

async function reloadProfilesAndTest() {
  els.reloadProfilesBtn.disabled = true;
  els.reloadProfilesBtn.textContent = "重新加载并测试中...";
  try {
    const data = await apiRequest("/api/profiles/reload", { method: "POST", body: "{}" });
    state.profiles = data.profiles || [];
    state.profileLoadError = data.load_error || "";
    state.profileTestResults = data.test_results || {};
    if (!state.profiles.some((p) => p.id === state.activeProfileId)) {
      state.activeProfileId = state.profiles[0]?.id || "";
    }
    const total = state.profiles.length;
    const okCount = Object.values(state.profileTestResults).filter((r) => r.ok).length;
    showToast(`配置已重载：${okCount}/${total} 个连接测试成功`, okCount === total ? "ok" : "warn");
    await fetchTasks();
    renderProfiles();
    renderTaskGrid();
    renderTaskDetail();
  } catch (error) {
    showToast(`重载失败: ${safeErrorMessage(error)}`, "err");
  } finally {
    els.reloadProfilesBtn.disabled = false;
    els.reloadProfilesBtn.textContent = "重新加载配置并测试";
  }
}

async function testActiveProfileConnection() {
  const profile = getActiveProfile();
  if (!profile) return;
  setProfileTestStatus("测试中...", "");
  try {
    const data = await apiRequest(`/api/profiles/${encodeURIComponent(profile.id)}/test`, {
      method: "POST",
      body: "{}"
    });
    state.profileTestResults[profile.id] = { ok: Boolean(data.ok), message: data.message || "连接成功" };
  } catch (error) {
    state.profileTestResults[profile.id] = { ok: false, message: safeErrorMessage(error) };
  }
  renderProfiles();
}

// --- Settings & Disk ---
async function saveGlobalSettings() {
  const val = clampInt(els.globalMaxWorkersInput.value, 1, 64, 16);
  els.globalMaxWorkersInput.value = String(val);
  try {
    const data = await apiRequest("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ global_max_workers: val })
    });
    state.settings = data.settings;
    showToast(`全局并发上限已更新为 ${val}`, "ok");
  } catch (error) {
    showToast(`设置失败: ${safeErrorMessage(error)}`, "err");
  }
}

function renderDiskUsage() {
  if (els.diskUsageBadge) {
    els.diskUsageBadge.textContent = `结果占用: ${formatBytes(state.diskUsageBytes)}`;
  }
}

// --- Tasks & Runs ---
function getActiveTask() {
  return state.tasks.find((t) => t.id === state.activeTaskId) || null;
}

function getLatestRun(task) {
  return task?.runs?.[0] || null;
}

function resolveTaskFileContext(task) {
  if (!task) return null;
  if (task.localFileId) {
    const byId = state.fileContexts.find((f) => f.id === task.localFileId);
    if (byId) return byId;
  }
  if (task.file_name) {
    return state.fileContexts.find((f) => f.fileName === task.file_name) || null;
  }
  return null;
}

async function createNewTask() {
  const defaultProfileId = state.activeProfileId || state.profiles[0]?.id || "";
  const activeFile = getActiveFileContext();
  try {
    const data = await apiRequest("/api/tasks", {
      method: "POST",
      body: JSON.stringify({
        name: `任务 ${state.tasks.length + 1}`,
        profile_id: defaultProfileId,
        file_name: activeFile ? activeFile.fileName : ""
      })
    });
    const newTask = data.task;
    if (activeFile) newTask.localFileId = activeFile.id;
    state.tasks.push(newTask);
    state.activeTaskId = newTask.id;
    renderTaskGrid();
    renderTaskDetail();
  } catch (error) {
    showToast(`新增任务失败: ${safeErrorMessage(error)}`, "err");
  }
}

async function deleteTask(taskId) {
  const task = state.tasks.find((t) => t.id === taskId);
  if (!task) return;
  const ok = window.confirm(`确认删除任务「${task.name}」？（已落盘的历史运行结果文件仍保留在 data/results/ 中）`);
  if (!ok) return;
  try {
    await apiRequest(`/api/tasks/${encodeURIComponent(taskId)}`, { method: "DELETE" });
    state.tasks = state.tasks.filter((t) => t.id !== taskId);
    if (state.activeTaskId === taskId) {
      state.activeTaskId = state.tasks[0]?.id || "";
    }
    renderTaskGrid();
    renderTaskDetail();
    renderGlobalProgress();
    showToast("任务已删除", "ok");
  } catch (error) {
    showToast(`删除失败: ${safeErrorMessage(error)}`, "err");
  }
}

function renderTaskGrid() {
  if (state.tasks.length === 0) {
    els.taskGrid.innerHTML = '<div class="muted-hint">暂无任务，点击“新增任务”开始。</div>';
    return;
  }
  els.taskGrid.innerHTML = state.tasks
    .map((task) => {
      const selected = task.id === state.activeTaskId ? "selected" : "";
      const latest = getLatestRun(task);
      const statusInfo = formatRunStatus(latest);
      const percent = computeRunPercent(latest);
      const profile = state.profiles.find((p) => p.id === task.profile_id);
      const profileLabel = task.profile_missing
        ? "配置缺失"
        : profile
          ? profile.name
          : task.profile_id || "未选配置";
      const fileCtx = resolveTaskFileContext(task);
      const fileLabel = fileCtx
        ? `${fileCtx.fileName}${fileCtx.selectedColumnIndex === null ? " (未选列)" : ""}`
        : task.file_name
          ? `${task.file_name} (需重新导入)`
          : "未绑定文件";

      const statsText = latest
        ? `查询键 ${latest.done_keys || 0}/${latest.total_keys || 0} · 结果行 ${latest.result_rows_count || 0}`
        : "尚未运行";

      const primaryBtn = buildTilePrimaryButton(task, latest);

      return `
        <article class="task-tile ${selected}" data-task-id="${escapeAttr(task.id)}">
          <div class="task-tile-head">
            <span class="task-tile-title">${escapeHtml(task.name)}</span>
            <span class="badge ${statusInfo.cls}" data-tile-badge="${escapeAttr(task.id)}">${escapeHtml(statusInfo.label)}</span>
          </div>
          <div class="task-tile-meta">
            <span>配置: ${escapeHtml(profileLabel)}</span>
            <span>文件: ${escapeHtml(fileLabel)}</span>
          </div>
          <progress max="100" value="${percent}" data-tile-progress="${escapeAttr(task.id)}"></progress>
          <div class="task-tile-stats" data-tile-stats="${escapeAttr(task.id)}">${escapeHtml(statsText)}</div>
          <div class="task-tile-actions">${primaryBtn}</div>
        </article>
      `;
    })
    .join("");
}

function buildTilePrimaryButton(task, latest) {
  if (latest && latest.status === "running") {
    return `<button type="button" data-tile-act="pause" data-task-id="${escapeAttr(task.id)}" data-run-id="${escapeAttr(latest.run_id)}">暂停</button>`;
  }
  if (latest && latest.status === "paused") {
    const disabled = task.profile_missing ? "disabled" : "";
    return `
      <button type="button" class="btn-primary" data-tile-act="resume" data-task-id="${escapeAttr(task.id)}" data-run-id="${escapeAttr(latest.run_id)}" ${disabled}>继续运行</button>
      <button type="button" data-tile-act="run" data-task-id="${escapeAttr(task.id)}" ${disabled}>新建运行</button>
    `;
  }
  const disabled = task.profile_missing ? "disabled" : "";
  return `<button type="button" class="btn-primary" data-tile-act="run" data-task-id="${escapeAttr(task.id)}" ${disabled}>运行</button>`;
}

function renderTaskDetail() {
  const task = getActiveTask();
  if (!task) {
    els.taskDetailPanel.classList.add("hidden");
    return;
  }
  els.taskDetailPanel.classList.remove("hidden");
  els.detailTaskTitle.textContent = task.name || "任务详情";
  els.detailProfileWarning.classList.toggle("hidden", !task.profile_missing);
  els.detailRunBtn.disabled = Boolean(task.profile_missing);

  // Fill profile select
  const profOpts = state.profiles
    .map((p) => `<option value="${escapeAttr(p.id)}">${escapeHtml(p.name)} (${escapeHtml(p.dbType)})</option>`)
    .join("");
  const missingOpt = task.profile_missing
    ? `<option value="${escapeAttr(task.profile_id)}">[缺失] ${escapeHtml(task.profile_id)}</option>`
    : "";
  els.detailProfileId.innerHTML = (missingOpt + profOpts) || '<option value="">无可用配置</option>';

  // Fill file select
  const fileOpts = state.fileContexts
    .map((f) => `<option value="${escapeAttr(f.id)}">${escapeHtml(f.fileName)}</option>`)
    .join("");
  els.detailFileId.innerHTML = `<option value="">请选择导入文件</option>${fileOpts}`;

  els.detailName.value = task.name || "";
  els.detailProfileId.value = task.profile_id || "";
  const matchedFile = resolveTaskFileContext(task);
  els.detailFileId.value = matchedFile ? matchedFile.id : "";
  els.detailBatchSize.value = String(task.batch_size || 3000);
  els.detailConcurrency.value = String(task.concurrency || 4);
  els.detailMaxRetries.value = String(task.max_retries ?? 0);
  els.detailExportType.value = task.export_type || "csv";
  els.detailCsvEncoding.value = task.csv_encoding || "auto";
  els.detailXlsxSheetRows.value = String(task.xlsx_sheet_rows || 1000000);
  els.detailSql.value = task.sql || "";

  renderTaskRunsList(task);
}

function renderTaskRunsList(task) {
  // TODO: [#待做task] 历史运行记录报错折叠 + 右上角操作按钮布局思路：
  // 1. 拆分结构：把当前 .run-row 改成「顶部一行（左边 run-row-title，右边 run-row-actions）」+「底部统计/报错区」，确保无论报错多长，“继续”按钮和折叠按钮都固定在卡片右上角相邻位置。
  // 2. 报错折叠：不再把很长的 pause_reason 直接拼进 .run-row-meta；当 run.pause_reason 存在（尤其超长/含多行 SQL 报错）时，在 .run-row-actions 里“继续”按钮旁边增加一个「展开报错 / 收起报错」按钮（如 data-run-act="toggle-reason"）。
  // 3. 折叠交互：默认折叠（仅展示简短摘要或首行提示），根据 state.expandedRunReasons.has(run.run_id) 决定是否渲染完整报错块（记得继续用 escapeHtml 防止 XSS）。
  // TODO: [#待做task] 运行记录删除与清理入口：
  // - 在非 running 状态的 run-row 右上角增加「删除」按钮（data-run-act="delete-run"），以及在历史记录区或顶部磁盘占用徽章旁增加「清理缓存/孤儿目录」按钮。
  const runs = task?.runs || [];
  if (runs.length === 0) {
    els.taskRunsList.innerHTML = '<div class="muted-hint">暂无历史运行记录，点击“运行”或“新建运行”开始。</div>';
    return;
  }

  els.taskRunsList.innerHTML = runs
    .map((run) => {
      const st = formatRunStatus(run);
      const snap = run.snapshot || {};
      const elapsed = computeRunElapsedMs(run);
      const eta = run.status === "running"
        ? formatEta(elapsed, run.done_keys || 0, run.total_keys || 0)
        : "--";
      const sizeStr = run.result_size_bytes ? ` · 大小 ${formatBytes(run.result_size_bytes)}` : "";
      const pauseNote = run.pause_reason ? ` · 原因: ${run.pause_reason}` : "";

      let actions = "";
      if (run.status === "running") {
        actions = `<button type="button" data-run-act="pause" data-run-id="${escapeAttr(run.run_id)}">暂停</button>`;
      } else if (run.status === "paused") {
        const disabled = task.profile_missing ? "disabled" : "";
        actions = `<button type="button" class="btn-primary" data-run-act="resume" data-run-id="${escapeAttr(run.run_id)}" ${disabled}>继续</button>`;
      } else if (run.status === "completed") {
        actions = `
          <button type="button" data-run-act="export-csv" data-run-id="${escapeAttr(run.run_id)}">导出 CSV</button>
          <button type="button" data-run-act="export-xlsx" data-run-id="${escapeAttr(run.run_id)}">导出 XLSX</button>
        `;
      }

      return `
        <div class="run-row">
          <div class="run-row-main">
            <div class="run-row-title">
              <strong>${escapeHtml(run.run_id)}</strong>
              <span class="badge ${st.cls}">${escapeHtml(st.label)}</span>
              <span class="muted-hint">批大小 ${snap.batch_size || "-"} · 并发 ${snap.concurrency || "-"} · 重试 ${snap.max_retries ?? 0}</span>
            </div>
            <div class="run-row-meta">
              查询键 ${run.done_keys || 0}/${run.total_keys || 0} · 批次 ${run.done_batches || 0}/${run.total_batches || 0} · 结果行 ${run.result_rows_count || 0} · 耗时 ${formatDuration(elapsed)} · ETA ${eta}${escapeHtml(sizeStr)}${escapeHtml(pauseNote)}
            </div>
          </div>
          <div class="run-row-actions">${actions}</div>
        </div>
      `;
    })
    .join("");
}

function onDetailFieldChange() {
  const task = getActiveTask();
  if (!task) return;

  const selectedFile = state.fileContexts.find((f) => f.id === els.detailFileId.value) || null;
  task.name = els.detailName.value;
  task.profile_id = els.detailProfileId.value;
  task.profile_missing = Boolean(task.profile_id) && !state.profiles.some((p) => p.id === task.profile_id);
  if (selectedFile) {
    task.localFileId = selectedFile.id;
    task.file_name = selectedFile.fileName;
  }
  task.batch_size = clampInt(els.detailBatchSize.value, 1, 100000, 3000);
  task.concurrency = clampInt(els.detailConcurrency.value, 1, 64, 4);
  task.max_retries = clampInt(els.detailMaxRetries.value, 0, 20, 0);
  task.export_type = els.detailExportType.value === "xlsx" ? "xlsx" : "csv";
  task.csv_encoding = els.detailCsvEncoding.value || "auto";
  task.xlsx_sheet_rows = clampInt(els.detailXlsxSheetRows.value, 1, EXCEL_MAX_DATA_ROWS, 1000000);
  task.sql = els.detailSql.value;

  els.detailTaskTitle.textContent = task.name || "任务详情";
  els.detailProfileWarning.classList.toggle("hidden", !task.profile_missing);
  els.detailRunBtn.disabled = Boolean(task.profile_missing);

  // 局部更新对应格子标题，不重建详情表单
  const tileTitle = els.taskGrid.querySelector(`.task-tile[data-task-id="${CSS.escape(task.id)}"] .task-tile-title`);
  if (tileTitle) tileTitle.textContent = task.name || "未命名任务";

  els.detailSaveHint.textContent = "保存中...";
  clearTimeout(state.saveTimers.get(task.id));
  const timer = setTimeout(async () => {
    try {
      await apiRequest(`/api/tasks/${encodeURIComponent(task.id)}`, {
        method: "PUT",
        body: JSON.stringify({
          name: task.name,
          profile_id: task.profile_id,
          file_name: task.file_name,
          sql: task.sql,
          batch_size: task.batch_size,
          concurrency: task.concurrency,
          max_retries: task.max_retries,
          export_type: task.export_type,
          csv_encoding: task.csv_encoding,
          xlsx_sheet_rows: task.xlsx_sheet_rows
        })
      });
      els.detailSaveHint.textContent = "已保存";
      renderTaskGrid();
    } catch (error) {
      els.detailSaveHint.textContent = `保存失败: ${safeErrorMessage(error)}`;
    }
  }, 300);
  state.saveTimers.set(task.id, timer);
}

async function onTaskGridClick(event) {
  const actBtn = event.target.closest("button[data-tile-act]");
  if (actBtn) {
    event.stopPropagation();
    const act = actBtn.dataset.tileAct;
    const taskId = actBtn.dataset.taskId;
    const runId = actBtn.dataset.runId;
    if (act === "run") await startNewRun(taskId);
    else if (act === "pause") await pauseRun(taskId, runId);
    else if (act === "resume") await resumeRun(taskId, runId);
    return;
  }

  const tile = event.target.closest(".task-tile[data-task-id]");
  if (!tile) return;
  state.activeTaskId = tile.dataset.taskId || "";
  renderTaskGrid();
  renderTaskDetail();
}

async function onRunsListClick(event) {
  // TODO: [#待做task] 补充折叠按钮点击分支：当 act === "toggle-reason" 时切换 state.expandedRunReasons 中的 runId，并重新调用 renderTaskRunsList(task)
  // TODO: [#待做task] 补充删除运行记录分支：当 act === "delete-run" 时弹出确认后调用 DELETE /api/tasks/{task_id}/runs/{run_id}，并刷新任务列表与右上角 diskUsageBadge
  const btn = event.target.closest("button[data-run-act]");
  if (!btn) return;
  const task = getActiveTask();
  if (!task) return;
  const runId = btn.dataset.runId;
  const act = btn.dataset.runAct;
  if (act === "pause") await pauseRun(task.id, runId);
  else if (act === "resume") await resumeRun(task.id, runId);
  else if (act === "export-csv") exportRun(task.id, runId, "csv", task.csv_encoding || "auto");
  else if (act === "export-xlsx") exportRun(task.id, runId, "xlsx", task.csv_encoding || "auto");
}

async function runAllTasksInParallel() {
  if (state.tasks.length === 0) {
    showToast("请先新增任务", "warn");
    return;
  }
  await Promise.allSettled(state.tasks.map((t) => startNewRun(t.id)));
}

async function startNewRun(taskId) {
  const task = state.tasks.find((t) => t.id === taskId);
  if (!task) return;
  if (task.profile_missing || !task.profile_id) {
    showToast(`任务「${task.name}」未绑定有效的数据库配置`, "err");
    return;
  }
  const fileCtx = resolveTaskFileContext(task);
  if (!fileCtx) {
    showToast(`任务「${task.name}」未绑定导入文件（若刷新过页面，请重新导入文件）`, "err");
    return;
  }
  if (fileCtx.selectedColumnIndex === null) {
    showToast(`文件「${fileCtx.fileName}」尚未选择批处理列`, "err");
    return;
  }

  try {
    showToast(`正在从「${fileCtx.fileName}」提取去重查询键...`, "info");
    const keys = await extractDistinctValues(fileCtx, fileCtx.selectedColumnIndex, fileCtx.hasHeader);
    if (keys.length === 0) {
      showToast("选中列没有可用的查询键", "warn");
      return;
    }
    await apiRequest(`/api/tasks/${encodeURIComponent(taskId)}/runs`, {
      method: "POST",
      body: JSON.stringify({ keys })
    });
    await refreshProgress();
    showToast(`任务「${task.name}」已开始运行 (${keys.length} 个查询键)`, "ok");
  } catch (error) {
    showToast(`启动失败: ${safeErrorMessage(error)}`, "err");
  }
}

async function pauseRun(taskId, runId) {
  try {
    await apiRequest(`/api/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/pause`, {
      method: "POST",
      body: "{}"
    });
    await refreshProgress();
    showToast("已请求暂停（等待当前在途批次完成）", "info");
  } catch (error) {
    showToast(`暂停失败: ${safeErrorMessage(error)}`, "err");
  }
}

async function resumeRun(taskId, runId) {
  try {
    await apiRequest(`/api/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/resume`, {
      method: "POST",
      body: "{}"
    });
    await refreshProgress();
    showToast("已继续运行", "ok");
  } catch (error) {
    showToast(`继续失败: ${safeErrorMessage(error)}`, "err");
  }
}

function exportRun(taskId, runId, format, encodingMode) {
  const resolvedEncoding = resolveCsvEncoding(encodingMode);
  const url = `/api/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/export?format=${encodeURIComponent(format)}&encoding=${encodeURIComponent(resolvedEncoding)}`;
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
  showToast(`开始下载 ${format.toUpperCase()} 结果文件`, "ok");
}

// --- Polling & In-place Progress Update (TODO 5: 不重渲染详情表单) ---
function syncPolling() {
  const hasRunning = state.tasks.some((t) => (t.runs || []).some((r) => r.status === "running"));
  if (hasRunning && !state.pollTimer) {
    state.pollTimer = setInterval(refreshProgress, 1000);
  } else if (!hasRunning && state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function refreshProgress() {
  try {
    const localFiles = new Map(state.tasks.map((t) => [t.id, t.localFileId]));
    await fetchTasks();
    state.tasks.forEach((t) => {
      if (localFiles.get(t.id)) t.localFileId = localFiles.get(t.id);
    });
    updateProgressDomInPlace();
    syncPolling();
  } catch (error) {
    console.error("Poll error:", error);
  }
}

function updateProgressDomInPlace() {
  renderGlobalProgress();

  // 仅更新格子卡片的状态、进度条与按钮，不重建详情表单
  state.tasks.forEach((task) => {
    const tile = els.taskGrid.querySelector(`.task-tile[data-task-id="${CSS.escape(task.id)}"]`);
    if (!tile) {
      renderTaskGrid();
      return;
    }
    const latest = getLatestRun(task);
    const st = formatRunStatus(latest);
    const badge = tile.querySelector(`[data-tile-badge="${CSS.escape(task.id)}"]`);
    if (badge) {
      badge.textContent = st.label;
      badge.className = `badge ${st.cls}`;
    }
    const bar = tile.querySelector(`[data-tile-progress="${CSS.escape(task.id)}"]`);
    if (bar) bar.value = computeRunPercent(latest);
    const stats = tile.querySelector(`[data-tile-stats="${CSS.escape(task.id)}"]`);
    if (stats) {
      stats.textContent = latest
        ? `查询键 ${latest.done_keys || 0}/${latest.total_keys || 0} · 结果行 ${latest.result_rows_count || 0}`
        : "尚未运行";
    }
    const actions = tile.querySelector(".task-tile-actions");
    if (actions) actions.innerHTML = buildTilePrimaryButton(task, latest);
  });

  const activeTask = getActiveTask();
  if (activeTask) {
    renderTaskRunsList(activeTask);
  }
}

function renderGlobalProgress() {
  const latestRuns = state.tasks.map(getLatestRun).filter(Boolean);
  if (latestRuns.length === 0) {
    els.globalProgressBar.value = 0;
    els.globalProgressText.textContent = "0%";
    els.globalProgressMeta.textContent = "等待任务启动";
    return;
  }

  const totalKeys = latestRuns.reduce((s, r) => s + (r.total_keys || 0), 0);
  const doneKeys = latestRuns.reduce((s, r) => s + (r.done_keys || 0), 0);
  const totalBatches = latestRuns.reduce((s, r) => s + (r.total_batches || 0), 0);
  const doneBatches = latestRuns.reduce((s, r) => s + (r.done_batches || 0), 0);
  const resultRows = latestRuns.reduce((s, r) => s + (r.result_rows_count || 0), 0);
  const runningCount = latestRuns.filter((r) => r.status === "running").length;

  const percent = totalKeys > 0 ? Math.round((doneKeys / totalKeys) * 100) : 0;
  els.globalProgressBar.value = Math.min(100, Math.max(0, percent));
  els.globalProgressText.textContent = `${percent}%`;
  els.globalProgressMeta.textContent =
    `运行中: ${runningCount} | 批次: ${doneBatches}/${totalBatches} | 查询键: ${doneKeys}/${totalKeys} | 结果行: ${resultRows}`;
}

// --- File Import & DuckDB-WASM ---
async function importDataFile(file) {
  const name = file.name.toLowerCase();
  const isCsv = name.endsWith(".csv");
  const isExcel = name.endsWith(".xlsx") || name.endsWith(".xls");
  if (!(isCsv || isExcel)) {
    alert("仅支持 .csv / .xlsx / .xls");
    return;
  }

  try {
    let sheets = [];
    const fileToken = generateId().replace(/-/g, "").slice(0, 8);
    if (isCsv) {
      const baseName = file.name.replace(/\.[^./\\]+$/, "");
      const viewName = normalizeViewName(`${baseName}_${fileToken}`);
      const virtualFileName = `${viewName}.csv`;
      const csvBytes = new Uint8Array(await file.arrayBuffer());
      const analyzed = await analyzeCsvWithDuckDB(virtualFileName, csvBytes.slice(), 11);
      sheets = [
        {
          name: "Sheet1",
          viewName,
          rowCount: analyzed.rowCount,
          previewRows: analyzed.previewRows,
          csvBytes
        }
      ];
    } else {
      await ensureXLSX();
      const buffer = await file.arrayBuffer();
      const workbook = XLSX.read(buffer, { type: "array" });
      sheets = workbook.SheetNames.flatMap((sheetName, idx) => {
        const sheet = workbook?.Sheets?.[sheetName];
        if (!sheet) return [];
        const ref = sheet["!ref"] || "A1:A1";
        const range = XLSX.utils.decode_range(ref);
        const rowCount = range.e.r - range.s.r + 1;
        const csvText = XLSX.utils.sheet_to_csv(sheet, { FS: ",", RS: "\n" });
        const previewRows = parseCsvPreview(csvText, 11);
        return [{
          name: sheetName,
          viewName: normalizeViewName(`${sheetName}_${fileToken}_${idx}`),
          rowCount,
          csvText,
          previewRows
        }];
      });
      if (!sheets.length) throw new Error("Excel 中没有可读取的工作表");
    }

    const totalRows = sheets.reduce((sum, s) => sum + s.rowCount, 0);
    const fileContext = {
      id: generateId(),
      fileName: file.name,
      sheets,
      totalRows,
      isLarge: totalRows > LARGE_ROW_THRESHOLD,
      selectedColumnIndex: null,
      hasHeader: true,
      activeSheetIndex: 0
    };
    state.fileContexts.push(fileContext);
    setActiveFile(fileContext.id);

    // 若当前选中任务尚未绑定文件，自动关联
    const activeTask = getActiveTask();
    if (activeTask && !activeTask.file_name) {
      activeTask.localFileId = fileContext.id;
      activeTask.file_name = fileContext.fileName;
      renderTaskDetail();
      onDetailFieldChange();
    }
    renderTaskGrid();
  } catch (error) {
    console.error(error);
    alert(`文件读取失败: ${safeErrorMessage(error)}`);
  }
}

async function analyzeCsvWithDuckDB(fileName, csvBytes, rowLimit = 11) {
  const db = await createDuckDBInstance();
  const conn = await db.connect();
  try {
    await registerCsvInput(db, fileName, { csvBytes });
    const escapedFile = sqlQuote(fileName);
    const previewTable = await conn.query(
      `SELECT * FROM read_csv_auto('${escapedFile}', header=false, all_varchar=true) LIMIT ${Math.max(1, rowLimit)}`
    );
    const countTable = await conn.query(
      `SELECT COUNT(*) AS cnt FROM read_csv_auto('${escapedFile}', header=false, all_varchar=true)`
    );
    const previewRows = arrowTableToRows(previewTable);
    const countRows = arrowTableToObjects(countTable);
    const rowCount = Number(countRows[0]?.cnt ?? 0) || 0;
    return { previewRows, rowCount };
  } finally {
    try { await conn.close(); } catch (_) {}
    try { await db.terminate(); } catch (_) {}
  }
}

async function extractDistinctValues(fileCtx, colIndex, hasHeader) {
  const db = await createDuckDBInstance();
  const conn = await db.connect();
  const values = new Set();
  try {
    for (const sheet of fileCtx.sheets) {
      const fileName = `${sheet.viewName}.csv`;
      await registerCsvInput(db, fileName, sheet);
      const headerFlag = hasHeader ? "true" : "false";
      const escapedFile = sqlQuote(fileName);
      const schemaTable = await conn.query(
        `SELECT * FROM read_csv_auto('${escapedFile}', header=${headerFlag}, all_varchar=true) LIMIT 0`
      );
      const schemaNames = schemaTable.schema.fields.map((f) => f.name);
      const colName = schemaNames[colIndex];
      if (!colName) continue;
      const escapedCol = quoteIdentifier(colName);
      const table = await conn.query(
        `SELECT DISTINCT ${escapedCol} AS val
         FROM read_csv_auto('${escapedFile}', header=${headerFlag}, all_varchar=true)
         WHERE ${escapedCol} IS NOT NULL AND TRIM(CAST(${escapedCol} AS VARCHAR)) <> ''`
      );
      arrowTableToObjects(table).forEach((row) => {
        const v = String(row.val ?? "").trim();
        if (v) values.add(v);
      });
    }
    return Array.from(values);
  } finally {
    try { await conn.close(); } catch (_) {}
    try { await db.terminate(); } catch (_) {}
  }
}

function parseCsvPreview(csvText, rowLimit = 11) {
  const rows = [];
  let row = [];
  let field = "";
  let inQuotes = false;
  for (let i = 0; i < csvText.length; i += 1) {
    const ch = csvText[i];
    if (ch === '"') {
      if (inQuotes && csvText[i + 1] === '"') {
        field += '"';
        i += 1;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (!inQuotes && ch === ",") {
      row.push(field);
      field = "";
    } else if (!inQuotes && (ch === "\n" || ch === "\r")) {
      if (ch === "\r" && csvText[i + 1] === "\n") i += 1;
      row.push(field);
      rows.push(row);
      if (rows.length >= rowLimit) return rows;
      row = [];
      field = "";
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

function getActiveFileContext() {
  return state.fileContexts.find((f) => f.id === state.activeFileId) || null;
}

function setActiveFile(fileId) {
  state.activeFileId = fileId;
  renderImportedFiles();
  renderSheetPreview();
}

function renderImportedFiles() {
  if (state.fileContexts.length === 0) {
    els.importedFilesList.innerHTML = '<div class="imported-file">暂无导入文件</div>';
    return;
  }
  els.importedFilesList.innerHTML = state.fileContexts
    .map((file) => {
      const active = file.id === state.activeFileId ? "active" : "";
      const colText = file.selectedColumnIndex === null ? "未选列" : `第 ${file.selectedColumnIndex + 1} 列`;
      return `<div class="imported-file ${active}" data-file-id="${escapeAttr(file.id)}">
        <div class="imported-file-head">
          <div>${escapeHtml(file.fileName)}</div>
          <button type="button" class="file-del-btn" data-file-del-id="${escapeAttr(file.id)}">删除</button>
        </div>
        <div>列: ${colText} · ${file.totalRows} 行</div>
      </div>`;
    })
    .join("");
}

function removeImportedFile(fileId) {
  const target = state.fileContexts.find((f) => f.id === fileId);
  if (!target) return;
  state.fileContexts = state.fileContexts.filter((f) => f.id !== fileId);
  if (state.activeFileId === fileId) {
    state.activeFileId = state.fileContexts[0]?.id || "";
  }
  renderImportedFiles();
  renderSheetPreview();
  renderTaskGrid();
  renderTaskDetail();
}

function renderSheetPreview() {
  const fileCtx = getActiveFileContext();
  if (!fileCtx) {
    els.fileMeta.textContent = "未导入文件";
    els.sheetSelect.innerHTML = "";
    els.previewTable.innerHTML = "";
    els.selectedColumnMeta.textContent = "未选择列";
    return;
  }
  document.querySelectorAll("input[name='hasHeader']").forEach((input) => {
    input.checked = input.value === String(fileCtx.hasHeader);
  });
  els.fileMeta.textContent = `${fileCtx.fileName} | Sheet: ${fileCtx.sheets.length} | 总行数: ${fileCtx.totalRows}`;
  els.sheetSelect.innerHTML = fileCtx.sheets
    .map((s, idx) => `<option value="${idx}">${escapeHtml(s.name)} (${s.rowCount} 行)</option>`)
    .join("");
  els.sheetSelect.value = String(fileCtx.activeSheetIndex || 0);

  const sheet = fileCtx.sheets[fileCtx.activeSheetIndex || 0] || fileCtx.sheets[0];
  if (!sheet) return;
  const rows = sheet.previewRows || [];
  const headerRow = rows[0] || [];
  const bodyRows = fileCtx.hasHeader ? rows.slice(1, 11) : rows.slice(0, 10);
  const colCount = Math.max(headerRow.length, ...bodyRows.map((r) => r.length), 1);

  const headers = Array.from({ length: colCount }, (_, i) =>
    fileCtx.hasHeader ? String(headerRow[i] ?? `col_${i + 1}`) : `col_${i + 1}`
  );
  const headerHtml = headers
    .map((name, idx) => {
      const selected = idx === fileCtx.selectedColumnIndex ? "selected" : "";
      return `<th data-col-index="${idx}" class="${selected}" title="点击选择批处理列">${escapeHtml(name)}</th>`;
    })
    .join("");
  const bodyHtml = bodyRows
    .map((r) => `<tr>${Array.from({ length: colCount }, (_, i) => `<td>${escapeHtml(String(r[i] ?? ""))}</td>`).join("")}</tr>`)
    .join("");

  els.previewTable.innerHTML = `<thead><tr>${headerHtml}</tr></thead><tbody>${bodyHtml || `<tr><td colspan="${colCount}">暂无数据</td></tr>`}</tbody>`;
  els.selectedColumnMeta.textContent =
    fileCtx.selectedColumnIndex === null ? "未选择列" : `已选择第 ${fileCtx.selectedColumnIndex + 1} 列`;
}

// --- DuckDB & Utils ---
async function createDuckDBInstance() {
  await ensureDuckDB();
  const bundles = duckdb.getJsDelivrBundles();
  const bundle = await duckdb.selectBundle(bundles);
  let worker;
  try {
    worker = new Worker(bundle.mainWorker);
  } catch (_) {
    const blob = new Blob([`importScripts("${bundle.mainWorker}");`], { type: "text/javascript" });
    worker = new Worker(URL.createObjectURL(blob));
  }
  const instance = new duckdb.AsyncDuckDB(new duckdb.ConsoleLogger(), worker);
  await instance.instantiate(bundle.mainModule, bundle.pthreadWorker);
  return instance;
}

async function registerCsvInput(db, fileName, sheet) {
  if (sheet?.csvBytes instanceof Uint8Array) {
    await db.registerFileBuffer(fileName, sheet.csvBytes.slice());
    return;
  }
  await db.registerFileText(fileName, String(sheet?.csvText ?? ""));
}

function arrowTableToObjects(table) {
  return table.toArray().map((row) => {
    if (row && typeof row.toJSON === "function") return row.toJSON();
    if (row && typeof row === "object") return { ...row };
    return { value: row };
  });
}

function arrowTableToRows(table) {
  const fields = Array.isArray(table?.schema?.fields) ? table.schema.fields : [];
  return arrowTableToObjects(table).map((obj) => fields.map((f) => String(obj?.[f.name] ?? "")));
}

async function ensureXLSX() {
  if (!XLSX) XLSX = await import(XLSX_CDN);
  return XLSX;
}

async function ensureDuckDB() {
  if (!duckdb) duckdb = await import(DUCKDB_CDN);
  return duckdb;
}

function formatRunStatus(run) {
  if (!run) return { label: "待运行", cls: "neutral" };
  if (run.status === "running") return { label: "运行中", cls: "running" };
  if (run.status === "paused") return { label: "已暂停", cls: "warn" };
  if (run.status === "completed") return { label: "已完成", cls: "ok" };
  return { label: run.status || "未知", cls: "neutral" };
}

function computeRunPercent(run) {
  if (!run || !run.total_keys) return 0;
  return Math.min(100, Math.round(((run.done_keys || 0) / run.total_keys) * 100));
}

function computeRunElapsedMs(run) {
  if (!run) return 0;
  const base = Number(run.elapsed_ms || 0);
  if (run.status === "running" && run.started_at) {
    return base + Math.max(0, Date.now() - Number(run.started_at));
  }
  return base;
}

function formatDuration(ms) {
  const totalSeconds = Math.max(0, Math.floor((ms || 0) / 1000));
  const h = Math.floor(totalSeconds / 3600);
  const m = Math.floor((totalSeconds % 3600) / 60);
  const s = totalSeconds % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatEta(elapsedMs, doneKeys, totalKeys) {
  if (!totalKeys || doneKeys <= 0 || doneKeys >= totalKeys) return "--";
  const speed = doneKeys / Math.max(1, elapsedMs / 1000);
  if (!speed || !Number.isFinite(speed)) return "--";
  return formatDuration(((totalKeys - doneKeys) / speed) * 1000);
}

function formatBytes(bytes) {
  const num = Number(bytes || 0);
  if (num < 1024) return `${num} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
  if (num < 1024 * 1024 * 1024) return `${(num / (1024 * 1024)).toFixed(1)} MB`;
  return `${(num / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

function resolveCsvEncoding(mode) {
  if (mode === "utf8" || mode === "utf8bom") return mode;
  const platform = String(navigator.platform || "").toLowerCase();
  const ua = String(navigator.userAgent || "").toLowerCase();
  return platform.includes("mac") || /iphone|ipad|ipod/.test(ua) ? "utf8" : "utf8bom";
}

function normalizeViewName(name) {
  return name.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "") || "sheet";
}

function clampInt(val, min, max, fallback) {
  const n = Number.parseInt(val, 10);
  if (Number.isNaN(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

function quoteIdentifier(id) {
  return `"${String(id).replaceAll('"', '""')}"`;
}

function sqlQuote(v) {
  return String(v).replaceAll("'", "''");
}

function generateId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `id_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function safeErrorMessage(error, fallback = "未知错误") {
  const msg = error?.message;
  if (typeof msg === "string" && msg.trim()) return msg.trim();
  const raw = String(error ?? "").trim();
  return raw && raw !== "[object Object]" ? raw : fallback;
}

function showToast(message, type = "info", duration = 2600) {
  const text = String(message || "").trim();
  if (!text) return;
  let container = document.getElementById("toastContainer");
  if (!container) {
    container = document.createElement("div");
    container.id = "toastContainer";
    container.className = "toast-container";
    document.body.appendChild(container);
  }
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.textContent = text;
  container.appendChild(toast);
  requestAnimationFrame(() => toast.classList.add("show"));
  setTimeout(() => {
    toast.classList.remove("show");
    setTimeout(() => toast.remove(), 220);
  }, Math.max(800, Number(duration) || 2600));
}

function escapeHtml(input) {
  return String(input ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function escapeAttr(input) {
  return escapeHtml(input).replaceAll("\n", " ");
}
