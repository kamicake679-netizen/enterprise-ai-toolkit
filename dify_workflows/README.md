# Dify 企业高频提效工作流矩阵（A 线）

本目录包含面向中小电商 / 智能硬件企业的 **3 套高频业务提效 Dify Workflow** 的完整测试素材包、保姆级逐节点搭建蓝图，以及经过语法与逻辑验证的 Python 代码节点源码。所有 LLM 节点均统一基于 **硅基流动（SiliconFlow）OpenAI 兼容接口** 配置，零厂商锁定、开箱即复现。

---

## 一、工作流矩阵总览

| 编号 | 目录 | 业务场景 | 核心工程设计亮点 | 搭建蓝图 |
| --- | --- | --- | --- | --- |
| 01 | `01_hr_resume_screener/` | HR 技术简历智能初筛 | 漏斗式降本：LLM 结构化提取 → Python 硬门槛拦截（学历/年限/技能）→ 仅通过者走多维打分与 5 道定制面试题生成 | [WORKFLOW_BLUEPRINT.md](./01_hr_resume_screener/WORKFLOW_BLUEPRINT.md) |
| 02 | `02_contract_invoice_extractor/` | 合同与发票/报销单抽取稽核 | 杜绝大模型心算幻觉：LLM 忠实抽取 → Python 确定性算术校验（单价×数量、明细加总、税额、付款比例=100%、发票号必填）→ 财务入账表 / 风控预警双分支 | [WORKFLOW_BLUEPRINT.md](./02_contract_invoice_extractor/WORKFLOW_BLUEPRINT.md) |
| 03 | `03_copywriting_compliance/` | 社媒种草文案生成与合规审查 | 闭环合规质检：爆款骨架拆解 → 种草初稿生成 → 广告法/平台极限词库扫描 → 命中违禁则走 LLM 合规改写 + 二次复检清零 | [WORKFLOW_BLUEPRINT.md](./03_copywriting_compliance/WORKFLOW_BLUEPRINT.md) |

---

## 二、在 Dify 中配置硅基流动（OpenAI-API-compatible）

> Dify 云端版（`cloud.dify.ai`）与本地 Docker 私有化部署版操作路径完全一致。

### Step 1：获取硅基流动 API Key
1. 登录 [硅基流动控制台](https://cloud.siliconflow.cn/) → 左侧菜单进入 **API 密钥** → 新建并复制 `sk-xxxx` 密钥。
2. 确认账户已开通 `deepseek-ai/DeepSeek-V3`（默认主力模型）或 `Qwen/Qwen2.5-72B-Instruct`（备选模型）。

### Step 2：在 Dify 添加 OpenAI-API-compatible 模型供应商
1. 点击 Dify 右上角头像 → **设置（Settings）** → **模型供应商（Model Provider）**。
2. 在供应商列表中找到 **OpenAI-API-compatible**（若未安装插件，请先在插件市场安装 `OpenAI-API-compatible`），点击 **添加模型（Add Model）**。
3. 按下表精确填写参数：

| 配置项 | 填写值 | 说明 |
| --- | --- | --- |
| 模型类型（Model Type） | `LLM` | 用于工作流中的所有大模型节点 |
| 模型名称（Model Name） | `deepseek-ai/DeepSeek-V3` | 必须与硅基流动模型 ID 完全一致 |
| 显示名称（Model Display Name） | `SiliconFlow / DeepSeek-V3` | 便于在画布下拉框中快速识别 |
| API Key | `sk-你的真实密钥` | **切勿提交至 Git 或在演示截图中暴露** |
| API endpoint URL | `https://api.siliconflow.cn/v1` | 注意末尾不要多余添加 `/chat/completions` |
| 模型上下文长度（Context Size） | `65536` | DeepSeek-V3 支持 64K 上下文 |
| 最大 Token 上限（Max Tokens） | `4096` | 满足长 JSON 评估与改写输出需求 |
| Function Calling / 补全模式 | `Chat` | 保持默认对话补全模式 |

4. 点击 **保存（Save）**，等待右侧显示绿色可用状态即可在所有工作流的 LLM 节点中选用。

### Step 3：Dify 代码执行节点避坑提醒
- **输出变量必须手动声明**：Dify 的 Python 代码执行节点不会自动推断返回值 Schema，粘贴源码后**务必在节点右侧「输出变量」区逐个添加与 `return {...}` 完全同名的键和对应类型**（`String` / `Number`）。
- **沙箱标准库限制**：本仓库提供的全部 Python 代码节点源码均**仅使用 Python 标准库（`json`、`re`）**，无需在 Dify Sandbox 中额外安装第三方依赖。
- **IF/ELSE 分支判断**：全部代码节点的路由状态均设计为明确的 `String` 枚举值（如 `"pass"` / `"reject"`、`"pass"` / `"alert"`、`"yes"` / `"no"`），在 Dify 条件分支中使用「等于（is）」即可稳定匹配，避免布尔值序列化差异踩坑。

---

## 三、DSL 导出与运行截图归档规范

在 Dify 画布完成每套工作流的搭建与正/反例双分支测试后，请按以下规范导出资产并归档至对应子目录，便于作品集展示与一键导入复现：

### 1. 导出 DSL（`.yml`）
- 入口：Dify 工作流右上角 `...` 菜单 → **导出 DSL（Export DSL）**。
- **安全自查**：导出后请用编辑器检查 `.yml` 文件，确认其中不包含任何个人 API Key 或内网敏感域名（Dify 默认不会导出供应商 API Key，但仍建议人工复核一次）。

### 2. 归档目录与统一命名规范

```text
dify_workflows/
├── README.md
├── 01_hr_resume_screener/
│   ├── WORKFLOW_BLUEPRINT.md
│   ├── sample_jd.md
│   ├── sample_resume_good.md
│   ├── sample_resume_weak.md
│   ├── hr_resume_screener.yml          # [搭建后导出] Dify 工作流 DSL
│   └── screenshots/                    # [搭建后归档]
│       ├── 01_canvas_overview.png      # 画布完整拓扑图
│       ├── 02_run_pass_result.png      # 高匹配简历通过并输出 5 道面试题截图
│       └── 03_run_reject_result.png    # 低匹配简历硬指标拦截截图
├── 02_contract_invoice_extractor/
│   ├── WORKFLOW_BLUEPRINT.md
│   ├── sample_contract.txt
│   ├── sample_reimbursement.txt
│   ├── contract_invoice_extractor.yml  # [搭建后导出] Dify 工作流 DSL
│   └── screenshots/                    # [搭建后归档]
│       ├── 01_canvas_overview.png      # 画布完整拓扑图
│       ├── 02_run_contract_pass.png    # 采购合同校验通过 + 财务表格截图
│       └── 03_run_reimburse_alert.png  # 报销单 300 元差额 + 缺发票号风控预警截图
└── 03_copywriting_compliance/
    ├── WORKFLOW_BLUEPRINT.md
    ├── banned_words.json
    ├── sample_viral_post.txt
    ├── sample_product_brief.txt
    ├── copywriting_compliance.yml      # [搭建后导出] Dify 工作流 DSL
    └── screenshots/                    # [搭建后归档]
        ├── 01_canvas_overview.png      # 画布完整拓扑图
        ├── 02_run_violation_rewrite.png# 初检命中违禁词 → 合规改写 → 复检 0 违禁截图
        └── 03_run_clean_direct.png     # 零违禁直出快速通道截图
```

### 3. 截图质量建议
- 浏览器缩放保持 `100%`，画布点击「自适应视图（Fit View）」使所有节点和连线清晰可读；
- 运行结果截图尽量同时展示左侧「追踪（Trace）」节点耗时/分支高亮与右侧最终输出内容，以充分体现工程可观测性。
