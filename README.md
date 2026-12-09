# GEO 视频分析

面向短视频 GEO（生成式引擎优化）的分析与内容创作系统，包含前端原生静态页面与轻量 Python 后端服务（当前零第三方依赖，基于 Python 3.11 标准库运行）。

## Anaconda 环境

本项目使用已有环境 `C:\Users\Anaconda\envs\3.11.18`，Python 版本为 `3.11.18`。

使用 VS Code 打开本目录 `GEO视频分析` 后，默认 Python 解释器指向该环境，新建终端会自动激活该环境。已有终端需要关闭后重新新建。

其他终端中可手动激活：

```powershell
conda activate C:\Users\Anaconda\envs\3.11.18
python --version
```

如果 PowerShell 尚未初始化 Conda，先运行：

```powershell
& 'C:\Users\Anaconda\shell\condabin\conda-hook.ps1'
conda activate 'C:\Users\Anaconda\envs\3.11.18'
```

## 项目结构

```text
GEO视频分析/
├── .vscode/settings.json     # VS Code Anaconda 解释器与终端配置
├── app/                      # 后端轻量逻辑包
│   ├── __init__.py
│   ├── runtime.py            # 目录初始化、双文件滚动日志与 request_id 上下文
│   ├── prompts.py            # 提示词模板集中管理
│   ├── script_generator.py   # 04 脚本生成 FormData 解析与模型降级调用
│   ├── server.py             # 静态资源托管与 /api 路由
│   └── services.py           # 基础服务（如健康检查）
├── geo-app/                  # 前端原生文件（index.html / style.css / app.js）
├── data/                     # 本地数据目录
├── logs/                     # 日志目录（app.log 全量日志 / error.log 错误日志）
├── .env                      # 本地环境变量（含密钥，已被 .gitignore 忽略）
├── .env.example              # 环境变量脱敏模板
├── .gitignore                # Git 忽略规则
├── requirements.txt          # Python 依赖清单（当前零第三方依赖）
├── config.py                 # 统一配置加载与模型路由策略
├── main.py                   # 项目启动入口
├── start.ps1                 # PowerShell 一键启动脚本
├── start.bat                 # Windows 双击一键启动脚本
└── README.md                 # 项目说明
```

## 环境配置与模型优先级

首次在新机器部署时，先复制模板并填写真实密钥：

```powershell
Copy-Item .env.example .env
```

`config.py` 通过 `get_model_chain(task_type)` 统一管理模型调用优先级：

| 任务类型 | 调用顺序 | 对应环境变量 |
| --- | --- | --- |
| 多模态视频/图像理解（`multimodal`） | 千问多模态模型 | `DASHSCOPE_MODEL`（默认 `qwen3-vl-plus`） |
| 语音转写（`asr`） | 千问 ASR 模型 | `DASHSCOPE_ASR_MODEL`（默认 `qwen3-asr-flash`） |
| 其余纯文本任务（`text`，如脚本生成） | 1. 优先 DeepSeek<br>2. 失败自动降级千问文本模型 | 1. `DEEPSEEK_MODEL`（默认 `deepseek-v4-flash`）<br>2. `DASHSCOPE_REVIEW_MODEL`（默认 `qwen3.7-max`） |

> 若 `.env` 未配置任何可用大模型密钥，脚本生成接口会自动降级为本地模拟模式（`mode: "mock"`）。

## 本地启动

以下任选一种方式启动服务：

1. **VS Code 终端运行**（已自动激活 `3.11.18` 环境）：

```powershell
python main.py
```

2. **PowerShell 一键启动**：

```powershell
.\start.ps1
```

3. **双击启动**：直接双击项目根目录下的 `start.bat`。

启动后根据控制台打印的地址访问（当前 `.env` 配置为 <http://127.0.0.1:24938>，未配置 `PORT` 时默认 <http://127.0.0.1:8000>），按 `Ctrl+C` 停止服务。

## 已对接接口（精简为 3 个核心路径）

1. **初始化与健康检查**：`GET /api/bootstrap`
   - 一次返回服务健康状态（`status`）、前端侧边栏开关（`ui_hide_sidebar`）及已持久化规则文件列表（`files`）。
2. **规则文件管理**：`/api/rules`
   - `POST /api/rules`（`multipart/form-data`，字段 `rules_file`）：解析 PDF/Word/文本规则文件并持久化到 MySQL `geo_rule_documents`。
   - `DELETE /api/rules`：带 `?name=文件名` 删除单个规则文件；不带参数则清空全部规则文件（新建任务时使用）。
3. **脚本全生命周期**：`/api/scripts`
   - `GET /api/scripts`（可选 `?limit=50`）：获取历史脚本列表（MySQL `geo_script_history`）。
   - `POST /api/scripts`：
     - `multipart/form-data`（默认）：生成脚本，字段包括 `target_question`（可选）、`reference_text`、`reference_file`、`requirements`、`duration`（`60秒`/`90秒`/`120秒`）、`count`（`1`/`2`/`3`）、`rules`（补充临时规则 JSON）。
     - `application/json`（`action: "export_docx"`）：将脚本文本导出为 Word（`.docx`）文件下载。
   - `PUT /api/scripts`（JSON：`{id, text}`）：人工修改脚本后直接覆盖保存原记录。
   - `DELETE /api/scripts?id=xxx`：删除指定历史脚本。

## 日志与错误排查

- **双文件滚动日志**（单文件上限 5MB，保留最近 7 份）：
  - `logs/app.log`：记录 `INFO` 及以上全部访问与运行日志。
  - `logs/error.log`：仅记录 `ERROR` 及以上错误与完整异常堆栈。
- **全链路 `request_id` 定位**：
  - 每条日志均包含 `[req=<request_id>] [文件名:行号 函数名]`。
  - 每个接口响应均附带响应头 `X-Request-Id` 与 JSON 字段 `request_id`；前端报错提示也会显示对应 `ID`，可直接拿该 `ID` 在 `logs/error.log` 或 `logs/app.log` 中检索完整调用链路。
