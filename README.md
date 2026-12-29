# GEO 视频分析系统

面向短视频 **GEO（Generative Engine Optimization，生成式引擎优化）** 的一体化内容生产与质检系统，覆盖 **提问词智能推荐与管理、视频样本共性规则分析、规则结构化编译、LLM 脚本生成、脚本诊断、拍摄执行清单、视频成片双轨诊断** 等核心环节。基于 **FastAPI + Uvicorn** 异步高并发后端与原生前端构建，支持多模型优先级路由与熔断降级、JWT 账号体系与 `(user_id, task_id)` 双重数据隔离、MySQL / SQLite 双引擎持久化及 Word（`.docx`）一键导出。

---

## 核心功能

### 0. 提问词智能推荐与管理
- **AI 推荐与两类生成**：用户输入任务信息（任务名称、品类、品牌、产品名称）并选择提问词类型及数量上限（`3 / 5 / 10` 条），由 LLM 生成提问词。是否联网取决于配置和模型能力；未填品牌时按通用型处理，筛选后的有效条数可能少于上限。
- **自由用户意图识别**：由 LLM 根据每条提问词的真实语境自由判断并输出简短中文用户意图标签（不再限制为固定枚举），支持在编辑弹窗中自由修改。
- **同任务重新推荐与全量同步入库**：支持「重新推荐」在同一任务记录上原地替换 AI 推荐词；手动上传与 AI 智能推荐严格互斥，同一页面的同一任务在写入期间不接受重复提交，手动上传（批量输入）、编辑与删除在同步成功后更新清单，并写入 `geo_questions` 单任务记录（`question_text / question_type` 2 列 JSON 列表严格下标一一对应，已移除 `dimension / source` 存储列）。

### 1. 视频样本共性规则分析（后端）
- **按提问词分组归纳**：按照提问词类型（`generic` / `brand`）和自由用户意图分组，避免把不同问题的正样本混在一起。区分每条视频与具体提问词关联的相关、无关及无法判断状态。
- **双轨解析与可追溯证据**：复用现有视频视觉取证、音频转写和时间轴；单视频提取开场、主体结构、核心观点、论证依据、画面/字幕、结尾及动态发现特征。分析结论关联视频证据编号和时间范围，处理不完整取证时不冒充完整成功。
- **共性规则与支持统计**：按独立视频计票，程序校验证据来源和适用时间，计算支持数、反例数、未知数及支持率。至少两条独立视频支持且超过计入未知样本后的半数，才列为候选共性规则；样本不足或无共性时明确返回，不强行生成规则。
- **异步任务、缓存和接口**：提供 Mock 采集及爬虫 Provider 适配入口，使用视频内容哈希及版本化画像缓存复用解析结果，并支持任务进度、历史和最新有效结果查询。当前爬虫接口尚未接入；`source_mode=crawler` 会明确返回 `501 crawler_not_configured`，不会静默使用 Mock。当前只提供后端接口，页面接入与真实业务视频归纳质量仍待验收。

### 2. 多格式文档解析与规则结构化编译
- **多格式解析**：支持 `.txt` / `.md` / `.csv` / `.json` / `.pdf` / `.docx` / `.xlsx` / `.xls`（参考资料额外支持 `.png` / `.jpg` / `.jpeg` / `.webp` / `.bmp` 图片多模态转写）。
- **分层 PDF 解析**：含表格页面经 `PyMuPDF` 按纵坐标还原标题层级、警告引用块与标准 Markdown 表格并自动拼接跨页续表；普通文字页走 `pypdf` / `pypdfium2` 并发快路径；扫描件或复杂图文页自动路由至千问多模态模型（`qwen3-vl-plus`）进行 3 级清晰度递进识别与文字层补漏（内置内存 LRU 缓存与 Singleflight 并发去重）。
- **规则结构化编译**：上传规则文档后经 `rule_compiler` 一次性提取为原子规则清单（带 `data/rule_cache` SHA-256 磁盘缓存、超长文档自动分块并发编译），自动剔除 0 权重避坑项与账号运营侧项，标注优先级（`veto` / `core` / `bonus`）与适用阶段（`both` / `script` / `video`），并校验原文锚定、建议/强制语气与数字门槛保真。

### 3. LLM 脚本生成（创作素材提纯 + 多版并发生成）
- **参考资料预解析与创作素材提纯**：支持长参考资料先脱敏、再提纯（`reference_compiler` v3 带 `data/reference_cache` SHA-256 缓存、Singleflight 去重与上传期后台预热），保留完整核心卖点、参数、使用体验与直接背书，精准区分互斥冲突与可共存数据，并自动隔离受限宣传案例。
- **多框架与多版并发**：内置 5 套短视频 GEO 脚本框架（横评推荐型、单品定位测评型、科普原理植入型、机型对比型、选购避坑清单型），支持 60/90/120 秒及 5~1800 秒自定义时长，单次可异步并发生成 1~3 版差异化角度的三段式口播脚本（标题 + 发布文案与话题 + 脚本正文），内置单版失败隔离与跨版本相似度查重；合规与规则审核交由后续「脚本诊断」专职完成。
- **在线修订与导出**：支持覆盖保存人工修订稿与一键导出排版规范的 Word（`.docx`）文档。

### 4. 脚本诊断与拍摄执行清单
- **多篇自动分篇与行号锚定**：支持单篇或多篇脚本（`第1篇脚本` / `【脚本A】` 等标题自动切分，保留原稿 1-based 绝对行号），并发 3 逐篇调用模型诊断，前端支持点击行号高亮原文。
- **漏审拦截与确定性兜底**：强制核验全部适用 `veto` / `core` 必检规则（漏审自动触发结构修复补齐）；对“无法核实/需人工或成片核对”或账号/运营侧文本不可控项禁止误判 `ok=true`；按 `rule_id` 去重消除同名规则矛盾结论。
- **拍摄执行清单**：支持基于定稿脚本与规则文档一键生成结构化分环节拍摄与剪辑执行清单。

### 5. 视频成片双轨诊断
- **完整视频双轨取证流水线（主路径）**：
  - **视觉轨**：`ffmpeg` 按时间窗（默认 10s × 1fps，长边 ≤ 960px）抽帧，调用 `qwen3-vl-plus` 做纯客观画面/硬字幕/证据要素/常驻叠字记录，程序强校验时间戳匹配真实帧标签杜绝时间幻觉，并内置 429 自适应并发池与单窗磁盘缓存。
  - **音频轨**：`ffmpeg` 按 15 秒切分单声道 16kHz MP3，通过 `astats` 检测数字静音直接跳过，有效音轨调用 `qwen3-asr-flash` 转写口播并分段缓存。
  - **证据时间轴与纯文本终审**：归并视听证据时间轴、预计算精确 `M:SS–M:SS` 时间码、动态提取领域术语表修正 ASR/OCR 数字与同音误差，最终交由纯文本大模型（`DeepSeek → Qwen`）输出结构化诊断报告。
  - **两级缓存与 Singleflight 去重**：分离取证级缓存（`capture_key`）与终审级缓存（`review_key`），改规则/标题复诊秒级复用视听取证；进程级 Singleflight 防止连点重复跑 VLM。
- **输入要求**：仅接受完整视频文件，需要可用的 `ffmpeg`，不接受浏览器抽帧 JSON。

### 6. 模型路由、熔断与 4 级 JSON 自愈
- 纯文本任务默认 **优先 DeepSeek，失败自动降级千问**；DeepSeek 连续 2 次超时/连接失败后自动熔断冷却 60 秒优先走千问。
- 结构化审核统一经 `app/core/llm_client.py` 的 `request_audit_json` 执行 **4 级 JSON 自愈**：本地安全修复 → 模型仅修语法 → 业务校验失败时整理结构并保留已有字段 → 输出超长截断时精简重跑（绝不本地补括号造假）。

---

## 技术栈

| 层级 | 技术选型 |
| --- | --- |
| 前端 | 原生 HTML5 / CSS3 / ES6+（零构建工具，由 FastAPI 直接托管） |
| 后端框架 | Python 3.11+、FastAPI、Uvicorn |
| 文档解析 | `pymupdf`、`pypdf`、`pypdfium2`、`Pillow`、`python-docx`、`openpyxl`、`xlrd` |
| 音视频处理 | `ffmpeg` / `ffprobe`（支持 `imageio-ffmpeg` 自动回退） |
| 大模型调用 | `openai` SDK（兼容 DeepSeek / 阿里百炼 DashScope API） |
| 数据存储 | MySQL 8.0+（`pymysql`，支持降级本地 SQLite） |

---

## 项目结构

```text
GEO视频分析/
├── app/                              # 后端核心业务包（按基础设施与功能领域分包）
│   ├── __init__.py
│   ├── server.py                     # 应用组装、线程池、请求中间件和静态托管
│   ├── api/                          # auth、questions、rules、scripts、rule_analysis、diagnosis 路由及公共鉴权与计时
│   ├── core/                         # 基础支撑层
│   │   ├── __init__.py
│   │   ├── auth.py                   # 账号校验与 HS256 JWT 签发/验证
│   │   ├── storage/                  # 数据库连接、初始化与按领域拆分的持久化读写（connection/users/rules/questions/scripts/diagnosis/rule_analysis）
│   │   ├── storage_migrations.py     # MySQL / SQLite 旧表迁移
│   │   ├── runtime.py                # 分层滚动日志、脱敏格式化、request_id 上下文、并发信号量与埋点
│   │   ├── call_log.py               # 外部模型调用批次与单次请求观测统计
│   │   └── llm_client.py             # LLM 公共调用层（路由、熔断、重试、联网参数与 4 级 JSON 自愈）
│   ├── documents/                    # 文档解析与知识编译模块
│   │   ├── __init__.py
│   │   ├── doc_parser.py             # 多格式文档（txt/md/csv/json/pdf/docx/xls/xlsx/图片）解析
│   │   ├── pdf_parser.py             # 分级 PDF 解析（表格转 Markdown + 多模态视觉 3 级兜底）
│   │   ├── rule_compiler.py          # GEO 规则文档结构化编译、保真校验、阶段过滤与磁盘缓存
│   │   ├── reference_compiler.py     # 参考资料创作素材提纯、脱敏与 SHA-256 预热缓存
│   │   └── reference_integrity.py    # 参考资料数值/规格算术矛盾与完整性校验
│   ├── questions/                    # 提问词智能推荐与管理模块
│   │   ├── __init__.py
│   │   └── recommender.py            # 智能推荐、意图归类、重新推荐替换与清单同步
│   ├── scripts/                      # 短视频脚本生成模块
│   │   ├── __init__.py
│   │   ├── prompts.py                # 脚本生成系统/用户提示词、5 大框架与 XML 分块工具
│   │   └── generator.py              # 脚本异步并发生成、单版隔离、跨版查重、排版规范与 Word 导出
│   ├── rule_analysis/                # 视频样本结构化解析与分组共性规则分析
│   └── diagnosis/                    # 脚本与视频成片诊断模块
│       ├── __init__.py
│       ├── diagnoser.py              # 脚本诊断引擎、拍摄执行清单与视频诊断统一入口
│       ├── video/                    # pipeline 编排，ffmpeg、vision、audio、timeline、review 与 prompts
│       └── video_pipeline.py         # 旧导入路径兼容层
├── geo-app/                          # 前端静态页面资源
│   ├── index.html                    # 页面骨架，按依赖顺序加载脚本
│   ├── style.css                     # 引入 css/ 分区样式
│   ├── js/                           # 工作区、认证及各业务页面
│   └── app.js                        # 注册页面并启动
├── tests/                            # 单元测试与压测脚本
│   ├── test_rule_analysis.py         # 规则分析契约、分组、证据、API 与端到端 Mock 回归
│   ├── test_rule_analysis_evidence.py # 原始证据、预算采样与 Singleflight 回归
│   ├── test_rule_analysis_pipeline.py# Provider、任务状态与心跳回归
│   ├── test_rule_analysis_storage.py # 双引擎存储、迁移、幂等及画像 UPSERT 回归
│   ├── test_question_recommender.py  # 提问词智能推荐、重新推荐、同步入库与表迁移测试
│   ├── test_mvp_pipeline.py          # 认证、文档解析、规则隔离与脚本生成端到端测试
│   ├── test_diagnosis_pipeline.py    # 规则编译、脚本/视频诊断全链路测试
│   ├── test_reference_numbers.py     # 参考资料数值完整性与 PDF 规格解析回归测试
│   ├── test_script_formatting.py     # 生成脚本段落、空白与 Word 导出格式测试
│   └── test_logging_policy.py        # 日志脱敏规范、调用观测与隐私保护测试
├── data/                             # 运行期数据与缓存（geo.db / rule_cache / reference_cache / video_cache）
├── logs/                             # 运行日志目录（app.log / error.log / events.jsonl，测试写入 logs/test）
├── config.py                         # .env 加载、并发限流参数与模型调用链配置
├── main.py                           # 服务启动入口
├── openapi.json                      # OpenAPI 3.0.3 完整接口规范
├── requirements.txt                  # Python 依赖清单
├── .env.example                      # 环境变量配置模板（脱敏）
├── 修改记录.md                        # 版本变更与迭代记录
└── README.md                         # 项目说明文档
```

---

## 快速开始

### 1. 环境准备

- Python `3.11+`（推荐使用 Conda 或虚拟环境）
- MySQL `5.7` / `8.0+`（或本地开发使用 SQLite）
- `ffmpeg`（已随 `imageio-ffmpeg` 提供兜底，也可配置系统 `FFMPEG_PATH`）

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

服务启动时会自动检测并初始化数据库表结构及默认管理员账号：

```bash
python main.py
```

启动完成后访问：

- **Web 页面**：`http://<HOST>:<PORT>/`
- **Swagger 接口文档**：`http://<HOST>:<PORT>/docs`

### 4. 运行测试

```bash
python -m pytest -p no:cacheprovider -q tests/test_*.py
node --check geo-app/app.js
node --test tests/test_question_frontend.cjs tests/questions.test.cjs tests/workspace_reload.test.js
```

---

## 环境变量说明

完整模板见 [`.env.example`](.env.example)，核心配置如下：

### 1. 服务与高并发配置

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` / `HOST` | `127.0.0.1` | 监听地址（对外服务请设为 `0.0.0.0`） |
| `APP_PORT` / `PORT` | `8000` | 监听端口（有效范围 `1-65535`） |
| `DATA_DIR` / `LINGHU_DATA_DIR` | `./data` | 运行期数据与缓存根目录 |
| `APP_ENV` | 空 | 设为 `test` 时自动启用测试日志目录 `logs/test` |
| `LLM_MAX_CONCURRENCY` | `30` | 单进程同时调用大模型的最大并发数 |
| `DOC_PARSE_CONCURRENCY` | `4` | 单进程同时解析上传文档的最大并发数 |
| `PDF_FAST_CONCURRENCY` | `4` | PDF 普通页并发解析线程数 |
| `PDF_VISION_CONCURRENCY` | `15` | PDF 视觉模型并发识别线程数 |
| `PDF_MAX_VISION_PAGES` | `40` | 单份 PDF 最多触发视觉识别的页数上限 |
| `ASYNC_THREAD_POOL_SIZE` | `40` | 异步默认线程池大小（自动保证 `≥ LLM + DOC + 12`） |
| `UVICORN_WORKERS` | `1` | Uvicorn 工作进程数 |
| `UVICORN_LIMIT_CONCURRENCY` | `200` | Uvicorn 最大并发连接保护上限 |

### 2. 模型路由与联网配置

`config.py` 中的 `get_model_chain(task_type)` 统一管理模型调用链：

| 任务类型 | 路由策略 | 对应环境变量 |
| --- | --- | --- |
| `text`（脚本生成、规则编译、脚本/视频终审） | **优先 DeepSeek**，失败自动降级千问文本模型 | `DEEPSEEK_SEARCH_BASE_URL` / `DEEPSEEK_SEARCH_API_KEY` / `DEEPSEEK_MODEL` → `DASHSCOPE_API_BASE` / `DASHSCOPE_API_KEY` / `DASHSCOPE_REVIEW_MODEL` |
| `multimodal`（扫描件 PDF / 图片解析 / 视频视觉取证） | 千问视觉多模态模型 | `DASHSCOPE_MODEL`（默认 `qwen3-vl-plus`） |
| `asr`（视频口播语音转写） | 千问 ASR 模型 | `DASHSCOPE_ASR_MODEL`（默认 `qwen3-asr-flash`） |

- 联网搜索开关：`LLM_WEB_SEARCH_ENABLED`（默认 `false`），支持通过 `DEEPSEEK_WEB_SEARCH_ENABLED` / `DASHSCOPE_WEB_SEARCH_ENABLED` 按厂商单独覆写（JSON 结构化审核与编译任务固定关闭联网以保证封闭证据源与低延迟）。

### 3. 视频处理配置

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `VIDEO_ASR_ENABLED` | `true` | 是否开启音频口播 ASR 转写 |
| `VIDEO_REVIEW_WINDOW_SECONDS` | `10` | 视觉分窗长度（秒，范围 `3~24`） |
| `VIDEO_REVIEW_FPS` | `1.0` | 视觉抽帧帧率（范围 `0.5~4.0`） |
| `VIDEO_ENCODE_CONCURRENCY` | `4` | `ffmpeg` 抽帧/转码最大并发数 |
| `VIDEO_VISION_CONCURRENCY` | `20` | 视觉 VLM 自适应并发池上限 |
| `VIDEO_AUDIO_CONCURRENCY` | `4` | 音频 ASR 自适应并发池上限 |
| `VIDEO_MAX_DURATION_SECONDS` | `3600` | 允许诊断的视频最大时长（秒） |
| `FFMPEG_PATH` / `FFPROBE_PATH` | 空 | 自定义 `ffmpeg`/`ffprobe` 路径（留空自动查找 PATH 或 `imageio-ffmpeg`） |

### 4. 数据库与认证配置

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `LINGHU_STORE` | `sqlite` | 存储后端：`mysql`（生产推荐）或 `sqlite` |
| `LINGHU_DB_HOST` / `LINGHU_DB_PORT` | 空 / `3306` | MySQL 主机地址与端口 |
| `LINGHU_DB_USER` / `LINGHU_DB_PASSWORD` / `LINGHU_DB_NAME` | 空 | MySQL 账号、密码与库名（建议 `utf8mb4`） |
| `DB_PATH` | `data/geo.db` | SQLite 文件路径（`LINGHU_STORE=sqlite` 时生效） |
| `AUTH_SECRET_KEY` | 内置默认值 | HS256 JWT 签名密钥（生产环境务必自定义） |
| `AUTH_TOKEN_EXPIRE_HOURS` | `168` | 登录令牌有效期（小时） |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / `123456` | 首次启动自动初始化的管理员账号与密码 |

---

## 数据库表结构

服务启动时自动执行 `CREATE TABLE IF NOT EXISTS` 并兼容历史结构无损迁移，维护 9 张核心表：

1. **`geo_users`（系统用户表）**：存储账号、密码、角色（`admin` / `user`）与启用状态。
2. **`geo_questions`（提问词任务表）**：按 `(user_id, task_id)` 唯一隔离，一任务一条记录，以严格下标一一对应的 JSON 列表存储 `question_text`（提问词）与 `question_type`（通用型/品牌定向型）。
3. **`geo_rule_documents`（上传文档表）**：按 `(user_id, task_id, doc_type, filename)` 唯一隔离，存储规则文档（`rule`）与参考资料（`reference`）的清洗后 Markdown 正文（`markdown_text`）及编译后的结构化规则清单（`structured_rules_json`）。
4. **`geo_script_history`（脚本生成历史表）**：存储每次生成的脚本正文、时长、规则文件列表、手动规则、参考资料与创作要求；支持人工编辑原地覆盖。
5. **`geo_script_diagnosis`（脚本诊断记录表）**：存储被诊断脚本原文、依据规则、诊断模型、逐项诊断明细（`items_json`）与问题数。
6. **`geo_video_diagnosis`（视频诊断记录表）**：存储视频标题、文件名、时长、依据规则、终审模型、逐项诊断明细（`items_json`）与问题数。
7. **`geo_rule_analysis_runs`（规则分析任务表）**：保存来源、任务状态、采集/解析/失败/不完整数量、画像评分版本及最终分组结果；支持请求幂等、心跳回收和最新有效规则查询。
8. **`geo_collected_videos`（采集关联表）**：保存分析任务内的提问词—视频关联快照、来源信息、受控媒体引用、元数据、内容哈希、画像引用及处理状态。
9. **`geo_video_feature_profiles`（视频特征画像表）**：按用户、任务、视频 SHA-256 和画像版本唯一保存结构化特征与证据索引；只复用完整成功画像。

---

## API 接口说明

规则分析目前提供后端接口，前端页面接入尚未实现。Mock 数据只用于测试流程，不代表真实平台采集；`crawler` 来源接入爬虫前返回 `501`。

除 `/api/auth` 登录/注册外，所有接口均需携带 `Authorization: Bearer <token>`，支持通过请求头 `X-Task-Id` 区分任务上下文，并在响应头返回 `X-Request-Id`：

| 路径 | 方法 | 说明 |
| --- | --- | --- |
| `/api/auth` | `GET` | 校验当前 Bearer Token 并返回当前用户信息 |
| `/api/auth` | `POST` | 统一认证入口（JSON 字段 `action`: `login` / `register` / `logout`） |
| `/api/bootstrap` | `GET` | 返回服务健康状态、当前用户、`task_id` 及当前任务已上传规则文件列表 |
| `/api/questions/recommend` | `POST` | 按类型和数量上限（`3/5/10`）推荐提问词；`saved_count` 是新入库数；传布尔值 `replace: true` 在同任务更新 AI 推荐词并保留手动上传词 |
| `/api/questions` | `PUT` | 全量同步当前任务的提问词清单（支持手动上传新增、编辑、删除与删空清理） |
| `/api/rules` | `POST` | `multipart/form-data`（字段 `rules_file`，上限 20MB）：解析、结构化编译规则并持久化 |
| `/api/rules` | `DELETE` | 传 `?name=<文件名>` 删除单个规则文件；不传参数则清空当前任务的全部规则文件 |
| `/api/scripts` | `GET` | 查询历史脚本列表（普通用户固定 `scope=mine`，管理员支持 `scope=all`，支持 `limit` / `task_id`） |
| `/api/scripts` | `POST` | 1. `multipart/form-data`（`action=parse_reference`）：预解析参考资料并后台预热提纯缓存<br>2. `multipart/form-data`：异步并发生成三段式脚本<br>3. `application/json`（`{"action": "export_docx", "text": "...", "title": "..."}`）：导出 Word（`.docx`） |
| `/api/scripts` | `PUT` | `application/json`（`{"id": 1, "text": "..."}`）：覆盖保存人工编辑后的脚本内容 |
| `/api/scripts` | `DELETE` | 传 `?id=<记录ID>` 删除指定历史脚本 |
| `/api/diagnosis/script` | `GET` | 查询脚本诊断历史（支持 `limit` / `scope` / `task_id`） |
| `/api/diagnosis/script` | `POST` | `application/json`（`text` / `extra_rules` / `task_id`）：执行结构化脚本诊断并落库 |
| `/api/diagnosis/video` | `GET` | 查询视频诊断历史（支持 `limit` / `scope` / `task_id`） |
| `/api/diagnosis/video` | `POST` | `multipart/form-data`（字段 `video_file`，上限 200MB）：完整视频双轨取证 + 纯文本终审 |
| `/api/diagnosis/shooting-sheet` | `POST` | `application/json`（`script_text` / `extra_rules` / `task_id`）：生成拍摄执行清单 |
| `/api/rule-analysis/runs` | `POST` | 创建异步规则分析任务。提交 `questions`（提问词、`generic`/`brand` 类型、自由意图）与 `source_mode`（`mock` / `crawler`）；Mock 模式可传受控 `media_ref` 样本。支持 `Idempotency-Key`，返回 `202` 和 `run_id`。爬虫未接入时明确返回 `501 crawler_not_configured`。 |
| `/api/rule-analysis/runs` | `GET` | 按用户和 `task_id` 分页查询规则分析任务、状态及计数；支持 `source_mode`、`status`、`limit`、`offset`。 |
| `/api/rule-analysis/runs/{run_id}` | `GET` | 查询任务详情、采集关联、单视频特征与证据、按提问词类型及自由意图分组的共性规则和失败项。 |
| `/api/rule-analysis/latest` | `GET` | 按用户、`task_id` 和来源获取最近一次当前评分版本的完整有效规则；Mock 与 crawler 结果相互隔离，无结果时返回 `has_result=false`。 |

---

## 日志与数据埋点

- **分层滚动日志**（单文件上限 `5 MB`，保留 `7` 份；测试环境自动写入 `logs/test/`）：
  - `logs/app.log`：记录 `INFO` 及以上 HTTP 访问、文档解析、规则编译、模型调用耗时与业务事件。
  - `logs/error.log`：仅记录 `ERROR` 及以上异常信息与堆栈。
  - 日志均携带 8 位 `request_id`，便于全链路追踪排障。
- **结构化业务埋点**：`logs/events.jsonl`（每行一条标准 JSON，单文件上限 `10 MB`，保留 `14` 份），覆盖认证、页面初始化、规则上传/删除、参考文档预解析、脚本生成/导出/编辑/删除、脚本诊断、视频诊断、拍摄清单生成与未捕获服务端异常。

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
python -c "from app.core.storage import init_db; init_db(); print('DB OK')"
```
