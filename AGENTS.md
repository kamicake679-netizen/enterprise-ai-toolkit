# AGENTS.md — 项目协作与开发总纲

> 本文档为本项目跨会话无缝续接与全局开发约束文件。任意新开会话请先阅读本文件，并在完成每个开发阶段后同步更新进度与验证记录。

---

## 一、项目概述与核心约束

- **项目名称**：`enterprise-ai-toolkit`（企业业务提效工作流矩阵：自研 Python MCP Server + Dify 企业工作流）
- **项目目标**：打造面向中小电商 / 智能硬件企业的开源 AI 提效作品集，涵盖自研 Python MCP Server（多源经营数据分析、脱敏与可视化）以及 Dify 企业高频业务工作流（简历初筛、合同发票抽取、文案合规审查）。
- **技术栈与运行时**：
  - Python `3.10.11`（虚拟环境路径：`.venv\`，解释器：`.venv\Scripts\python.exe`）
  - 核心依赖：`mcp>=1.6.0`、`pandas`、`openpyxl`、`matplotlib`、`pydantic`、`pydantic-settings`、`python-dotenv`、`openai`、`pytest`、`pytest-asyncio`
  - 大模型接口：硅基流动 OpenAI 兼容 API（`https://api.siliconflow.cn/v1`，默认 `deepseek-ai/DeepSeek-V3`）
- **环境变量约定**：
  - 所有模型、API Base URL、API Key、开关参数均通过 `.env` + 集中配置模块管理，并提供脱敏 `.env.example`。
  - 严禁将 `.env` 或任何密钥/令牌提交至 Git 仓库。

---

## 二、分阶段进度表

| 阶段 | 任务内容 | 状态 | 关键产物路径 | 备注 |
| --- | --- | --- | --- | --- |
| Phase 0 | 初始化 `AGENTS.md` 全局协作规范 | 已完成 | `AGENTS.md` | 预留项目结构与开发红线 |
| Step 0 | 项目目录初始化、依赖配置与仿真企业经营数据生成 | 已完成 | `.gitignore`、`.env.example`、`requirements.txt`、`pyproject.toml`、`data/scripts/generate_biz_data.py`、`data/business_reports/*` | 已在 `.venv` 中完成依赖安装与数据核验（含 3 项预设业务异常） |
| Step 1 | 底层安全沙箱、统一报表数据引擎与中文图表生成模块 | 已完成 | `mcp_server/config.py`、`mcp_server/security.py`、`mcp_server/data_engine.py`、`mcp_server/chart_engine.py`、`mcp_server/__init__.py` | 已通过路径穿越/SQL 注入/超时拦截、跨 Excel+CSV 联表查询与脱敏、4 类高清中文图表视觉验收 |
| Step 2 | MCP Server 工具注册与全量单元测试 | 已完成 | `mcp_server/server.py`、`tests/test_security.py`、`tests/test_data_and_chart_engines.py`、`tests/test_mcp_server.py` | 已通过 57 项全量单测与真实 `stdio` 子进程 JSON-RPC 端到端协议验证；修复 Python 3.10 `sqlite3.set_authorizer(None)` 缺陷并补充 `DataEngine` 线程安全锁 |
| Step 3 | 自动化测试套件与独立 MCP Client 端到端联调脚本 | 已完成 | `tests/test_security.py`、`tests/test_mcp_protocol.py`、`demo_client/mcp_chat_demo.py`、`mcp_server/security.py` | 全量 `pytest -v` 70/70 全绿；完成双层 SQL 拦截（`sql_guard` + SQLite `set_authorizer`）独立单测、官方 `ClientSession`+`stdio_client` 协议验证及多轮 Function Calling 演示客户端（支持 `--demo anomaly`/`--demo sales`/`--prompt`/`--offline`），已完成硅基流动在线实盘闭环验收 |
| Step 4 | Dify 3 套企业提效工作流测试素材包与保姆级节点搭建指南 | 已完成 | `dify_workflows/README.md`、`dify_workflows/01_hr_resume_screener/*`、`dify_workflows/02_contract_invoice_extractor/*`、`dify_workflows/03_copywriting_compliance/*` | 完成 HR 简历初筛、合同发票稽核、社媒文案合规审查 3 套工作流正/反例素材、完整 Prompt、标准库 Python 代码节点源码与硅基流动接入/DSL 归档指南；所有代码节点源码均已通过 AST 语法、标准库合规及双分支业务逻辑自动化验证 |
| Step 5 | 开源作品集包装与上线前安全检查 | 已完成 | `README.md`、`AGENTS.md` | 完成面向技术面试官的 `README.md` 与全仓密钥扫描（0 泄漏、`.env` 未入库） |
| Step 5.5 | 浏览器 Web 工作台与魔搭创空间适配 | 已完成 | `web_demo/app.py`、`web_demo/static/index.html`、`双击启动网页演示.bat`、`tests/test_web_demo.py` | 零新增依赖构建分端自适应 Web 工作台（默认端口 `7860` 适配魔搭创空间，支持在线/离线双模式与真实 MCP SSE 流）；通过 `1280×800` / `390×844` / `375×667` 三视口浏览器实测（0 控制台报错、0 网络失败）及 `pytest -v` 77/77 全绿 |

---

## 三、常用验证命令与回退方式

> **终端命令约定**：每次向用户提供 PowerShell 验证或运行命令时，必须将 `cd d:\Antigravity\enterprise-ai-toolkit` 写在命令首行。

- **安装依赖与环境初始化**：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
  ```
- **一键生成并验证仿真经营数据**：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  .\.venv\Scripts\python.exe data/scripts/generate_biz_data.py
  ```
- **运行全量单元测试与协议端到端验证**：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  .\.venv\Scripts\python.exe -m pytest -v
  ```
- **启动 MCP Server（双传输模式）**：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  # 本地 stdio 模式（默认，供 Antigravity / Cursor / OpenCode 挂载）
  .\.venv\Scripts\python.exe -m mcp_server.server --transport stdio
  # 远程 Streamable HTTP 模式（供 Dify MCP 接入，端点 http://127.0.0.1:8000/mcp）
  .\.venv\Scripts\python.exe -m mcp_server.server --transport streamable-http --host 127.0.0.1 --port 8000
  ```
- **启动独立 MCP Client 面试一键演示脚本**：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  # 硅基流动大模型在线多轮 Agent 演示（需先配置 .env 中的 SILICONFLOW_API_KEY）
  .\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo anomaly
  .\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo sales
  .\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --prompt "统计 2026-10 各渠道 GMV 并画柱状图"
  # 零密钥 / 断网现场 MCP stdio 协议全链路离线演练
  .\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo anomaly --offline
  ```
- **密钥入库检查**：
  ```powershell
  git ls-files .env
  ```
- **安全回退原则**：禁止直接执行裸 `git reset --hard` 或 `git clean -fd` 销毁未提交改动；回退前必须先备份或通过受保护的回退脚本执行。

---

## 四、AI 协作开发通用规范与实战避坑指南

### 1. 产品视角与分端 UX 设计规范（防“开发者视角盲区”）

#### 1.1 角色 × 设备场景分层原则
在设计任何对外可访问的 Web / Demo / AI 应用时，必须先区分**使用角色与终端场景**，禁止“一套界面通吃所有端”：
- **桌面端（`> 980px`，默认面向评审者 / 面试官 / 开发者）**：
  - 可展示双栏布局、调试与可观测面板（如 Agent 思考过程、耗时、工具调用轨迹、命中溯源）及技术特性标签。
- **移动端（`≤ 980px`，默认面向真实终端用户 / 微信内随手点开的体验者）**：
  - **必须默认进入“纯净用户态”**：隐藏所有非终端用户需要的英文技术栈标签、架构术语徽章（如 `BM25`、`RRF`、`Function Calling` 等）及内部调试说明，避免普通用户误以为是“代码泄露”或“未完成的后台页面”。
  - **调试/辅助面板默认隐藏**：移动端主屏 100% 留给核心交互区；技术/思考面板改为**按需展开的底部抽屉或弹层**，仅保留一个轻量入口按钮。
  - **文案按端区分**：移动端欢迎语、按钮与提示语须使用自然的用户语言，去掉仅在桌面端存在的方位描述（如“右侧面板”）。

#### 1.2 移动端布局硬性底线（严禁上线后再返工）
凡包含 Web 前端页面，编写样式时必须一次性满足以下移动端约束：
- **视口高度适配**：主容器必须使用 `height: 100vh; height: 100dvh;`，底部固定操作区增加 `env(safe-area-inset-bottom)` 适配，充分预留手机浏览器地址栏、底栏以及**微信内置浏览器 / 云端创空间 iframe 外壳**吃掉的高度。
- **严禁挤压核心区**：移动端禁止用固定比例的上下分栏（如 `grid-template-rows: 1.2fr 1fr`）强行塞入两个大面板，确保核心内容流与底部输入框始终有充足可视空间。
- **顶部栏防重叠**：窄屏下 `.topbar` 禁止写死固定高度；标题与下拉框必须配置 `min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;`，必要时清爽折为两行。
- **辅助模块减高**：快捷问题、示例标签条在移动端禁止多行垂直堆叠，必须改为**单行横向滑动胶囊**或提供**收起 / 展开**开关（发起交互后可自动收起）。
- **输入交互细节**：移动端输入框 `placeholder` 须精简至单行不折行；点击发送后自动 `blur()` 收起软键盘，且响应结束后**禁止**在移动端强行重新 `focus()` 弹出键盘遮挡回复内容。

---

### 2. 测试与验收闭环规范（防“电脑看着好、真机就翻车”）

#### 2.1 UI 交付前多视口必测清单
每次完成前端页面开发或修改，交付前必须完成以下检查，缺一不可：
1. **桌面视口（`1280×800`）**：布局、功能、原有技术展示区完好无损，移动端专属控件已隐藏。
2. **主流手机视口（`390×844`）**：顶部栏零重叠、无横向溢出、核心内容区与主操作按钮完整可见、抽屉/折叠交互正常。
3. **矮屏 / 套壳手机视口（`375×667`）**：模拟微信内置浏览器或创空间 iframe 压缩后的可用高度，确认首屏依然清晰、输入框不被遮挡。
4. **运行时洁净度**：无控制台报错、无未捕获异常、无 4xx/5xx 资源请求失败。

#### 2.2 处理人类体验反馈的协作原则
当人类给出测试反馈（尤其是非技术用户的模糊吐槽，如“不想看到代码”“看着乱”）时：
- **先还原现场，再做诊断**：不要与用户争辩技术术语是否正确，先请对方截图并圈出具体感到不适的区域。
- **区分“感受”与“归因”**：用户对体验不适的直觉通常准确，但其技术归因可能不准确；AI 需将“外行表达”翻译为精准的 UX 痛点（如信息过载、术语干扰、空间挤压）。
- **优先做分层权衡而非一刀切**：尽量在不破坏另一类核心用户（如 PC 端面试/评审视角）价值的前提下，通过响应式分层或可折叠交互同时满足两类需求。

---

### 3. 工程架构与跨会话协作规范

#### 3.1 零锁定与配置驱动
- **配置与代码解耦**：所有模型、API Base URL、API Key、开关参数均通过 `.env` + 集中配置模块管理，并提供脱敏 `.env.example`；严禁硬编码单一云厂商、固定国内镜像源或特定客户端绑定。
- **协议通用与优雅降级**：外部大模型与检索能力优先采用通用兼容协议（如 OpenAI 兼容接口）；收费/高延迟增强组件（如 Rerank）默认可开关，关闭时必须有免费的本地兜底实现。
- **环境显式声明**：在文档与脚本中明确记录依赖版本、Python/Node 运行时路径及一键启动方式。

---

### 4. Git 分支隔离、安全与多平台发布规范

#### 4.1 多端发布的分支隔离策略
当同一项目需要同时维护本地开发、开源仓库（GitHub）与云端演示平台（如魔搭创空间、HuggingFace Spaces）时，严格拆分分支：
- `main`：本地日常开发与快照记录；
- `release/github`：洁净开源发布分支，剔除本地 AI 钩子脚本、临时状态文件与隐私配置；
- `deploy/<platform>`：云端平台专属部署分支，独立保留平台必需配置（如特定端口 `Dockerfile`、卡片 YAML 元数据、`.gitattributes`）。
- **同步原则**：更新业务代码时，使用 `git checkout main -- <具体文件路径>` 精准同步到发布/部署分支，**严禁直接将 `main` 强制推送覆盖部署分支**，防止冲掉平台专属配置。

#### 4.2 密钥与操作安全红线
- **密钥零入库**：提交或推送前必须确认 `.env` 等敏感文件未被 Git 追踪（`git ls-files .env` 输出为空）。
- **令牌零落地**：使用临时 Access Token 推送远程时，必须搭配单次命令参数 `-c credential.helper=`，**严禁将明文 Token 写入 `.git/config`、脚本或任何项目文件**。
- **网络/TLS 排障备忘（Windows 常见坑）**：
  - 遇到 `schannel: failed to receive handshake` 或代理导致的 `unexpected eof`：检查代理是否处于全局/TUN 模式，对国内托管平台切换规则模式直连，对海外平台显式传入 `-c http.proxy=...`。
  - 遇到 Windows 中文用户目录导致 OpenSSL 找不到 `ca-bundle.crt`：通过 `-c http.sslCAInfo=<纯英文路径下的 certifi/cacert.pem>` 指定根证书，切勿直接关闭 SSL 校验。
- **安全回退纪律**：禁止直接执行裸 `git reset --hard` 或 `git clean -fd` 销毁未提交改动；回退前必须先备份或通过受保护的回退脚本执行。
