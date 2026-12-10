# GEO 视频分析（短视频脚本生成系统）

面向短视频 **GEO（Generative Engine Optimization，生成式引擎优化）** 的规则解析与口播脚本生成系统。基于 **FastAPI + Uvicorn** 异步高并发后端与原生前端构建，支持多格式产品资料与 GEO 规则文档解析、多模型优先级降级路由、多人在线任务隔离、MySQL 持久化存储与 Word（`.docx`）一键导出。

---

## 核心特性

- **多格式文档与分级 PDF 解析**：支持 `.txt` / `.md` / `.csv` / `.json` / `.pdf` / `.docx`。简单文本与表格 PDF 通过 `PyMuPDF` / `pypdf` / `pypdfium2` 极速提取并转为结构化 Markdown；扫描件或复杂图文 PDF 自动路由至千问多模态视觉模型（`qwen3-vl-plus`）进行 3 级清晰度递进识别与文字层回填。
- **多模型优先级与自动降级**：按任务类型路由，多模态/视觉任务走千问，纯文本脚本生成优先调用 DeepSeek，异常时自动无缝降级至千问文本模型，保障业务连续性。
- **异步高并发与多人任务隔离**：内置 `LLM_MAX_CONCURRENCY` / `DOC_PARSE_CONCURRENCY` 信号量限流、扩容后的事件循环线程池（`ASYNC_THREAD_POOL_SIZE`）与 Uvicorn 并发保护；前端基于 `sessionStorage` 维护独立 `X-Task-Id`，多人同时在线操作互不串数据，同时支持跨任务共享历史脚本。
- **结构化产出与全链路排障**：固定输出「发布文案与话题 + 纯口播脚本正文」，支持在线编辑覆盖保存与 `.docx` 导出；双文件滚动日志配合 `request_id` 实现报错秒级定位。

---

## 技术栈

| 层级 | 技术选型 |
| --- | --- |
| 前端 | 原生 HTML5 / CSS3 / ES6+（零构建工具，由 FastAPI 直接托管） |
| 后端框架 | Python 3.11+、FastAPI、Uvicorn |
| 文档解析 | PyMuPDF (`pymupdf`)、`pypdf`、`pypdfium2`、`Pillow`、`python-docx` |
| 大模型调用 | `openai` SDK（兼容 DeepSeek / 阿里百炼 DashScope API） |
| 数据存储 | MySQL 8.0+（`pymysql`，支持降级本地 SQLite） |

---

## 项目结构

```text
GEO视频分析/
├── app/                         # 后端核心业务包
│   ├── __init__.py
│   ├── server.py                # FastAPI 应用、lifespan 线程池配置、路由与静态托管
│   ├── script_generator.py      # 脚本异步并发生成、模型降级与 Word (.docx) 导出
│   ├── prompts.py               # 系统提示词与用户提示词拼装规范
│   ├── doc_parser.py            # 多格式文档（txt/md/csv/json/pdf/docx）统一解析入口
│   ├── pdf_parser.py            # 分级 PDF 解析（表格转 Markdown + 视觉模型 3 级兜底）
│   ├── storage.py               # MySQL / SQLite 数据持久化与任务隔离封装
│   ├── runtime.py               # 运行目录初始化、双文件滚动日志、request_id 与并发信号量
│   └── services.py              # 基础服务（健康状态）
├── geo-app/                     # 前端静态页面资源
│   ├── index.html               # 页面骨架
│   ├── style.css                # 样式表
│   └── app.js                   # 交互逻辑、X-Task-Id 管理与接口联调
├── data/                        # 运行期数据目录
├── logs/                        # 运行日志目录（app.log / error.log）
├── config.py                    # .env 加载、并发参数与模型调用链配置
├── main.py                      # 服务启动入口
├── requirements.txt             # Python 依赖清单
├── .env.example                 # 环境变量配置模板（脱敏）
├── .gitignore                   # Git 忽略规则
└── README.md                    # 项目说明文档
```

---

## 快速开始

### 1. 环境准备

- Python `3.11+`（推荐使用 Conda 或虚拟环境）
- MySQL `5.7` / `8.0+`

安装依赖（建议使用清华镜像源加速）：

```bash
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
```

### 2. 配置环境变量

复制模板并填写真实配置（`.env` 已被 `.gitignore` 忽略，请勿提交至仓库）：

```bash
# Linux / macOS
cp .env.example .env

# Windows PowerShell
Copy-Item .env.example .env
```

### 3. 启动服务

服务启动时会自动检测并初始化数据库表结构：

```bash
python main.py
```

启动完成后访问：

- **Web 页面**：`http://<HOST>:<PORT>/`
- **Swagger 接口文档**：`http://<HOST>:<PORT>/docs`

---

## 环境变量说明

完整模板见 [`.env.example`](.env.example)，核心配置如下：

### 1. 服务与高并发配置

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | 监听地址（服务器对外服务请设为 `0.0.0.0`） |
| `PORT` | `8000` | 监听端口（有效范围 `1-65535`） |
| `UI_HIDE_SIDEBAR` | `true` | 为 `true` 时隐藏左侧导航栏，直接展示「脚本生成」主界面 |
| `LLM_MAX_CONCURRENCY` | `20` | 单进程同时调用大模型的最大并发数 |
| `DOC_PARSE_CONCURRENCY` | `8` | 单进程同时解析上传文档的最大并发数 |
| `ASYNC_THREAD_POOL_SIZE` | `40` | 异步默认线程池大小（自动保证 `≥ LLM + DOC + 12`，防止页面读写阻塞） |
| `UVICORN_WORKERS` | `1` | Uvicorn 工作进程数（高并发 Linux 服务器可按需设为 `2~4`） |
| `UVICORN_LIMIT_CONCURRENCY` | `200` | Uvicorn 最大并发连接保护上限 |

### 2. 模型路由优先级

`config.py` 中的 `get_model_chain(task_type)` 统一管理调用链：

| 任务类型 | 路由策略 | 对应环境变量 |
| --- | --- | --- |
| `text`（脚本生成等纯文本任务） | **优先 DeepSeek**，失败自动降级千问文本模型 | `DEEPSEEK_SEARCH_BASE_URL` / `DEEPSEEK_SEARCH_API_KEY` / `DEEPSEEK_MODEL` → `DASHSCOPE_API_BASE` / `DASHSCOPE_API_KEY` / `DASHSCOPE_REVIEW_MODEL` |
| `multimodal`（扫描件 PDF / 图像理解） | 千问视觉多模态模型 | `DASHSCOPE_MODEL`（默认 `qwen3-vl-plus`） |
| `asr`（语音转写） | 千问 ASR 模型 | `DASHSCOPE_ASR_MODEL`（默认 `qwen3-asr-flash`） |

> 未配置任何可用模型密钥时，脚本生成会自动降级为本地模拟模式（`mode: "mock"`），便于前端与链路联调。

### 3. 数据库配置

| 变量名 | 说明 |
| --- | --- |
| `LINGHU_STORE` | 存储后端类型：`mysql`（生产推荐）或 `sqlite` |
| `LINGHU_DB_HOST` / `LINGHU_DB_PORT` | MySQL 主机地址与端口 |
| `LINGHU_DB_USER` / `LINGHU_DB_PASSWORD` | MySQL 账号与密码 |
| `LINGHU_DB_NAME` | 数据库名称（需提前创建，字符集建议 `utf8mb4`） |

---

## 数据库表结构

服务启动时自动执行 `CREATE TABLE IF NOT EXISTS` 创建以下 2 张核心表：

1. **`geo_rule_documents`（规则文档表）**
   - 按 `(task_id, filename)` 唯一隔离，存储当前任务上传并解析后的规则文档完整 Markdown 内容（`markdown_text`）及规则条数（`rule_count`）。
2. **`geo_script_history`（历史脚本表）**
   - 字段：`id`、`task_id`、`request_id`、`duration`、`rule_files_json`、`extra_rules_json`、`reference_filename`（存储合并后的参考资料全文）、`requirements`、`content`（脚本正文，人工编辑保存时原地覆盖）、`created_at`、`updated_at`。

---

## API 接口说明

后端严格遵循精简 RESTful 设计，共暴露 **3 个核心路径**；所有接口均支持通过请求头 `X-Task-Id` 区分用户任务上下文，并在响应头返回 `X-Request-Id`：

| 路径 | 方法 | 说明 |
| --- | --- | --- |
| `/api/bootstrap` | `GET` | 返回服务健康状态、`task_id`、`ui_hide_sidebar` 开关及当前任务已上传的规则文件列表 |
| `/api/rules` | `POST` | `multipart/form-data`（字段 `rules_file`）：解析规则文件并按 `task_id` 持久化 |
| `/api/rules` | `DELETE` | 传 `?name=<文件名>` 删除单个规则文件；不传参数则清空当前任务的全部规则文件 |
| `/api/scripts` | `GET` | 查询历史脚本列表（默认跨任务共享，支持 `?limit=50` 及可选 `?task_id=` 过滤） |
| `/api/scripts` | `POST` | 1. `multipart/form-data`：异步并发生成脚本（字段：`reference_text`、`reference_file`、`requirements`、`duration`、`count`、`rules`）<br>2. `application/json`（`{"action": "export_docx", "text": "...", "title": "..."}`）：导出 Word（`.docx`）文件 |
| `/api/scripts` | `PUT` | `application/json`（`{"id": 1, "text": "..."}`）：覆盖保存人工编辑后的脚本内容 |
| `/api/scripts` | `DELETE` | 传 `?id=<记录ID>` 删除指定历史脚本 |

---

## 日志与数据埋点

### 1. 运行日志与错误排查
- **分层滚动日志**（单文件上限 `5 MB`，最多保留 `7` 份历史归档）：
  - `logs/app.log`：记录 `INFO` 及以上全部 HTTP 访问、文档解析、模型调用耗时与业务事件。
  - `logs/error.log`：仅记录 `ERROR` 及以上异常信息与完整堆栈。
- **全链路 `request_id` 追踪**：
  - 日志格式：`%(asctime)s [%(levelname)s] [req=%(request_id)s] [%(filename)s:%(lineno)d %(funcName)s] %(message)s`
  - 前端报错弹窗会附带 8 位 `request_id`，可在日志中直接定位整条请求链路：

```bash
grep "<request_id>" logs/app.log logs/error.log
```

### 2. 结构化数据埋点（统计分析）
- **独立埋点文件**：`logs/events.jsonl`（每行一条标准 JSON，单文件上限 `10 MB`，保留 `14` 份，与运行日志完全隔离且绝不阻塞主业务）。
- **标准字段**：`ts`（ISO-8601 时间戳）、`event`（事件名）、`request_id`、`task_id`、`status`（`ok` / `invalid` / `error` / `not_found`）、`duration_ms`、`props`（维度指标，不记录密钥与用户原始长文本）。
- **已覆盖核心事件**：
  - `page_bootstrap`：页面/任务初始化与当前规则数
  - `rule_upload` / `rule_delete`：规则文件上传解析耗时、后缀、字节数、条数、删除范围
  - `script_generate`：脚本生成总耗时、模式（`llm`/`mock`）、模型列表、时长、篇数、规则数、输出总字数
  - `llm_call`：单次模型调用提供商、模型名、是否降级（`is_fallback`）、耗时、成功/失败错误类型
  - `script_export_docx` / `script_update` / `script_delete` / `script_history_view`：导出 Word、编辑保存、删除与历史查看
  - `http_unhandled_error`：未捕获服务端异常兜底统计

---

## 生产部署（Linux 参考）

```bash
# 后台常驻启动
nohup python main.py > logs/uvicorn.out 2>&1 < /dev/null &

# 查看运行状态
ps -ef | grep "main.py" | grep -v grep

# 实时查看日志
tail -f logs/app.log
tail -f logs/error.log

# 校验数据库连通性并初始化表结构
python -c "from app.storage import init_db; init_db(); print('DB OK')"
```
