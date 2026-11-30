# sql-batcher（SQL 批查工作台）

## 项目说明
本项目采用“Python 本地服务同源托管 + 浏览器工作台”的方式运行：

- 后端服务与静态托管：`src/bridge_server.py`（监听 `http://127.0.0.1:8765/`，无 CORS 暴露，启动后自动打开浏览器）
- 连接配置：`profiles.yaml`（参考 `profiles.example.yaml` 创建，已加入 `.gitignore`）
- 持久化数据：`data/`（`tasks.json`、`settings.json` 与 `results/<task_id>/<run_id>/`）
- 前端页面：`frontend/index.html`、`frontend/styles.css`、`frontend/app.js`

## 当前功能
1. 只读数据库配置（后端 YAML 管理）
- 所有连接信息（含密码）存放在 `profiles.yaml`
- 页面只读展示配置概况（不含密码），支持单个测试与“重新加载配置并测试”
- 提供双向转换脚本 `tools/profiles_convert.py`（YAML 导出为 JSON / JSON 导入转为 YAML）

2. 多文件导入与列选择
- 支持连续导入多个 `.csv/.xlsx/.xls`
- 浏览器端通过 DuckDB-WASM 提取去重**查询键**后提交给后端执行
- 每个文件独立保存是否包含标题行、批处理列索引与预览 sheet

3. 并发执行、暂停与断点续传
- 后端线程池驱动执行，支持任务级并发数（默认 4）与全局并发上限（默认 16）
- 支持运行中**暂停**与**继续**（服务重启后未完成的运行自动置为已暂停）
- 支持按任务配置**失败批次重试次数**（默认 0 次；用完重试仍失败时自动暂停，继续时优先重跑失败批次）

4. 历史运行与导出
- 每次运行独立保存为 `keys.csv` + 分片 CSV，历史运行可在任务详情中查看并单独导出
- 仅**已完成**的运行支持导出：首次导出时合并分片为 `result.csv` 并校验行数，校验通过后删除分片
- 支持 CSV（自动 / UTF-8 / UTF-8 BOM）与 XLSX（按需流式生成，支持设置每 Sheet 行数 `1 ~ 1048575`，默认 `1000000`，超出自动拆分多 Sheet）

## 快速开始

### 前置要求
- Git
- Python 3.9+（推荐使用 [uv](https://docs.astral.sh/uv/) 管理虚拟环境与依赖）

如果本机尚未安装 `uv`，可执行以下命令安装（安装后重启终端生效）：
- macOS / Linux：
  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  # 或使用 Homebrew：brew install uv
  ```
- Windows (PowerShell)：
  ```powershell
  powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
  ```

### 1. 克隆仓库并进入目录
HTTPS 方式（推荐，无需配置 SSH 密钥）：
```bash
git clone https://github.com/1Sagiri1/sql-batcher.git
cd sql-batcher
```
或使用 SSH 方式：
```bash
git clone git@github.com:1Sagiri1/sql-batcher.git
cd sql-batcher
```

### 2. 创建虚拟环境并安装依赖
方式 A：使用 `uv`（推荐，macOS / Windows 通用）
```bash
uv venv
uv pip install -r requirements.txt
```

方式 B：使用 Python 自带 `venv` + `pip`
- macOS / Linux：
  ```bash
  python3 -m venv .venv
  source .venv/bin/activate
  pip install -r requirements.txt
  ```
- Windows (PowerShell)：
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\Activate.ps1
  pip install -r requirements.txt
  ```

### 3. 准备连接配置
从模板复制一份 `profiles.yaml`（该文件已在 `.gitignore` 中，不会被提交到 Git）：
- macOS / Linux：
  ```bash
  cp profiles.example.yaml profiles.yaml
  ```
- Windows (PowerShell)：
  ```powershell
  Copy-Item profiles.example.yaml profiles.yaml
  ```

编辑 `profiles.yaml` 填入真实数据库连接信息（密码建议使用单引号 `'...'` 包裹，避免特殊字符被 YAML 误解析）。

如果已有旧版导出的 JSON 配置，可直接转换：
```bash
uv run python tools/profiles_convert.py import-json --json your_profiles.json --out profiles.yaml
```

### 4. 启动应用（macOS / Windows 通用）
```bash
uv run python src/bridge_server.py
```
（若使用标准 `venv`，在激活虚拟环境后运行 `python src/bridge_server.py`。）

启动后会自动打开默认浏览器访问 `http://127.0.0.1:8765/`，在终端按 `Ctrl+C` 停止服务。
- 不自动打开浏览器：`uv run python src/bridge_server.py --no-browser`
- 指定其他端口：`uv run python src/bridge_server.py --port 9000`
