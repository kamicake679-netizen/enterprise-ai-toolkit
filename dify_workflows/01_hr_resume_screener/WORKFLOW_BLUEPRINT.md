# 01 HR 简历智能初筛工作流 — Dify 保姆级搭建指南

## 一、业务场景与设计思路

- **业务痛点**：技术岗位招聘旺季每天收到数百份简历，HR 手动初筛耗时耗力且难以判断技术栈真伪；若直接把所有简历交给大模型深度打分并出面试题，不仅 Token 成本高，且容易受简历“吹水”干扰。
- **架构亮点（漏斗式降本设计）**：
  1. **结构化提取（LLM）**：先以低温度抽取候选人硬性指标（学历、工作年限、核心技能命中情况）。
  2. **确定性规则硬过滤（Python 代码节点 + IF/ELSE）**：用纯代码校验学历、年限、必备技能阈值，**不满足硬门槛的简历直接走快速淘汰分支**，零消耗下游深度评估 Token。
  3. **多维深度打分与定制面试题（LLM）**：仅对通过硬过滤的候选人进行 4 维度加权打分，输出标准 JSON（匹配分、核心优势、风险点、5 道紧扣简历细节的定制面试题）。

---

## 二、工作流拓扑图

```mermaid
flowchart LR
    Start["开始<br/>(jd_text, resume_text, min_years, required_skills)"] --> N1["LLM 节点 1<br/>简历硬指标结构化提取"]
    N1 --> N2["代码执行节点<br/>硬指标规则校验"]
    N2 --> N3{"条件分支<br/>hard_filter_passed == 'pass'?"}
    N3 -- "IF (pass)" --> N4["LLM 节点 2<br/>多维打分 + 5道定制面试题"]
    N4 --> EndPass["结束节点 A<br/>输出录用评估 JSON"]
    N3 -- "ELSE (reject)" --> EndReject["结束节点 B<br/>输出快速淘汰报告"]
```

---

## 三、逐节点配置明细

### 节点 1：开始（Start）

在 Dify 画布的「开始」节点添加以下 **4 个输入变量**：

| 变量名 | 显示名称 | 字段类型 | 是否必填 | 默认值 / 说明 |
| --- | --- | --- | --- | --- |
| `jd_text` | 岗位说明书（JD） | 段落（Paragraph） | 是 | 粘贴 `sample_jd.md` 全文 |
| `resume_text` | 候选人简历 | 段落（Paragraph） | 是 | 粘贴 `sample_resume_good.md` 或 `sample_resume_weak.md` |
| `min_years` | 最低工作年限 | 数字（Number） | 是 | 默认填 `2` |
| `required_skills` | 必备核心技能（逗号分隔） | 文本（Short Text） | 是 | 默认填 `Python,LLM,RAG,SQL` |

---

### 节点 2：LLM 节点 1 — 简历要点与硬指标提取

- **节点名称**：`LLM_简历硬指标提取`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.1`、`Top P = 0.8`、`Max Tokens = 1024`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位严谨的技术招聘数据提取专家。你的唯一任务是从候选人简历中客观提取结构化信息，严禁编造、严禁过度脑补。

请严格按以下 JSON 格式输出，不要输出任何 Markdown 标记或额外解释文字：
{
  "candidate_name": "候选人姓名，未知填'未知'",
  "education_level": "从以下枚举中严格选一个：博士 / 硕士 / 本科 / 大专 / 高中及以下 / 未知",
  "major": "专业名称，未知填'未知'",
  "work_years": 0.0,
  "has_python_production_exp": false,
  "has_llm_dev_exp": false,
  "extracted_skills": ["从简历中提取的实际掌握技术栈，仅包含有项目或工作经历佐证的技能，不含仅'了解/日常使用ChatGPT'"],
  "key_projects_summary": ["用1-2句话概括最重要的项目经历，最多3条"],
  "extraction_notes": "对年限计算或技能真实性的客观备注"
}

判定规则：
1. work_years 为数字类型（保留1位小数），仅统计毕业后的正式全职工作年限，不含在校学习时间。
2. 仅使用过网页版 ChatGPT/Kimi 写文案，不算具备 LLM 应用开发经验（has_llm_dev_exp 必须为 false）。
3. 仅看过入门视频或写过简单脚本，不算具备 Python 生产开发经验（has_python_production_exp 必须为 false）。
```

- **USER 提示词（直接复制，并在 Dify 中通过 `/` 插入对应变量）**：

```text
请提取以下候选人简历的硬指标信息：

【岗位要求参考】
{{#start.jd_text#}}

【候选人简历】
{{#start.resume_text#}}
```

---

### 节点 3：代码执行节点 — 硬指标规则过滤

- **节点名称**：`Code_硬指标过滤`
- **运行环境**：Python 3
- **输入变量映射**：
  - `extracted_json` ← `LLM_简历硬指标提取.text`（String）
  - `min_years` ← `开始.min_years`（Number）
  - `required_skills` ← `开始.required_skills`（String）
- **输出变量声明（必须在节点右侧逐项声明类型）**：
  - `hard_filter_passed`：`String`（`"pass"` 或 `"reject"`）
  - `reject_reasons`：`String`
  - `candidate_name`：`String`
  - `matched_skills_summary`：`String`
  - `clean_extracted_json`：`String`

- **Python 源码（直接复制）**：

```python
import json
import re


EDUCATION_RANK = {
    "博士": 5,
    "硕士": 4,
    "本科": 3,
    "大专": 2,
    "高中及以下": 1,
    "未知": 0,
}


def _parse_llm_json(raw_text: str) -> dict:
    """兼容去除 LLM 可能附带的 Markdown 代码块围栏后解析 JSON。"""
    text = (raw_text or "").strip()
    fence = "`" * 3
    fence_match = re.search(rf"{fence}(?:json)?\s*([\s\S]*?){fence}", text)
    if fence_match:
        text = fence_match.group(1).strip()
    return json.loads(text)


def main(extracted_json: str, min_years: float, required_skills: str) -> dict:
    try:
        profile = _parse_llm_json(extracted_json)
    except Exception as exc:
        return {
            "hard_filter_passed": "reject",
            "reject_reasons": f"简历结构化解析失败：{exc}",
            "candidate_name": "未知",
            "matched_skills_summary": "解析异常",
            "clean_extracted_json": "{}",
        }

    reasons = []
    candidate_name = str(profile.get("candidate_name", "未知"))
    edu = str(profile.get("education_level", "未知"))
    work_years = float(profile.get("work_years", 0) or 0)
    has_python = bool(profile.get("has_python_production_exp", False))
    has_llm = bool(profile.get("has_llm_dev_exp", False))
    extracted_skills = [str(s).strip() for s in profile.get("extracted_skills", []) if str(s).strip()]

    # 1. 学历门槛校验：要求本科及以上
    if EDUCATION_RANK.get(edu, 0) < EDUCATION_RANK["本科"]:
        reasons.append(f"学历不满足硬性要求（当前：{edu}，要求：本科及以上）")

    # 2. 工作年限校验
    min_years_val = float(min_years or 0)
    if work_years < min_years_val:
        reasons.append(f"工作年限不足（当前：{work_years:.1f} 年，要求：≥ {min_years_val:.1f} 年）")

    # 3. 核心工程能力校验
    if not has_python:
        reasons.append("缺少 Python 生产级后端或工程开发经验")
    if not has_llm:
        reasons.append("缺少 LLM 应用开发实战经验（仅日常对话使用不计入）")

    # 4. 必备技能关键词命中率校验（至少命中 50%）
    req_list = [s.strip() for s in (required_skills or "").split(",") if s.strip()]
    skills_blob = " ".join(extracted_skills).lower()
    matched = [s for s in req_list if s.lower() in skills_blob]
    missing = [s for s in req_list if s.lower() not in skills_blob]
    hit_ratio = (len(matched) / len(req_list)) if req_list else 1.0

    if hit_ratio < 0.5:
        reasons.append(
            f"必备核心技能命中率过低（命中 {len(matched)}/{len(req_list)}，"
            f"缺失：{', '.join(missing) if missing else '无'}）"
        )

    passed = len(reasons) == 0
    return {
        "hard_filter_passed": "pass" if passed else "reject",
        "reject_reasons": "；".join(reasons) if reasons else "全部硬性指标校验通过",
        "candidate_name": candidate_name,
        "matched_skills_summary": f"命中 {len(matched)}/{len(req_list)}：{', '.join(matched) if matched else '无'}",
        "clean_extracted_json": json.dumps(profile, ensure_ascii=False, indent=2),
    }
```

---

### 节点 4：条件分支（IF / ELSE）

- **IF 条件**：`Code_硬指标过滤.hard_filter_passed` **等于（is）** `pass`
  - **走向**：连接至 `LLM_多维打分与面试题生成`
- **ELSE**：其余情况（即 `reject`）
  - **走向**：直接连接至 `结束节点 B（快速淘汰）`

---

### 节点 5：LLM 节点 2 — 多维打分与定制面试题（仅 IF 分支）

- **节点名称**：`LLM_多维打分与面试题生成`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.2`、`Top P = 0.9`、`Max Tokens = 2500`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位拥有 10 年经验的资深 AI 架构师兼技术面试官。候选人已通过 HR 硬性门槛过滤，请你结合岗位 JD 与简历细节，进行深度技术匹配度评估并定制面试题。

请严格输出合法的 JSON，禁止输出 Markdown 代码块标记或多余前后缀，Schema 如下：
{
  "candidate_name": "候选人姓名",
  "overall_score": 0,
  "recommendation": "强烈推荐面试 / 推荐面试 / 谨慎考虑 / 不推荐",
  "dimension_scores": {
    "tech_stack_match": {"score": 0, "weight": "35%", "comment": "技术栈匹配度简评"},
    "project_depth": {"score": 0, "weight": "30%", "comment": "项目深度与量化成果简评"},
    "engineering_quality": {"score": 0, "weight": "20%", "comment": "工程规范、测试与安全意识简评"},
    "domain_fit": {"score": 0, "weight": "15%", "comment": "业务场景契合度简评"}
  },
  "strengths": [
    "具体优势 1（必须引用简历中的真实项目或量化指标）",
    "具体优势 2",
    "具体优势 3"
  ],
  "risks_and_gaps": [
    "潜在风险或待验证点 1（如缺少某项加分项、或需核实业绩归因）",
    "潜在风险或待验证点 2"
  ],
  "interview_questions": [
    {
      "id": 1,
      "category": "项目深挖 / 架构设计 / 安全风控 / 工程排查 / 业务落地",
      "question": "必须紧扣候选人简历中提到的具体项目或技术栈提问，拒绝八股文",
      "intent": "该题核心考察点",
      "reference_signal": "优秀回答应覆盖的关键要点"
    }
  ]
}

强制约束：
1. overall_score 与各维度 score 均为 0-100 的整数，overall_score 需与加权分基本一致。
2. interview_questions 必须严格包含 5 道题，覆盖不同 category。
3. 严禁虚构简历中未出现的经历。
```

- **USER 提示词（直接复制）**：

```text
【岗位 JD】
{{#start.jd_text#}}

【候选人简历全文】
{{#start.resume_text#}}

【前置结构化提取结果】
{{#Code_硬指标过滤.clean_extracted_json#}}

【技能命中概览】
{{#Code_硬指标过滤.matched_skills_summary#}}
```

---

### 节点 6：结束节点配置

- **结束节点 A（`End_通过评估`）**，输出变量：
  - `status` ← `Code_硬指标过滤.hard_filter_passed`
  - `candidate_name` ← `Code_硬指标过滤.candidate_name`
  - `evaluation_json` ← `LLM_多维打分与面试题生成.text`
- **结束节点 B（`End_硬指标淘汰`）**，输出变量：
  - `status` ← `Code_硬指标过滤.hard_filter_passed`
  - `candidate_name` ← `Code_硬指标过滤.candidate_name`
  - `reject_reasons` ← `Code_硬指标过滤.reject_reasons`
  - `matched_skills_summary` ← `Code_硬指标过滤.matched_skills_summary`

---

## 四、测试素材预期结果对照表

| 测试用例 | 简历文件 | 预期路由分支 | 预期核心输出 |
| --- | --- | --- | --- |
| 正例（高匹配） | `sample_resume_good.md` | `IF (pass)` → 深度评估 | 硬过滤全通过；总分预计 `88 - 95` 分（强烈推荐面试）；生成 5 道围绕 MCP 安全沙箱、BM25+RRF 召回优化、Dify 编排与大表 OOM 治理的定制面试题 |
| 反例（低匹配） | `sample_resume_weak.md` | `ELSE (reject)` → 快速淘汰 | 命中 4 项硬性淘汰原因（大专学历、年限 1 年不足、无 Python 生产经验、无 LLM 开发经验），**跳过 LLM 节点 2**，毫秒级返回结构化淘汰原因 |
