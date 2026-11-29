# enterprise-ai-toolkit — 企业业务提效工作流矩阵（自研 Python MCP Server + Dify Workflow）

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP Protocol](https://img.shields.io/badge/MCP%20Protocol-stdio%20%7C%20Streamable%20HTTP-0EA5E9)](https://modelcontextprotocol.io/)
[![FastMCP](https://img.shields.io/badge/FastMCP-Official%20SDK-10B981)](https://github.com/modelcontextprotocol/python-sdk)
[![Dify](https://img.shields.io/badge/Dify-Workflow%20DSL-6366F1)](https://dify.ai/)
[![SQLite Readonly Sandbox](https://img.shields.io/badge/Security-SQLite%20Readonly%20Sandbox-F59E0B)](#-三层安全防线说明)
[![Tests](https://img.shields.io/badge/pytest-77%20passed-22C55E)](#-自动化安全与协议测试结果)

面向**中小电商 / 智能硬件企业**的开源 AI 业务提效作品集，采用 **“低代码业务编排（A 线 Dify）+ 协议级原生工具开发（B 线自研 MCP Server）”** 双线架构：

- **A 线（Dify 企业工作流矩阵）**：聚焦 HR 简历初筛、财务合同发票稽核、社媒种草文案合规审查三大高频场景，坚持 **“LLM 做语义理解，确定性 Python 代码做硬门槛/算术/违禁词校验”**，彻底解决大模型算术幻觉、高昂 Token 浪费与合规漏检问题。
- **B 线（自研 `biz-report-mcp` Server）**：基于官方 Python `mcp` SDK（兼容 `FastMCP` / `MCPServer`）构建，将分散在 **Excel 多 Sheet、CSV、SQLite** 中的经营报表统一挂载为只读内存联邦数据库，向 Agent 暴露标准化的 **Resources / Tools / Prompts**，并内置**三层企业级安全防线**、**中文高清商务图表引擎（200 DPI）** 与 **`stdio` / `streamable-http` 双传输协议**。

---

## 一、总体架构图

```mermaid
flowchart LR
    subgraph Client["AI 宿主与接入层"]
        IDE["IDE / 桌面客户端 (Cursor / Claude Desktop / OpenCode / Antigravity)"]
        Demo["独立 MCP Agent 客户端 (demo_client/mcp_chat_demo.py)"]
        DifyWeb["Dify Workflow / Agent 平台"]
    end

    subgraph LineB["B 线：自研企业报表 MCP Server (biz-report-mcp)"]
        Transport["双传输协议入口 (stdio | streamable-http /mcp)"]
        MCP["MCP 能力层 (2 Resources + 5 Tools + 2 Prompts)"]
        Sec["三层安全防线 (路径沙箱 + 正则脱敏 + SQLite 只读沙箱/2s 超时)"]
        Engine["统一数据引擎 (Excel + CSV + SQLite -> 内存联邦表)"]
        Chart["中文图表与报告引擎 (200 DPI PNG + Markdown 导出)"]
    end

    subgraph LineA["A 线：Dify 企业高频提效工作流矩阵"]
        WF1["01 HR 简历初筛 (LLM 抽取 -> Python 硬门槛拦截 -> 面试题生成)"]
        WF2["02 合同发票稽核 (LLM 抽取 -> Python 确定性算术校验 -> 财务/风控分支)"]
        WF3["03 文案合规审查 (骨架拆解 -> 广告法词库扫描 -> 合规改写复检)"]
    end

    subgraph Data["受管数据源与产物"]
        Raw["data/business_reports/ (.xlsx / .csv / .db)"]
        Out["outputs/ (PNG 图表 + Markdown 复盘报告)"]
    end

    IDE -- "JSON-RPC (stdio)" --> Transport
    Demo -- "JSON-RPC (stdio)" --> Transport
    DifyWeb -- "Streamable HTTP" --> Transport
    Transport --> MCP
    MCP --> Sec
    Sec --> Engine
    Sec --> Chart
    Raw --> Engine
    Chart --> Out
    DifyWeb --- LineA
```

---

## 二、MCP Server 能力清单与三层安全防线

### 1. 能力清单（`biz-report-mcp`）

服务启动后向客户端暴露 **2 个只读 Resource、5 个标准化 Tool、2 个业务 SOP Prompt**：

| 原语类型 | 名称 / URI | 核心功能与工程设计说明 |
| --- | --- | --- |
| **Resource** | `report://catalog` | 返回受管目录中全部逻辑表清单、来源类型（`xlsx` / `csv` / `sqlite`）、行数与对应 Schema URI。 |
| **Resource** | `report://schema/{table_name}` | 返回指定逻辑表的字段类型、空值数/空值率、去重数与**自动脱敏样例行**。 |
| **Tool** | `list_datasets` | 盘点全部可用逻辑表名与列名清单，引导 Agent 先确认口径再写 SQL。 |
| **Tool** | `inspect_dataset` | 输出表结构、空值率、数值列分布统计、分类列 Top-K 频次（脱敏）与日期跨度画像。 |
| **Tool** | `query_business_data` | 在只读沙箱中执行跨 Excel/CSV/SQLite 联表 `SELECT` / `WITH ... SELECT` 查询；报错时附带可纠错表结构提示。 |
| **Tool** | `generate_report_chart` | 自动适配 Windows/Linux 中文字体渲染 200 DPI 高清商务图表（`bar` / `barh` / `line` / `pie`，饼图超 6 项自动归并“其他”）。 |
| **Tool** | `export_summary_markdown` | 将经营结论、Markdown 数据表与图表相对链接导出至受控目录，导出前再次执行路径沙箱与敏感信息脱敏兜底。 |
| **Prompt** | `monthly_sales_review` | 面向管理层的月度经营复盘 SOP（大盘环比 → 渠道 ROI → SKU 拆解 → 库存售后联动 → 图表与报告）。 |
| **Prompt** | `anomaly_detection_audit` | 跨源经营异常排查审计 SOP（退货率异动、断货高危 SKU、渠道盈利倒挂、P0/P1/P2 止损清单）。 |

### 2. 三层安全防线说明

所有能力均由 `mcp_server/security.py` 强制护航：

1. **路径安全沙箱（`resolve_safe_path`）**：严格限制文件读取与图表/Markdown 导出在 `MCP_DATA_DIR` / `MCP_OUTPUT_DIR` 受控目录内，拦截 `..` 路径穿越、绝对路径（Windows 盘符 / POSIX `/` / UNC 路径）、空字节 `\x00` 与非 `.md`/`.markdown` 危险扩展名。
2. **敏感数据自动正则脱敏（`mask_sensitive_value` / `mask_rows`）**：在 Schema 样例、统计画像、SQL 查询结果与 Markdown 导出全链路中，自动识别并脱敏中国大陆 11 位手机号（含被 Pandas/Excel 解析为整型的数字 `13000000000~19999999999`）、18 位身份证号与邮箱前缀。
3. **只读 SQL 双层沙箱与资源限流（`sql_guard` + SQLite `set_authorizer`）**：
   - **第一层（静态语法预检 `sql_guard`）**：剥离注释与字符串字面量后，拦截多语句分号 `;`、未闭合块注释及 `DROP` / `DELETE` / `UPDATE` / `INSERT` / `PRAGMA` / `ATTACH` 等写操作关键字，仅放行单条 `SELECT` 或 `WITH ... SELECT`。
   - **第二层（引擎底层授权 `sqlite3.set_authorizer`）**：即使绕过词法层，SQLite C 层回调仅允许 `SELECT` / `READ` / `FUNCTION`，彻底封死隐式写入、触发器与递归 CTE 滥用（并兼容修复 Python 3.10 下 `set_authorizer(None)` 的已知失效问题）。
   - **第三层（超时与行数熔断）**：通过 `set_progress_handler` 强制执行 **2.0 秒慢查询超时中止**，单次查询默认截断 **100 行**（`max_rows=100`，超出标记 `truncated=True`），防止恶意笛卡尔积拖垮宿主内存。

---

## 三、环境准备与四种运行方式

### 0. 环境初始化（Python 3.10+）

```powershell
cd d:\Antigravity\enterprise-ai-toolkit
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 生成仿真企业经营数据（Excel 多 Sheet + CSV + SQLite，含 3 项预设业务异常）
.\.venv\Scripts\python.exe data/scripts/generate_biz_data.py

# 复制环境变量模板并按需填入硅基流动 API Key
copy .env.example .env
```

### 方式一（推荐）：浏览器可视化 Web 工作台（本地双击直开 / 魔搭创空间就绪）

- **Windows 双击直开**：在资源管理器中直接双击项目根目录的 **[`双击启动网页演示.bat`](./双击启动网页演示.bat)**，自动启动服务并在浏览器打开 `http://127.0.0.1:7860`。
- **命令行启动**（支持环境变量 `PORT`，默认 `7860`，适配魔搭创空间部署）：
  ```powershell
  cd d:\Antigravity\enterprise-ai-toolkit
  .\.venv\Scripts\python.exe -m web_demo.app --host 127.0.0.1 --port 7860 --open
  ```
- **亮点**：桌面端提供双栏对话 + 实时 MCP 工具调用轨迹/耗时/数据资产面板；移动端（`≤ 980px`）自动切换纯净用户态与按需底部抽屉；内置「在线大模型」与「免密钥快速演示」双模式（零 Key 亦可一键体验经营异常排查、月度渠道 ROI 复盘与三层安全防线实测）。

### 方式二：命令行独立 MCP Agent 客户端（`demo_client/mcp_chat_demo.py`）

使用硅基流动 OpenAI 兼容接口（默认 `deepseek-ai/DeepSeek-V3`），真实拉起本地 MCP Server 子进程完成多轮 Function Calling 闭环：

```powershell
cd d:\Antigravity\enterprise-ai-toolkit

# 1. 跨源经营异常排查审计（自动定位 2026-10 退货率飙升 SKU、抖音 ROI 倒挂、断货高危预警并画图）
.\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo anomaly

# 2. 月度经营复盘演示
.\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo sales

# 3. 自定义自然语言提问
.\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --prompt "统计 2026-10 各渠道 GMV 并画柱状图"

# 4. 零密钥 / 断网现场全链路离线演练（走真实 stdio JSON-RPC 协议）
.\.venv\Scripts\python.exe demo_client/mcp_chat_demo.py --demo anomaly --offline
```

### 方式三：Cursor / Claude Desktop / OpenCode / Antigravity 本地 `stdio` 挂载

在客户端的 `mcpServers` 配置文件中加入以下片段（请将路径替换为你的本地绝对路径）：

```json
{
  "mcpServers": {
    "biz-report-mcp": {
      "command": "d:/Antigravity/enterprise-ai-toolkit/.venv/Scripts/python.exe",
      "args": [
        "-m",
        "mcp_server.server",
        "--transport",
        "stdio"
      ],
      "env": {
        "MCP_DATA_DIR": "d:/Antigravity/enterprise-ai-toolkit/data/business_reports",
        "MCP_OUTPUT_DIR": "d:/Antigravity/enterprise-ai-toolkit/outputs"
      }
    }
  }
}
```

### 方式四：`streamable-http` 远程模式（供 Dify MCP 插件接入）

```powershell
cd d:\Antigravity\enterprise-ai-toolkit
.\.venv\Scripts\python.exe -m mcp_server.server --transport streamable-http --host 127.0.0.1 --port 8000
```

启动后服务监听于 `http://127.0.0.1:8000/mcp`，可在 Dify 或其他支持 Streamable HTTP 的 MCP 客户端中直接配置接入。

---

## 四、Dify 企业提效工作流矩阵（A 线）

所有工作流均基于 **硅基流动（`https://api.siliconflow.cn/v1` / `deepseek-ai/DeepSeek-V3`）** 验证通过，Python 代码执行节点仅依赖标准库（`json` / `re`），开箱即用。详见 [dify_workflows/README.md](./dify_workflows/README.md)。

| 编号 | 业务场景 | 核心工程亮点 | 测试素材与搭建蓝图 | DSL 导出路径 |
| --- | --- | --- | --- | --- |
| **01** | **HR 技术简历智能初筛** | 漏斗式降本：LLM 结构化提取 → Python 硬门槛拦截（学历/年限/核心技能）→ 仅通过者进入多维打分与 5 道定制面试题生成 | [01_hr_resume_screener](./dify_workflows/01_hr_resume_screener/WORKFLOW_BLUEPRINT.md) | `dify_workflows/01_hr_resume_screener/hr_resume_screener.yml` |
| **02** | **合同与发票/报销单抽取稽核** | 杜绝大模型心算幻觉：LLM 忠实抽取 → Python 确定性算术校验（单价×数量、明细加总、税额、付款比例=100%、发票号必填）→ 财务入账表 / 风控预警双分支 | [02_contract_invoice_extractor](./dify_workflows/02_contract_invoice_extractor/WORKFLOW_BLUEPRINT.md) | `dify_workflows/02_contract_invoice_extractor/contract_invoice_extractor.yml` |
| **03** | **社媒种草文案生成与合规审查** | 闭环合规质检：爆款骨架拆解 → 种草初稿生成 → 广告法/平台极限词库扫描 → 命中违禁则走 LLM 合规改写 + 二次复检清零 | [03_copywriting_compliance](./dify_workflows/03_copywriting_compliance/WORKFLOW_BLUEPRINT.md) | `dify_workflows/03_copywriting_compliance/copywriting_compliance.yml` |

### 工作流运行效果展示区

> 截图归档路径规范（存放于各工作流子目录 `screenshots/` 下）：

- **01 HR 简历初筛**：
  - 画布拓扑：`dify_workflows/01_hr_resume_screener/screenshots/01_canvas_overview.png`
  - 高匹配通过 + 5 道面试题：`dify_workflows/01_hr_resume_screener/screenshots/02_run_pass_result.png`
  - 低匹配硬门槛拦截：`dify_workflows/01_hr_resume_screener/screenshots/03_run_reject_result.png`
- **02 合同发票稽核**：
  - 画布拓扑：`dify_workflows/02_contract_invoice_extractor/screenshots/01_canvas_overview.png`
  - 采购合同校验通过：`dify_workflows/02_contract_invoice_extractor/screenshots/02_run_contract_pass.png`
  - 报销单 300 元差额 + 缺发票号风控预警：`dify_workflows/02_contract_invoice_extractor/screenshots/03_run_reimburse_alert.png`
- **03 社媒文案合规审查**：
  - 画布拓扑：`dify_workflows/03_copywriting_compliance/screenshots/01_canvas_overview.png`
  - 命中违禁词 → 自动改写 → 复检清零：`dify_workflows/03_copywriting_compliance/screenshots/02_run_violation_rewrite.png`
  - 零违禁直出通道：`dify_workflows/03_copywriting_compliance/screenshots/03_run_clean_direct.png`

---

## 五、自动化安全与协议测试结果

执行全量单元测试与真实子进程端到端协议测试（`.\.venv\Scripts\python.exe -m pytest -v`）：

- **测试结果**：**`77 passed`**（Python `3.10.11` / `pytest 9.2.0` / Windows）
- **覆盖维度**：
  - `tests/test_security.py`（41 项）：路径穿越/盘符/空字节拦截、手机号（含整型）/身份证/邮箱脱敏、SQL 注入与写操作双层拦截（`sql_guard` + `sqlite3.set_authorizer`）、递归 CTE 阻断、2 秒慢查询超时中断。
  - `tests/test_data_and_chart_engines.py`（11 项）：Excel 多 Sheet + CSV + SQLite 跨源联表查询、4 类中文图表生成与饼图自动归并边界校验。
  - `tests/test_mcp_server.py`（15 项）：2 Resources / 5 Tools / 2 Prompts 注册、错误自纠错提示、`stderr` 纯净日志隔离、CLI 参数与 `streamable-http` 挂载、`stdio` 握手回环。
  - `tests/test_mcp_protocol.py`（3 项）：基于官方 `ClientSession` + `stdio_client` 的全链路协议能力发现、工具调用与 `demo_client` Agent 闭环验证。
  - `tests/test_web_demo.py`（7 项）：Web 工作台页面/元数据接口、`/api/outputs` 路径穿越拦截，以及 SSE 真实 MCP 协议流式分析与图表/简报访问验证。

---

## 六、项目目录结构

```text
enterprise-ai-toolkit/
├── AGENTS.md                        # 跨会话开发规范与阶段进度总纲
├── README.md                        # 开源作品集总览文档
├── pyproject.toml                   # 项目元数据与 pytest-asyncio 配置
├── requirements.txt                 # Python 依赖清单
├── .env.example                     # 脱敏环境变量模板
├── data/
│   ├── scripts/generate_biz_data.py # 仿真企业经营数据生成器（含 3 项预设异常）
│   └── business_reports/            # 生成的 Excel / CSV / SQLite 经营报表
├── mcp_server/
│   ├── config.py                    # 集中配置加载
│   ├── security.py                  # 三层安全防线（路径沙箱 / 脱敏 / SQL 只读沙箱）
│   ├── data_engine.py               # 跨源统一数据引擎（线程安全内存 SQLite）
│   ├── chart_engine.py              # 中文高清商务图表引擎（200 DPI PNG）
│   └── server.py                    # biz-report-mcp 主服务（双传输模式）
├── demo_client/
│   └── mcp_chat_demo.py             # 独立 MCP Agent 多轮 Function Calling 演示客户端
├── web_demo/
│   ├── app.py                       # Starlette + Uvicorn Web 后端（SSE 桥接真实 MCP Server）
│   └── static/index.html            # 分端自适应 Web 工作台（桌面双栏可观测 / 移动纯净用户态）
├── 双击启动网页演示.bat              # Windows 资源管理器双击直开本地 Web 工作台
├── dify_workflows/                  # A 线：3 套 Dify 工作流蓝图、素材、DSL 与截图
└── tests/                           # 77 项自动化安全、引擎、Web 与 MCP 协议测试套件
```
