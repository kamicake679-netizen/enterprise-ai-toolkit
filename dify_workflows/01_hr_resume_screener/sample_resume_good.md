# 个人简历 — 林致远

- **求职意向**：AI 应用开发工程师 / LLM 工程化工程师
- **基本信息**：男 | 27 岁 | 4 年工作经验 | 现居深圳
- **联系方式**：138-0013-8821 | linzhiyuan.dev@example.com | GitHub: github.com/linzhiyuan-ai
- **教育背景**：华南理工大学 · 软件工程 · 本科（2018.09 - 2022.06）

---

## 核心技术栈

- **编程语言**：精通 Python（4 年），熟悉 TypeScript、SQL
- **AI 与大模型工程**：熟练掌握 OpenAI 兼容接口开发、Function Calling、RAG 混合检索（BM25 + 向量检索 + Rerank）、Dify Workflow/Chatflow 编排、MCP（Model Context Protocol）Server 开发与安全沙箱设计
- **后端与工程化**：FastAPI、Pydantic v2、asyncio、Pandas、SQLite / PostgreSQL、Docker、pytest 自动化测试、GitHub Actions

---

## 工作经历

### 1. 极光智联科技有限公司 | AI 应用开发工程师（2024.03 - 至今）
*主营业务：消费级智能穿戴设备与跨境电商独立站*

- **企业经营数据分析 MCP Server（核心负责人）**：
  - 基于 Python `mcp` 官方 SDK 与 FastAPI 自研双传输模式（`stdio` + `Streamable HTTP`）MCP Server，打通企业多源 Excel/CSV 经营报表。
  - 设计三层安全防线（路径沙箱拦截、双层只读 SQL 防注入、手机号/身份证正则脱敏），保障 LLM 自主查询期间零数据泄露、零写操作风险。
  - 上线后业务团队周报分析耗时由平均 2.5 小时缩短至 10 分钟以内，工具调用一次成功率达 96.4%。
- **Dify 企业高频工作流矩阵搭建**：
  - 私有化部署 Dify 并对接硅基流动 DeepSeek-V3 / Qwen2.5 模型，落地「财务报销单据自动稽核」「社媒种草文案合规审查」2 条核心工作流，日均处理单据 400+ 份，人工初审工作量下降 68%。
- **智能客服 RAG 知识库重构**：
  - 将原有纯向量检索升级为 `BM25 + BGE-M3 + RRF 融合 + Rerank` 混合检索架构，针对硬件型号、固件版本号等精确词召回率提升 24%，客服转人工率由 41% 降至 26%。

### 2. 云帆数科有限公司 | Python 后端开发工程师（2022.07 - 2024.02）
*主营业务：企业 ERP 与供应链 SaaS 系统*

- 负责订单与库存微服务模块开发（FastAPI + PostgreSQL + Redis），支撑日均 50 万笔订单写入。
- 编写基于 Pandas 与 OpenPyXL 的异步对账引擎，解决大表导出 OOM 问题，批处理性能提升 3.2 倍。
- 推动团队落地 `pytest` 接口回归测试与 Docker 标准化构建，核心接口线上故障率下降 55%。

---

## 开源项目与证书

- **开源项目**：`enterprise-ai-toolkit`（GitHub 320+ Stars）— 开源企业 AI 提效工具包，含自研 Python MCP Server 与 Dify 业务流最佳实践。
- **英语能力**：CET-6（548 分），可无障碍阅读英文技术文档与论文。
