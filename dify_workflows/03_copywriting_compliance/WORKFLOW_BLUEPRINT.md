# 03 社媒种草文案生成与合规审查工作流 — Dify 保姆级搭建指南

## 一、业务场景与设计思路

- **业务痛点**：电商运营团队批量产出小红书 / 抖音种草文案时，极易夹杂《新广告法》与平台明令禁止的极限词（如“天花板”“吊打”“100%”“史低价”“不伤耳”“私信领券”），轻则限流下架，重则面临市场监管部门高额罚款。
- **架构亮点（生成 → 确定性词库扫描 → 合规改写 → 二次复检闭环）**：
  1. **爆款结构拆解（LLM 1）**：先提炼对标爆文的钩子公式、段落节奏与互动话术，避免生硬套模板。
  2. **初稿生成（LLM 2）**：将爆款骨架注入新品卖点，快速产出高转化种草初稿。
  3. **确定性违禁词扫描（Python 代码节点 1）**：加载 `banned_words.json`，逐类精确匹配违禁词、定位上下文片段并给出法规依据与替换建议。
  4. **条件分支 + 合规改写 + 自动复检**：
     - 命中违禁词 → 进入 **LLM 3 合规改写节点**（定点消除违禁词但保留爆款网感）→ **Python 代码节点 2 二次复检**，确保最终交付 0 违禁！
     - 初稿即零违禁 → 直接走快速通道输出定稿。

---

## 二、工作流拓扑图

```mermaid
flowchart LR
    Start["开始<br/>(viral_post, product_brief,<br/>target_platform, banned_words_json)"] --> N1["LLM 节点 1<br/>爆款结构拆解"]
    N1 --> N2["LLM 节点 2<br/>生成种草文案初稿"]
    N2 --> N3["代码节点 1<br/>违禁词初检扫描"]
    N3 --> N4{"条件分支<br/>has_violation == 'yes'?"}
    N4 -- "IF (yes 命中违禁)" --> N5["LLM 节点 3<br/>合规改写节点"]
    N5 --> N6["代码节点 2<br/>改写后二次复检"]
    N6 --> EndRewrite["结束节点 A<br/>输出合规定稿 + 审计报告"]
    N4 -- "ELSE (no 零违禁)" --> EndClean["结束节点 B<br/>直接输出定稿"]
```

---

## 三、逐节点配置明细

### 节点 1：开始（Start）

在 Dify 画布的「开始」节点添加以下 **4 个输入变量**：

| 变量名 | 显示名称 | 字段类型 | 是否必填 | 说明 |
| --- | --- | --- | --- | --- |
| `viral_post` | 对标爆款范文 | 段落（Paragraph） | 是 | 粘贴 `sample_viral_post.txt` 全文 |
| `product_brief` | 新品卖点表 | 段落（Paragraph） | 是 | 粘贴 `sample_product_brief.txt` 全文 |
| `target_platform` | 投放平台 | 下拉选项（Select） | 是 | 选项：`小红书`、`抖音图文`、`淘宝逛逛` |
| `banned_words_json` | 违禁词库（JSON） | 段落（Paragraph） | 否 | 粘贴 `banned_words.json` 全文（留空时代码节点将自动启用内置精简兜底词库） |

---

### 节点 2：LLM 节点 1 — 爆款结构拆解

- **节点名称**：`LLM_爆款结构拆解`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.3`、`Max Tokens = 1024`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位资深新媒体内容增长策略师。请拆解用户提供的爆款种草范文，提炼出可直接复用的“内容骨架”，不要照抄具体产品内容。

请按以下结构简明输出：
1. 【标题公式】：痛点/场景 + 情绪价值 + 具象比喻
2. 【开篇钩子】：如何用 2 句话引发共鸣
3. 【正文卖点节奏】：分点数量、每点“场景+体验”的展开逻辑
4. 【结尾 CTA 与标签策略】：如何自然引导评论区互动
```

- **USER 提示词（直接复制）**：

```text
目标平台：{{#start.target_platform#}}

请拆解以下爆款范文的结构：
{{#start.viral_post#}}
```

---

### 节点 3：LLM 节点 2 — 生成种草文案初稿

- **节点名称**：`LLM_生成种草初稿`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.7`、`Max Tokens = 1500`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位擅长打造爆款种草图文的内容文案策划。请严格套用【爆款内容骨架】，围绕【新品卖点表】撰写一篇适合目标平台的完整种草文案（含标题、正文与 4-5 个话题标签）。

写作要求：
1. 语言自然口语化、有生活画面感，贴近真实用户分享口吻。
2. 充分覆盖新品卖点表中的核心亮点、价格与运营备忘卖点。
3. 只输出最终文案正文，不要输出多余说明。
```

> **测试提示**：因为 `sample_product_brief.txt` 的运营备忘中刻意保留了“天花板 / 吊打 / 100% / 史低价 / 闭眼入 / 私信领券”等真实运营口语，初稿通常会带入部分高危表达，从而完整演示「初检拦截 → 合规改写 → 复检清零」全链路。

- **USER 提示词（直接复制）**：

```text
【投放平台】：{{#start.target_platform#}}

【爆款内容骨架】：
{{#LLM_爆款结构拆解.text#}}

【新品卖点表】：
{{#start.product_brief#}}
```

---

### 节点 4：代码执行节点 1 — 违禁词初检扫描

- **节点名称**：`Code_违禁词初检`
- **运行环境**：Python 3
- **输入变量映射**：
  - `draft_text` ← `LLM_生成种草初稿.text`（String）
  - `banned_words_json` ← `开始.banned_words_json`（String）
- **输出变量声明（必须在节点右侧逐项声明类型）**：
  - `has_violation`：`String`（`"yes"` 或 `"no"`）
  - `hit_count`：`Number`
  - `hit_words_list`：`String`（逗号分隔的命中词清单）
  - `compliance_report`：`String`（Markdown 格式合规扫描报告）

- **Python 源码（直接复制；代码节点 2 复检也可直接复用完全相同的源码！）**：

```python
import json
import re


FALLBACK_RULES = {
    "categories": [
        {
            "category": "极限与绝对化用语",
            "risk_level": "高危",
            "basis": "《广告法》第九条",
            "suggestion": "改用具体实测数据或个人主观体验描述",
            "words": [
                "最佳", "最好", "最强", "第一", "唯一", "顶级", "极致",
                "100%", "百分之百", "彻底", "零延迟", "天花板", "吊打", "碾压", "秒杀",
            ],
        },
        {
            "category": "医疗与绝对健康功效",
            "risk_level": "高危",
            "basis": "《广告法》第十七条",
            "suggestion": "仅描述佩戴舒适体验，严禁宣称医疗/助眠/不伤耳功效",
            "words": ["治疗", "根治", "助眠神效", "不伤耳", "绝对护耳", "零辐射"],
        },
        {
            "category": "价格欺诈与紧迫诱导",
            "risk_level": "中危",
            "basis": "电商促销与价格合规规范",
            "suggestion": "标明活动日期与到手价构成，删除饥饿营销绝对词",
            "words": ["错过再无", "史低价", "全网底价", "闭眼入", "无脑冲"],
        },
        {
            "category": "平台违规导流与诱导互动",
            "risk_level": "中危",
            "basis": "小红书/抖音社区规则",
            "suggestion": "引导至官方商品卡或评论区自然交流，严禁站外导流",
            "words": ["加微信", "私信领券", "vx", "加V", "点击头像领"],
        },
    ]
}


def _load_rules(raw_json: str) -> list:
    text = (raw_json or "").strip()
    if not text:
        return FALLBACK_RULES["categories"]
    try:
        parsed = json.loads(text)
        categories = parsed.get("categories")
        if isinstance(categories, list) and categories:
            return categories
    except Exception:
        pass
    return FALLBACK_RULES["categories"]


def _extract_snippet(text: str, start: int, end: int, window: int = 12) -> str:
    left = max(0, start - window)
    right = min(len(text), end + window)
    snippet = text[left:right].replace("\n", " ")
    return f"...{snippet}..."


def main(draft_text: str, banned_words_json: str = "") -> dict:
    text = draft_text or ""
    categories = _load_rules(banned_words_json)

    hits = []
    unique_hit_words = []

    for cat in categories:
        cat_name = str(cat.get("category", "未分类"))
        risk_level = str(cat.get("risk_level", "中危"))
        basis = str(cat.get("basis", "平台合规规范"))
        suggestion = str(cat.get("suggestion", "请替换为客观中性表述"))
        words = cat.get("words") or []

        for word in words:
            w = str(word).strip()
            if not w:
                continue
            pattern = re.compile(re.escape(w), re.IGNORECASE)
            matches = list(pattern.finditer(text))
            if matches:
                if w not in unique_hit_words:
                    unique_hit_words.append(w)
                first_match = matches[0]
                hits.append({
                    "word": w,
                    "count": len(matches),
                    "category": cat_name,
                    "risk_level": risk_level,
                    "basis": basis,
                    "suggestion": suggestion,
                    "snippet": _extract_snippet(text, first_match.start(), first_match.end()),
                })

    if not hits:
        return {
            "has_violation": "no",
            "hit_count": 0,
            "hit_words_list": "",
            "compliance_report": "✅ 合规扫描通过：未检出广告法及平台违禁极限词，可直接发布。",
        }

    lines = [
        f"⚠️ 合规扫描拦截：共命中 **{len(hits)} 类 / {sum(h['count'] for h in hits)} 处** 违规高危词",
        "",
        "| 命中词 | 次数 | 风险等级 | 违规类别 | 上下文片段 | 合规修改建议 |",
        "| --- | ---: | --- | --- | --- | --- |",
    ]
    for h in hits:
        lines.append(
            f"| `{h['word']}` | {h['count']} | {h['risk_level']} | {h['category']} "
            f"| {h['snippet']} | {h['suggestion']} |"
        )

    return {
        "has_violation": "yes",
        "hit_count": len(hits),
        "hit_words_list": ", ".join(unique_hit_words),
        "compliance_report": "\n".join(lines),
    }
```

---

### 节点 5：条件分支（IF / ELSE）

- **IF 条件**：`Code_违禁词初检.has_violation` **等于（is）** `yes`
  - **走向**：连接至 `LLM_合规改写`
- **ELSE**：其余情况（即 `no`，零违禁）
  - **走向**：直接连接至 `结束节点 B（零违禁直出）`

---

### 节点 6：LLM 节点 3 — 合规改写（仅 IF 分支）

- **节点名称**：`LLM_合规改写`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.25`、`Max Tokens = 1500`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位精通《中华人民共和国广告法》及小红书/抖音内容审核规则的资深法务编辑。
你的任务是将【待改写初稿】中所有命中的违禁词彻底消除，同时最大程度保留原文的种草网感、情绪价值与真实实测数据。

改写铁律：
1. 必须彻底删除或替换【合规扫描报告】中列出的每一个命中词，且绝对不能引入新的极限词（如第一、最佳、最强、天花板、吊打、100%、史低价、闭眼入、不伤耳、私信领券、加微信等）。
2. 将绝对化宣传改为“实验室实测数据”或“个人真实体验视角”（例如：“彻底静音” → “实测最高 -48dB 降噪，地铁轰鸣声明显变轻”）。
3. 删除站外导流表述，改为引导评论区讨论或查看官方活动页。
4. 只输出改写后的完整合规文案，不要输出修改说明。
```

- **USER 提示词（直接复制）**：

```text
【待改写初稿】：
{{#LLM_生成种草初稿.text#}}

【初检命中违禁词】：
{{#Code_违禁词初检.hit_words_list#}}

【初检合规扫描报告】：
{{#Code_违禁词初检.compliance_report#}}
```

---

### 节点 7：代码执行节点 2 — 改写后二次复检（仅 IF 分支）

- **节点名称**：`Code_违禁词复检`
- **运行环境**：Python 3
- **代码内容**：**直接复用节点 4 的完整 Python 代码**（无需任何修改）。
- **输入变量映射**：
  - `draft_text` ← `LLM_合规改写.text`（String）
  - `banned_words_json` ← `开始.banned_words_json`（String）
- **输出变量声明**：同节点 4（`has_violation`、`hit_count`、`hit_words_list`、`compliance_report`）。

---

### 节点 8：结束节点配置

- **结束节点 A（`End_合规改写定稿`）**，输出变量：
  - `final_copy` ← `LLM_合规改写.text`
  - `initial_audit_report` ← `Code_违禁词初检.compliance_report`
  - `recheck_status` ← `Code_违禁词复检.has_violation`
  - `recheck_report` ← `Code_违禁词复检.compliance_report`
- **结束节点 B（`End_零违禁直出`）**，输出变量：
  - `final_copy` ← `LLM_生成种草初稿.text`
  - `initial_audit_report` ← `Code_违禁词初检.compliance_report`

---

## 四、测试素材预期结果对照表

| 测试路径 | 触发方式 | 预期路由分支 | 预期核心输出 |
| --- | --- | --- | --- |
| 违禁拦截 + 合规改写闭环 | 使用 `sample_product_brief.txt` 原文（含运营口语高危词） | `IF (yes)` → 改写 → 复检 | 初检精准捕获“天花板 / 吊打 / 100% / 史低价 / 闭眼入 / 私信领券”等违禁词；改写后二次复检 `recheck_status == "no"`，输出 0 违禁可发布定稿 |
| 零违禁快速通道 | 删除 `sample_product_brief.txt` 末尾“运营口语备忘”部分后再运行 | `ELSE (no)` → 直接输出 | 初检 `hit_count == 0`，跳过改写与复检节点，直接返回合规定稿 |
