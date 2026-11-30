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
1. 安装依赖
```bash
uv pip install -r requirements.txt
```

2. 准备连接配置
```bash
cp profiles.example.yaml profiles.yaml
# 编辑 profiles.yaml 填入真实数据库连接信息
```
如果已有旧版导出的 JSON 配置，可直接转换：
```bash
python tools/profiles_convert.py import-json --json your_profiles.json --out profiles.yaml
```

3. 启动应用（macOS / Windows 通用）
```bash
uv run python src/bridge_server.py
```
（或激活虚拟环境后运行 `python src/bridge_server.py`；服务会自动打开默认浏览器访问 `http://127.0.0.1:8765/`，按 `Ctrl+C` 停止。如需不自动弹窗，可附加 `--no-browser`，修改端口可加 `--port 9000`。）

## 设计文档
- 领域术语表：[GLOSSARY.md](file:///Users/sagiri/Project/batch_query_tool/GLOSSARY.md)
- 架构决策记录：`docs/adr/`
