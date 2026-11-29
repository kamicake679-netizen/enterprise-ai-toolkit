# 02 合同与发票/报销单智能抽取稽核工作流 — Dify 保姆级搭建指南

## 一、业务场景与设计思路

- **业务痛点**：财务与法务每天要人工核对大量采购合同、发票与报销单，将非结构化文本录入 ERP，同时排查“明细加总与总价不符”“税额计算错误”“付款比例不等于 100%”“缺少发票号/信用代码”等隐蔽风控问题。
- **架构亮点（LLM 抽取 + Python 确定性算术校验）**：
  - 大模型擅长阅读非结构化合同与单据，但**严禁直接信任大模型的算术心算能力**。
  - 本工作流采用 **「LLM 结构化提取 → Python 代码节点精确算术与合规核验 → IF/ELSE 分流」** 的工业级范式：
    - 校验全部通过 → 直接输出规范的**财务入账 Markdown 表格 + 结构化 JSON**；
    - 任意一项不通过 → 阻断入账并输出**风控预警报告**（精确指出差额金额与缺失字段）。

---

## 二、工作流拓扑图

```mermaid
flowchart LR
    Start["开始<br/>(doc_type, raw_document)"] --> N1["LLM 节点<br/>关键字段与明细结构化抽取"]
    N1 --> N2["代码执行节点<br/>金额一致性 + 付款节点 + 必填项校验"]
    N2 --> N3{"条件分支<br/>audit_status == 'pass'?"}
    N3 -- "IF (pass)" --> EndPass["结束节点 A<br/>输出财务入账表格与 JSON"]
    N3 -- "ELSE (alert)" --> EndAlert["结束节点 B<br/>输出风控预警报告"]
```

---

## 三、逐节点配置明细

### 节点 1：开始（Start）

在 Dify 画布的「开始」节点添加以下 **2 个输入变量**：

| 变量名 | 显示名称 | 字段类型 | 是否必填 | 选项 / 说明 |
| --- | --- | --- | --- | --- |
| `doc_type` | 单据类型 | 下拉选项（Select） | 是 | 选项：`contract`（采购合同）、`reimbursement`（费用报销单） |
| `raw_document` | 单据原文内容 | 段落（Paragraph） | 是 | 粘贴 `sample_contract.txt` 或 `sample_reimbursement.txt` 全文 |

---

### 节点 2：LLM 节点 — 关键字段与明细抽取

- **节点名称**：`LLM_单据字段抽取`
- **模型选择**：硅基流动 `deepseek-ai/DeepSeek-V3`
- **模型参数**：`Temperature = 0.05`、`Top P = 0.8`、`Max Tokens = 2048`
- **SYSTEM 提示词（直接复制）**：

```text
你是一位专业的企业财务与法务单据抽取专家。请从用户提供的原始文本（采购合同或费用报销单）中，逐字忠实地抽取关键字段。

核心原则：
1. 必须原样提取原文中申报的总金额与各项明细金额，严禁自行修正原文中的算术错误（即使发现加总不对，也必须如实保留原文数值，供下游校验程序核查）。
2. 所有金额字段必须输出纯数字（float，去掉千分位逗号和币种符号）；缺失的文本字段填空字符串 ""，缺失的数字字段填 null。
3. 若发票号写着“暂未开具”“后补”“无”等非正式发票编号，invoice_no 必须置为空字符串 ""。
4. 严格输出纯 JSON，禁止包含 Markdown 代码块或任何解释文字。

输出 JSON Schema：
{
  "doc_type": "contract 或 reimbursement",
  "doc_no": "合同编号或报销单号",
  "doc_date": "YYYY-MM-DD",
  "party_a_or_applicant": "甲方名称或报销申请人",
  "party_b_or_cost_center": "乙方名称或成本中心",
  "tax_id": "乙方统一社会信用代码（报销单可为空）",
  "bank_account": "收款银行账号",
  "currency": "CNY",
  "declared_total_amount": 0.0,
  "amount_without_tax": null,
  "tax_amount": null,
  "items": [
    {
      "name": "标的物或费用项目名称",
      "category": "类别（如硬件器件/云服务费/差旅住宿）",
      "supplier": "供应商名称（合同可填乙方名称）",
      "quantity": 1,
      "unit_price": 0.0,
      "subtotal": 0.0,
      "invoice_no": "发票号码（合同可为空）"
    }
  ],
  "payment_milestones": [
    {
      "stage": "期数名称（报销单返回空数组 []）",
      "ratio_percent": 30.0,
      "amount": 0.0,
      "trigger_condition": "触发条件"
    }
  ]
}
```

- **USER 提示词（直接复制）**：

```text
【单据类型】：{{#start.doc_type#}}

【单据原文】：
{{#start.raw_document#}}
```

---

### 节点 3：代码执行节点 — 金额一致性与必填项稽核

- **节点名称**：`Code_财务稽核与表格生成`
- **运行环境**：Python 3
- **输入变量映射**：
  - `extracted_json` ← `LLM_单据字段抽取.text`（String）
  - `doc_type` ← `开始.doc_type`（String）
- **输出变量声明（必须在节点右侧逐项声明类型）**：
  - `audit_status`：`String`（`"pass"` 或 `"alert"`）
  - `finance_markdown`：`String`（通过时的财务入账表格）
  - `risk_alert_report`：`String`（异常时的风控预警报告）
  - `normalized_json`：`String`（标准化后的结构化 JSON）

- **Python 源码（直接复制）**：

```python
import json
import re


TOLERANCE = 0.02  # 允许 2 分钱浮点/四舍五入容差


def _parse_llm_json(raw_text: str) -> dict:
    text = (raw_text or "").strip()
    fence = "`" * 3
    fence_match = re.search(rf"{fence}(?:json)?\s*([\s\S]*?){fence}", text)
    if fence_match:
        text = fence_match.group(1).strip()
    return json.loads(text)


def _to_float(val, default=None):
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[,，￥¥元\s]", "", str(val))
    try:
        return float(cleaned)
    except ValueError:
        return default


def _build_finance_markdown(data: dict, doc_type: str, items_sum: float) -> str:
    doc_label = "采购合同" if doc_type == "contract" else "费用报销单"
    lines = [
        f"## ✅ 财务稽核通过 — {doc_label}入账凭证表",
        "",
        "| 核心字段 | 抽取结果 |",
        "| --- | --- |",
        f"| 单据编号 | `{data.get('doc_no', '')}` |",
        f"| 单据日期 | {data.get('doc_date', '')} |",
        f"| 甲方 / 申请人 | {data.get('party_a_or_applicant', '')} |",
        f"| 乙方 / 成本中心 | {data.get('party_b_or_cost_center', '')} |",
        f"| 收款账号 | `{data.get('bank_account', '')}` |",
        f"| 核验总金额（{data.get('currency', 'CNY')}） | **¥{items_sum:,.2f}** |",
        "",
        "### 费用 / 标的明细",
        "",
        "| 序号 | 项目名称 | 类别 | 数量 | 单价 | 小计（元） | 发票号 |",
        "| --- | --- | --- | ---: | ---: | ---: | --- |",
    ]
    for idx, item in enumerate(data.get("items", []), start=1):
        qty = _to_float(item.get("quantity"), 1.0)
        price = _to_float(item.get("unit_price"), 0.0)
        sub = _to_float(item.get("subtotal"), 0.0)
        inv = item.get("invoice_no") or "-"
        lines.append(
            f"| {idx} | {item.get('name', '')} | {item.get('category', '')} "
            f"| {qty:g} | {price:,.2f} | {sub:,.2f} | `{inv}` |"
        )

    milestones = data.get("payment_milestones") or []
    if milestones:
        lines.extend([
            "",
            "### 合同付款节点",
            "",
            "| 节点 | 比例 | 应付金额（元） | 触发条件 |",
            "| --- | ---: | ---: | --- |",
        ])
        for m in milestones:
            ratio = _to_float(m.get("ratio_percent"), 0.0)
            amt = _to_float(m.get("amount"), 0.0)
            lines.append(
                f"| {m.get('stage', '')} | {ratio:g}% | {amt:,.2f} | {m.get('trigger_condition', '')} |"
            )

    return "\n".join(lines)


def main(extracted_json: str, doc_type: str) -> dict:
    try:
        data = _parse_llm_json(extracted_json)
    except Exception as exc:
        return {
            "audit_status": "alert",
            "finance_markdown": "",
            "risk_alert_report": f"## 🚨 风控预警：单据 JSON 解析失败\n\n- 错误详情：`{exc}`",
            "normalized_json": "{}",
        }

    effective_type = (doc_type or data.get("doc_type") or "contract").strip().lower()
    errors = []

    # 1. 通用必填项检查
    required_fields = [
        ("doc_no", "单据编号"),
        ("doc_date", "单据日期"),
        ("party_a_or_applicant", "甲方 / 申请人"),
        ("bank_account", "收款银行账号"),
    ]
    for key, label in required_fields:
        if not str(data.get(key) or "").strip():
            errors.append(f"【必填缺失】缺少「{label}」（字段 `{key}` 为空）")

    declared_total = _to_float(data.get("declared_total_amount"))
    if declared_total is None or declared_total <= 0:
        errors.append("【金额异常】申报总金额缺失或非正数")
        declared_total = 0.0

    # 2. 明细金额一致性校验
    items = data.get("items") or []
    if not items:
        errors.append("【明细缺失】未抽取到任何费用或采购明细项")
        items_sum = 0.0
    else:
        items_sum = 0.0
        for idx, item in enumerate(items, start=1):
            name = item.get("name") or f"第{idx}项"
            sub = _to_float(item.get("subtotal"))
            qty = _to_float(item.get("quantity"))
            unit_price = _to_float(item.get("unit_price"))
            if sub is None or sub <= 0:
                errors.append(f"【明细金额异常】「{name}」小计金额无效")
                continue
            items_sum += sub

            # 合同存在数量和单价时校验：数量 × 单价 == 小计
            if qty is not None and unit_price is not None and unit_price > 0:
                calc_sub = round(qty * unit_price, 2)
                if abs(calc_sub - sub) > TOLERANCE:
                    errors.append(
                        f"【单价乘积不符】「{name}」：{qty:g} × {unit_price:,.2f} = {calc_sub:,.2f}，"
                        f"但单据小计为 {sub:,.2f}"
                    )

            # 报销单强制校验每条明细必须有正式发票号
            if effective_type == "reimbursement":
                inv_no = str(item.get("invoice_no") or "").strip()
                if not inv_no or len(inv_no) < 8:
                    errors.append(f"【票据缺失】报销项「{name}」缺少有效发票号码（当前：`{inv_no or '空'}`）")

        items_sum = round(items_sum, 2)
        if declared_total > 0 and abs(items_sum - declared_total) > TOLERANCE:
            diff = round(declared_total - items_sum, 2)
            errors.append(
                f"【总额账实不符】明细实际加总 ¥{items_sum:,.2f}，但申报总金额为 ¥{declared_total:,.2f}，"
                f"差额 {diff:+,.2f} 元"
            )

    # 3. 含税 / 未税 / 税额一致性校验（若三者均有值）
    amt_no_tax = _to_float(data.get("amount_without_tax"))
    tax_amt = _to_float(data.get("tax_amount"))
    if amt_no_tax is not None and tax_amt is not None and declared_total > 0:
        if abs((amt_no_tax + tax_amt) - declared_total) > TOLERANCE:
            errors.append(
                f"【税额加总不符】未税金额 ¥{amt_no_tax:,.2f} + 税额 ¥{tax_amt:,.2f} "
                f"≠ 含税总额 ¥{declared_total:,.2f}"
            )

    # 4. 采购合同专属校验：信用代码 + 付款节点比例与金额之和
    if effective_type == "contract":
        if not str(data.get("tax_id") or "").strip():
            errors.append("【资质缺失】采购合同缺少乙方统一社会信用代码")
        milestones = data.get("payment_milestones") or []
        if milestones:
            ratio_sum = round(sum(_to_float(m.get("ratio_percent"), 0.0) for m in milestones), 2)
            amt_sum = round(sum(_to_float(m.get("amount"), 0.0) for m in milestones), 2)
            if abs(ratio_sum - 100.0) > TOLERANCE:
                errors.append(f"【付款比例异常】各期付款比例之和为 {ratio_sum:g}%，不等于 100%")
            if declared_total > 0 and abs(amt_sum - declared_total) > TOLERANCE:
                errors.append(
                    f"【付款节点金额异常】各期应付金额之和 ¥{amt_sum:,.2f} ≠ 合同总额 ¥{declared_total:,.2f}"
                )

    normalized_json = json.dumps(data, ensure_ascii=False, indent=2)
    if not errors:
        return {
            "audit_status": "pass",
            "finance_markdown": _build_finance_markdown(data, effective_type, items_sum),
            "risk_alert_report": "",
            "normalized_json": normalized_json,
        }

    alert_lines = [
        "## 🚨 财务风控预警报告（已阻断自动入账）",
        "",
        f"- **单据编号**：`{data.get('doc_no') or '缺失'}`",
        f"- **单据类型**：`{effective_type}`",
        f"- **申请人 / 甲方**：{data.get('party_a_or_applicant') or '缺失'}",
        f"- **异常项数量**：{len(errors)} 项",
        "",
        "### 拦截原因清单",
        "",
    ]
    for idx, err in enumerate(errors, start=1):
        alert_lines.append(f"{idx}. {err}")
    alert_lines.extend([
        "",
        "> **处理建议**：请退回经办人核对原始凭证与发票号，修正后重新提交审批。",
    ])

    return {
        "audit_status": "alert",
        "finance_markdown": "",
        "risk_alert_report": "\n".join(alert_lines),
        "normalized_json": normalized_json,
    }
```

---

### 节点 4：条件分支（IF / ELSE）

- **IF 条件**：`Code_财务稽核与表格生成.audit_status` **等于（is）** `pass`
  - **走向**：连接至 `结束节点 A（财务入账输出）`
- **ELSE**：其余情况（即 `alert`）
  - **走向**：连接至 `结束节点 B（风控预警输出）`

---

### 节点 5：结束节点配置

- **结束节点 A（`End_财务入账`）**，输出变量：
  - `audit_status` ← `Code_财务稽核与表格生成.audit_status`
  - `finance_markdown` ← `Code_财务稽核与表格生成.finance_markdown`
  - `normalized_json` ← `Code_财务稽核与表格生成.normalized_json`
- **结束节点 B（`End_风控预警`）**，输出变量：
  - `audit_status` ← `Code_财务稽核与表格生成.audit_status`
  - `risk_alert_report` ← `Code_财务稽核与表格生成.risk_alert_report`
  - `normalized_json` ← `Code_财务稽核与表格生成.normalized_json`

---

## 四、测试素材预期结果对照表

| 测试用例 | 输入文件 | `doc_type` | 预期路由分支 | 预期核心输出 |
| --- | --- | --- | --- | --- |
| 正例（账实一致） | `sample_contract.txt` | `contract` | `IF (pass)` | 3 项标的乘积与总价（`¥315,000.00`）、未税+税额、3 期付款比例（`30%+50%+20%=100%`）与金额全部一致，输出完整财务入账 Markdown 表格 |
| 反例（风控拦截） | `sample_reimbursement.txt` | `reimbursement` | `ELSE (alert)` | 精准命中 **2 项风控异常**：① 明细加总 `¥6,540.00` 与申报总额 `¥6,840.00` 差额 `+300.00` 元；② 高铁车票缺少有效发票号码，阻断入账并输出风控预警报告 |
