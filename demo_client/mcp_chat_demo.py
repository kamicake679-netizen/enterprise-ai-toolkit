"""独立 MCP Client 端到端多轮 Agent 演示脚本（面试现场一键演示神器）。

架构亮点：
1. 标准 MCP Client：通过官方 `mcp.client.stdio.stdio_client` + `ClientSession`
   拉起本地 `python -m mcp_server.server --transport stdio` 子进程；
2. 动态协议转换：调用 `list_tools()` 动态拉取全部 MCP Tools，自动转换为标准
   OpenAI Function Calling 工具 Schema（零硬编码工具定义）；
3. 多轮 Agent 闭环：基于 `.env` 中的硅基流动（SiliconFlow）OpenAI 兼容接口驱动
   多轮推理与工具调用循环（默认 `max_steps=8`），每步在终端清晰打印：
   「调用的 MCP Tool / 参数 / 返回摘要 / 耗时」；
4. 开箱即用演示模式：
   - `--demo anomaly`：自动排查埋入的退货率飙升、负毛利订单和低库存预警，画图并导出简报；
   - `--demo sales`：月度大盘与渠道营收、广告投放 ROI 与净贡献复盘，画图并导出简报；
   - `--prompt "..."`：任意自定义中文自然语言经营分析指令；
   - `--offline`：可选离线演练开关（无 API Key / 断网现场仍可走通真实 MCP stdio 协议闭环）。

使用示例：
    python demo_client/mcp_chat_demo.py --demo anomaly
    python demo_client/mcp_chat_demo.py --demo sales
    python demo_client/mcp_chat_demo.py --prompt "统计 2026-10 各渠道 GMV 并画柱状图"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

# 确保支持直接 `python demo_client/mcp_chat_demo.py` 运行
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import AsyncOpenAI

from mcp_server.config import load_settings

# ==============================================================================
# 内置演示 Prompt 模板
# ==============================================================================

SYSTEM_PROMPT = """你是一位严谨、高效的企业经营分析与数据风控 AI 顾问，已通过标准 MCP 协议接入企业经营报表服务器（biz-report-mcp）。

工作准则：
1. 所有结论必须严格依据 MCP 工具返回的真实数据，绝不估算、猜测或编造任何数字。
2. 请高效规划工具调用（尽量在 8 步以内完成全部查询、绘图与简报导出）：
   - 可在同一轮并发或精简 SQL 完成核心指标查询；
   - 写 SQL 时务必严格遵守当前目录提供的表名与列名（仅支持只读 SELECT / WITH ... SELECT）；
   - 善用 `generate_report_chart` 产出高清中文商务图表（`bar` / `barh` / `line` / `pie`）；
   - 最后调用 `export_summary_markdown` 将核心发现、Markdown 指标表与图表路径汇总导出为简报。
3. 最终答复用简洁清晰的简体中文呈现管理层执行摘要、量化证据、产出文件路径与可执行改进建议。
"""

DEMO_PROMPTS: dict[str, str] = {
    "anomaly": (
        "请对企业全部经营报表执行一次系统化的跨源异常排查审计，重点核查以下三类风险并产出交付物：\n"
        "1. 退货率飙升排查：按月份、渠道和 SKU 排查退货率明显异常的商品，并关联售后工单表定位主要故障根因与客户满意度；\n"
        "2. 负毛利大额折扣订单排查：找出所有实收金额低于成本（revenue < cost）的异常订单，统计单笔与累计毛利亏损；\n"
        "3. 低库存断货预警排查：找出所有当前库存低于安全库存（current_stock < safety_stock）的 SKU，计算缺口、供应商与补货周期；\n"
        "4. 请至少调用 `generate_report_chart` 生成 2 张高清中文图表（例如低库存预警 SKU 缺口横向条形图、以及异常退货 SKU 售后故障分布或负毛利订单亏损对比图）；\n"
        "5. 最后调用 `export_summary_markdown` 将本次审计结论、核心指标 Markdown 表格与生成的图表导出至 `anomaly_audit_demo_report.md`。"
    ),
    "sales": (
        "请对 2026 年月度销售与 2026-10 各渠道经营表现做一次管理层复盘：\n"
        "1. 统计 2026-07 至 2026-10 每月的订单数、总 GMV（revenue）、总成本、毛利额、毛利率与退货率走势；\n"
        "2. 关联 `monthly_sales_2026__sales_orders` 与 `monthly_sales_2026__channel_budget`，核算 2026-10 各渠道（天猫/抖音/京东/私域）的 GMV、毛利、广告花费（ad_spend）、平台佣金、促销补贴（promo_subsidy）、广告 ROI（GMV / ad_spend）与扣除费用后的净贡献；\n"
        "3. 请至少调用 `generate_report_chart` 生成 2 张高清中文图表（月度 GMV 趋势折线图 `line` + 2026-10 各渠道 GMV 或净贡献对比柱状图 `bar`）；\n"
        "4. 最后调用 `export_summary_markdown` 将核心发现、渠道 ROI 对比表与图表导出至 `monthly_sales_review_demo_report.md`。"
    ),
}


# ==============================================================================
# 终端排版与摘要格式化工具
# ==============================================================================


def _configure_stdio_encoding() -> None:
    """确保 Windows 终端安全输出 UTF-8 中文，避免 GBK 编码崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _supports_color() -> bool:
    return bool(sys.stdout.isatty() and os.environ.get("NO_COLOR") is None)


class ConsolePrinter:
    """简洁高可读性的面试演示终端渲染器。"""

    def __init__(self, use_color: bool | None = None) -> None:
        self.use_color = _supports_color() if use_color is None else use_color

    def _c(self, code: str, text: str) -> str:
        if not self.use_color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def banner(self, title: str, meta: dict[str, Any]) -> None:
        line = "=" * 78
        print(self._c("1;36", line))
        print(self._c("1;36", f"  {title}"))
        print(self._c("1;36", line))
        for k, v in meta.items():
            print(f"  {self._c('1;37', k)}: {v}")
        print(self._c("36", "-" * 78))

    def info(self, msg: str) -> None:
        print(self._c("36", f"[INFO] {msg}"))

    def warn(self, msg: str) -> None:
        print(self._c("33", f"[WARN] {msg}"))

    def error(self, msg: str) -> None:
        print(self._c("1;31", f"[ERROR] {msg}"))

    def step_header(self, step: int, max_steps: int, llm_ms: float | None = None) -> None:
        suffix = f"（LLM 推理耗时: {llm_ms:.0f} ms）" if llm_ms is not None else ""
        print()
        print(self._c("1;35", f"▶ [Step {step}/{max_steps}]{suffix}"))

    def tool_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        summary: str,
        elapsed_ms: float,
        is_error: bool = False,
    ) -> None:
        arg_preview = format_arguments_preview(arguments)
        status_tag = self._c("1;31", "✗ 异常") if is_error else self._c("1;32", "✓ 成功")
        print(f"  ├─ {self._c('1;33', 'MCP Tool')}: {self._c('1;37', tool_name)}  [{status_tag}]")
        print(f"  ├─ {self._c('36', '调用参数')}: {arg_preview}")
        print(f"  ├─ {self._c('32', '返回摘要')}: {summary}")
        print(f"  └─ {self._c('90', '执行耗时')}: {elapsed_ms:.1f} ms")

    def final_answer(
        self,
        content: str,
        total_steps: int,
        total_tool_calls: int,
        total_seconds: float,
        artifacts: list[dict[str, str]],
    ) -> None:
        line = "=" * 78
        print()
        print(self._c("1;32", line))
        print(self._c("1;32", "  最终分析结论（Agent Final Report）"))
        print(self._c("1;32", line))
        print(content.strip())
        print()
        print(self._c("36", "-" * 78))
        print(
            self._c(
                "1;37",
                f"执行统计：共 {total_steps} 轮推理 / {total_tool_calls} 次 MCP 工具调用 / 总耗时 {total_seconds:.2f} s",
            )
        )
        if artifacts:
            print(self._c("1;33", "本次自动产出交付物："))
            for item in artifacts:
                print(f"  - [{item['kind']}] {item['path']}")
        print(self._c("1;32", line))


def _truncate_text(text: str, max_len: int = 180) -> str:
    compact = " ".join(text.split())
    if len(compact) <= max_len:
        return compact
    return compact[: max_len - 3] + "..."


def format_arguments_preview(arguments: dict[str, Any], max_len: int = 220) -> str:
    """将工具调用参数格式化为单行紧凑预览字符串。"""
    if not arguments:
        return "{}"
    cleaned: dict[str, Any] = {}
    for k, v in arguments.items():
        if isinstance(v, str):
            cleaned[k] = _truncate_text(v, max_len=140)
        elif isinstance(v, list) and len(v) > 6:
            cleaned[k] = v[:5] + [f"...(共{len(v)}项)"]
        else:
            cleaned[k] = v
    raw = json.dumps(cleaned, ensure_ascii=False)
    return _truncate_text(raw, max_len=max_len)


def summarize_tool_result(tool_name: str, raw_text: str) -> tuple[str, bool, dict[str, str] | None]:
    """解析 MCP 工具返回的 JSON 文本，提炼终端摘要、错误标志及产出文件信息。"""
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        return _truncate_text(raw_text, 160), False, None

    if not isinstance(payload, dict):
        return _truncate_text(raw_text, 160), False, None

    if payload.get("status") == "error":
        err_type = payload.get("error_type", "Error")
        msg = payload.get("message", "未知错误")
        return f"[{err_type}] {_truncate_text(str(msg), 160)}", True, None

    if tool_name == "list_datasets":
        datasets = payload.get("datasets", [])
        names = [d.get("table_name", "") for d in datasets]
        return f"已盘点 {len(datasets)} 张逻辑表：{', '.join(names)}", False, None

    if tool_name == "inspect_dataset":
        tbl = payload.get("table_name", "")
        rows = payload.get("row_count", 0)
        cols = payload.get("column_count", 0)
        return f"表 `{tbl}`：{rows} 行 × {cols} 列（含空值率、分布画像与脱敏样例）", False, None

    if tool_name == "query_business_data":
        row_cnt = payload.get("row_count", 0)
        truncated = payload.get("truncated", False)
        exec_ms = payload.get("execution_ms", 0)
        rows = payload.get("rows", [])
        preview = ""
        if rows:
            preview = f"，首行={_truncate_text(json.dumps(rows[0], ensure_ascii=False), 110)}"
        return (
            f"返回 {row_cnt} 行（truncated={truncated}，SQL 耗时 {exec_ms} ms）{preview}",
            False,
            None,
        )

    if tool_name == "generate_report_chart":
        file_path = str(payload.get("file_path", ""))
        chart_type = payload.get("chart_type", "")
        summary_info = payload.get("summary", {})
        max_item = summary_info.get("max", {})
        extra = ""
        if isinstance(max_item, dict) and "label" in max_item:
            extra = f"，最高项={max_item['label']}({max_item.get('value')})"
        artifact = {"kind": f"PNG图表({chart_type})", "path": file_path} if file_path else None
        return f"已生成 {chart_type} 图表 -> {file_path}{extra}", False, artifact

    if tool_name == "export_summary_markdown":
        file_path = str(payload.get("file_path", ""))
        size_b = payload.get("bytes_written", 0)
        findings_cnt = payload.get("findings_count", 0)
        charts_cnt = len(payload.get("charts_embedded", []))
        artifact = {"kind": "Markdown简报", "path": file_path} if file_path else None
        return (
            f"已导出简报 -> {file_path}（{size_b} 字节，{findings_cnt} 条发现，嵌入 {charts_cnt} 张图表）",
            False,
            artifact,
        )

    return _truncate_text(json.dumps(payload, ensure_ascii=False), 160), False, None


# ==============================================================================
# MCP Tools -> OpenAI Function Calling 动态协议转换
# ==============================================================================


def mcp_tools_to_openai_schema(mcp_tools: list[Any]) -> list[dict[str, Any]]:
    """将 `session.list_tools()` 返回的 MCP Tool 列表动态转换为 OpenAI Tools Schema。"""
    openai_tools: list[dict[str, Any]] = []
    for tool in mcp_tools:
        name = getattr(tool, "name", "")
        description = (getattr(tool, "description", "") or "").strip()
        input_schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
        if not isinstance(input_schema, dict):
            input_schema = {"type": "object", "properties": {}}
        else:
            input_schema = dict(input_schema)
            input_schema.setdefault("type", "object")
            input_schema.setdefault("properties", {})

        openai_tools.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": input_schema,
                },
            }
        )
    return openai_tools


# ==============================================================================
# Agent 执行结果模型与核心多轮循环
# ==============================================================================


@dataclass
class AgentRunResult:
    """一次端到端 Agent 演示执行的结构化结果。"""

    final_answer: str
    steps_used: int
    tool_calls_count: int
    elapsed_seconds: float
    artifacts: list[dict[str, str]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)


async def _call_mcp_tool(
    session: ClientSession,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[str, float, bool]:
    """调用 MCP Server 工具并精确计时，返回 `(raw_text, elapsed_ms, proto_error)`。"""
    t0 = time.perf_counter()
    result = await session.call_tool(tool_name, arguments)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    is_proto_error = bool(getattr(result, "is_error", getattr(result, "isError", False)))
    texts: list[str] = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text is not None:
            texts.append(text)
    raw_text = "\n".join(texts) if texts else json.dumps({"status": "ok"}, ensure_ascii=False)
    return raw_text, elapsed_ms, is_proto_error


async def run_agent_loop(
    *,
    session: ClientSession,
    openai_client: Any,
    model: str,
    user_prompt: str,
    openai_tools: list[dict[str, Any]],
    catalog_context: str = "",
    max_steps: int = 8,
    printer: ConsolePrinter | None = None,
) -> AgentRunResult:
    """执行标准 OpenAI Function Calling × MCP Tool 多轮 Agent 循环。"""
    printer = printer or ConsolePrinter()
    t_start = time.perf_counter()

    system_content = SYSTEM_PROMPT
    if catalog_context:
        system_content = (
            f"{SYSTEM_PROMPT}\n\n"
            f"### 当前已挂载的受管报表目录（来自 MCP Resource `report://catalog`）\n"
            f"```json\n{catalog_context}\n```"
        )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_prompt},
    ]

    artifacts: list[dict[str, str]] = []
    trace: list[dict[str, Any]] = []
    total_tool_calls = 0
    steps_used = 0
    final_answer = ""

    for step in range(1, max_steps + 1):
        steps_used = step
        llm_t0 = time.perf_counter()
        response = await openai_client.chat.completions.create(
            model=model,
            messages=messages,
            tools=openai_tools,
            tool_choice="auto",
            temperature=0.2,
        )
        llm_ms = (time.perf_counter() - llm_t0) * 1000.0

        message = response.choices[0].message
        tool_calls = list(getattr(message, "tool_calls", None) or [])
        assistant_text = (getattr(message, "content", None) or "").strip()

        if not tool_calls:
            printer.step_header(step, max_steps, llm_ms=llm_ms)
            printer.info("模型已完成全部工具取证，生成最终管理层分析报告。")
            final_answer = assistant_text or "（模型未返回文本内容）"
            break

        printer.step_header(step, max_steps, llm_ms=llm_ms)
        if assistant_text:
            printer.info(f"模型思考：{_truncate_text(assistant_text, 140)}")

        # 将本轮 assistant 工具调用消息写回上下文
        assistant_msg: dict[str, Any] = {
            "role": "assistant",
            "content": assistant_text or None,
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments or "{}",
                    },
                }
                for tc in tool_calls
            ],
        }
        messages.append(assistant_msg)

        for tc in tool_calls:
            tool_name = tc.function.name
            raw_args = tc.function.arguments or "{}"
            try:
                parsed_args = json.loads(raw_args)
                if not isinstance(parsed_args, dict):
                    raise ValueError("工具参数必须为 JSON 对象。")
            except Exception as exc:
                err_payload = json.dumps(
                    {
                        "status": "error",
                        "error_type": "InvalidArgumentsJSON",
                        "message": f"解析工具参数 JSON 失败：{exc}",
                        "raw_arguments": raw_args,
                    },
                    ensure_ascii=False,
                )
                printer.tool_call(tool_name, {}, f"参数解析失败：{exc}", 0.0, is_error=True)
                messages.append(
                    {"role": "tool", "tool_call_id": tc.id, "content": err_payload}
                )
                trace.append(
                    {
                        "step": step,
                        "tool": tool_name,
                        "arguments": raw_args,
                        "elapsed_ms": 0.0,
                        "is_error": True,
                        "summary": f"参数解析失败：{exc}",
                    }
                )
                continue

            total_tool_calls += 1
            raw_result, tool_ms, proto_err = await _call_mcp_tool(session, tool_name, parsed_args)
            summary, logic_err, artifact = summarize_tool_result(tool_name, raw_result)
            is_err = proto_err or logic_err

            if artifact is not None:
                artifacts.append(artifact)

            printer.tool_call(tool_name, parsed_args, summary, tool_ms, is_error=is_err)
            trace.append(
                {
                    "step": step,
                    "tool": tool_name,
                    "arguments": parsed_args,
                    "elapsed_ms": round(tool_ms, 2),
                    "is_error": is_err,
                    "summary": summary,
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": raw_result,
                }
            )
    else:
        # 达到 max_steps 上限时追加一次不带工具的收尾总结，保证输出完整汇报
        printer.warn(f"已达到最大推理步数上限（max_steps={max_steps}），正在汇总已获取证据生成最终结论...")
        messages.append(
            {
                "role": "user",
                "content": "工具调用步数已达上限，请直接基于以上已查得的真实数据和产物，输出最终简洁清晰的中文管理层总结报告。",
            }
        )
        wrap_resp = await openai_client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.2,
        )
        final_answer = (wrap_resp.choices[0].message.content or "").strip()

    elapsed_total = time.perf_counter() - t_start
    printer.final_answer(
        content=final_answer,
        total_steps=steps_used,
        total_tool_calls=total_tool_calls,
        total_seconds=elapsed_total,
        artifacts=artifacts,
    )
    return AgentRunResult(
        final_answer=final_answer,
        steps_used=steps_used,
        tool_calls_count=total_tool_calls,
        elapsed_seconds=round(elapsed_total, 2),
        artifacts=artifacts,
        trace=trace,
    )


# ==============================================================================
# 可选离线演练模式（--offline：零 API Key 走完真实 MCP stdio 协议闭环）
# ==============================================================================


async def run_offline_playbook(
    *,
    session: ClientSession,
    demo_mode: str,
    printer: ConsolePrinter,
) -> AgentRunResult:
    """无需外部 LLM Key，直接按真实 MCP stdio 协议执行内置业务排查与绘图导出闭环。"""
    t_start = time.perf_counter()
    artifacts: list[dict[str, str]] = []
    trace: list[dict[str, Any]] = []
    planned_steps = 5 if demo_mode == "sales" else 7
    step = 0

    async def invoke(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal step
        step += 1
        printer.step_header(step, planned_steps, llm_ms=None)
        raw_text, ms, proto_err = await _call_mcp_tool(session, tool_name, args)
        summary, logic_err, artifact = summarize_tool_result(tool_name, raw_text)
        if artifact is not None:
            artifacts.append(artifact)
        printer.tool_call(tool_name, args, summary, ms, is_error=(proto_err or logic_err))
        trace.append(
            {
                "step": step,
                "tool": tool_name,
                "arguments": args,
                "elapsed_ms": round(ms, 2),
                "is_error": proto_err or logic_err,
                "summary": summary,
            }
        )
        return json.loads(raw_text)

    if demo_mode == "sales":
        # 1. 月度大盘趋势
        monthly = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT substr(order_date, 1, 7) AS ym, COUNT(*) AS orders, "
                    "ROUND(SUM(revenue), 2) AS gmv, ROUND(SUM(revenue - cost), 2) AS gross_profit, "
                    "ROUND(100.0 * SUM(is_returned) / COUNT(*), 2) AS return_rate "
                    "FROM monthly_sales_2026__sales_orders GROUP BY ym ORDER BY ym"
                )
            },
        )
        # 2. 2026-10 各渠道营收与 ROI
        channel_roi = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT o.channel, COUNT(*) AS orders, ROUND(SUM(o.revenue), 2) AS gmv, "
                    "ROUND(SUM(o.revenue - o.cost), 2) AS gross_profit, "
                    "b.ad_spend, b.promo_subsidy, "
                    "ROUND(SUM(o.revenue) / NULLIF(b.ad_spend, 0), 2) AS ad_roi, "
                    "ROUND(SUM(o.revenue - o.cost) - b.ad_spend - b.promo_subsidy - "
                    "SUM(o.revenue) * b.platform_commission_rate, 2) AS net_contribution "
                    "FROM monthly_sales_2026__sales_orders AS o "
                    "JOIN monthly_sales_2026__channel_budget AS b "
                    "ON substr(o.order_date, 1, 7) = b.month AND o.channel = b.channel "
                    "WHERE substr(o.order_date, 1, 7) = '2026-10' "
                    "GROUP BY o.channel ORDER BY gmv DESC"
                )
            },
        )
        m_rows = monthly["rows"]
        c_rows = channel_roi["rows"]

        chart1 = await invoke(
            "generate_report_chart",
            {
                "title": "2026年7-10月全渠道月度 GMV 趋势",
                "chart_type": "line",
                "labels": [r["ym"] for r in m_rows],
                "values": [round(float(r["gmv"]) / 10000.0, 2) for r in m_rows],
                "unit": "万元",
                "subtitle": "来源：monthly_sales_2026__sales_orders",
            },
        )
        chart2 = await invoke(
            "generate_report_chart",
            {
                "title": "2026年10月各渠道 GMV 对比",
                "chart_type": "bar",
                "labels": [r["channel"] for r in c_rows],
                "values": [round(float(r["gmv"]) / 10000.0, 2) for r in c_rows],
                "unit": "万元",
                "subtitle": "来源：订单表与渠道预算表联表口径",
            },
        )

        md_rows = [
            "| 渠道 | 订单数 | GMV(元) | 毛利(元) | 广告花费(元) | 广告 ROI | 净贡献(元) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for r in c_rows:
            md_rows.append(
                f"| {r['channel']} | {r['orders']} | {r['gmv']} | {r['gross_profit']} | "
                f"{r['ad_spend']} | {r['ad_roi']} | {r['net_contribution']} |"
            )

        findings = [
            f"2026-07 至 2026-10 共完成 4 个月全渠道复盘，10 月总 GMV 达 {m_rows[-1]['gmv']} 元。",
            f"2026-10 最高 GMV 渠道为 {c_rows[0]['channel']}（{c_rows[0]['gmv']} 元，广告 ROI={c_rows[0]['ad_roi']}）。",
            "全部明细查询均经过只读 SQL 沙箱与敏感信息自动脱敏校验。",
        ]
        md_res = await invoke(
            "export_summary_markdown",
            {
                "filename": "monthly_sales_review_demo_report.md",
                "title": "2026年10月月度经营与渠道 ROI 复盘简报",
                "key_findings": findings,
                "markdown_table": "\n".join(md_rows),
                "chart_paths": [chart1["file_path"], chart2["file_path"]],
            },
        )
        final_text = (
            "已完成 2026-07~2026-10 月度经营与 10 月渠道 ROI 复盘（离线 MCP 协议演练模式）：\n"
            + "\n".join(f"- {item}" for item in findings)
            + f"\n- 报告文件：{md_res['file_path']}"
        )
    else:
        # 默认 anomaly 异常排查闭环
        # 1. 退货率飙升排查
        return_spike = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT substr(order_date, 1, 7) AS ym, channel, sku_id, sku_name, "
                    "COUNT(*) AS orders, SUM(is_returned) AS returns, "
                    "ROUND(100.0 * SUM(is_returned) / COUNT(*), 2) AS return_rate "
                    "FROM monthly_sales_2026__sales_orders "
                    "GROUP BY ym, channel, sku_id, sku_name "
                    "HAVING COUNT(*) >= 5 ORDER BY return_rate DESC LIMIT 5"
                )
            },
        )
        # 2. 售后工单故障根因
        faults = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT fault_type, COUNT(*) AS ticket_cnt, "
                    "ROUND(AVG(resolution_hours), 1) AS avg_hours, "
                    "ROUND(AVG(satisfaction_score), 2) AS avg_score "
                    "FROM after_sales_log__tickets WHERE sku_id = 'SKU-SW05' "
                    "GROUP BY fault_type ORDER BY ticket_cnt DESC"
                )
            },
        )
        # 3. 负毛利异常订单
        neg_profit = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT order_id, order_date, channel, sku_id, sku_name, quantity, "
                    "revenue, cost, ROUND(revenue - cost, 2) AS gross_profit, customer_phone "
                    "FROM monthly_sales_2026__sales_orders WHERE revenue < cost "
                    "ORDER BY gross_profit ASC"
                )
            },
        )
        # 4. 低库存预警 SKU
        low_stock = await invoke(
            "query_business_data",
            {
                "sql": (
                    "SELECT sku_id, sku_name, current_stock, safety_stock, "
                    "(safety_stock - current_stock) AS stock_gap, supplier, lead_time_days "
                    "FROM sku_inventory WHERE current_stock < safety_stock "
                    "ORDER BY stock_gap DESC"
                )
            },
        )
        # 5. 生成图表 1：低库存缺口横向条形图
        ls_rows = low_stock["rows"]
        chart1 = await invoke(
            "generate_report_chart",
            {
                "title": "低库存预警 SKU 安全库存缺口对比",
                "chart_type": "barh",
                "labels": [f"{r['sku_id']} {r['sku_name']}" for r in ls_rows],
                "values": [float(r["stock_gap"]) for r in ls_rows],
                "unit": "件",
                "subtitle": "current_stock < safety_stock 急需补货清单",
            },
        )
        # 6. 生成图表 2：SKU-SW05 售后故障分布柱状图
        f_rows = faults["rows"]
        chart2 = await invoke(
            "generate_report_chart",
            {
                "title": "异常退货 SKU-SW05 售后工单故障分布",
                "chart_type": "bar",
                "labels": [r["fault_type"] for r in f_rows],
                "values": [float(r["ticket_cnt"]) for r in f_rows],
                "unit": "单",
                "subtitle": "来源：after_sales_log__tickets（主动降噪真无线耳机 T5）",
            },
        )
        # 7. 导出 Markdown 审计简报
        top_spike = return_spike["rows"][0]
        neg_rows = neg_profit["rows"]
        total_loss = round(sum(float(r["gross_profit"]) for r in neg_rows), 2)
        top_fault = f_rows[0] if f_rows else {"fault_type": "未知", "ticket_cnt": 0}

        findings = [
            (
                f"【P0 退货率飙升】{top_spike['ym']} {top_spike['channel']} 渠道 "
                f"{top_spike['sku_id']}（{top_spike['sku_name']}）共 {top_spike['orders']} 单退货 "
                f"{top_spike['returns']} 单，退货率高达 {top_spike['return_rate']}%；"
                f"售后工单首要根因为「{top_fault['fault_type']}」（{top_fault['ticket_cnt']} 单）。"
            ),
            (
                f"【P0 负毛利大额折扣单】共检出 {len(neg_rows)} 笔实收低于成本的亏损订单"
                f"（{', '.join(r['order_id'] for r in neg_rows)}），累计毛利亏损 {total_loss} 元，"
                "需立即核查大额满减/促销叠加权限。"
            ),
            (
                f"【P1 低库存断货预警】共 {len(ls_rows)} 款 SKU 低于安全库存："
                + "、".join(
                    f"{r['sku_id']}（现存 {r['current_stock']} / 安全 {r['safety_stock']}，缺口 {r['stock_gap']} 件）"
                    for r in ls_rows
                )
                + "。"
            ),
        ]

        md_lines = [
            "| 异常类型 | 关键对象 | 核心量化指标 | 建议动作 |",
            "| --- | --- | --- | --- |",
            f"| 退货率飙升 | {top_spike['sku_id']} ({top_spike['channel']} {top_spike['ym']}) | 退货率 {top_spike['return_rate']}%（{top_spike['returns']}/{top_spike['orders']}） | 暂停问题批次投放并联动品控复检 |",
            f"| 负毛利订单 | {', '.join(r['order_id'] for r in neg_rows)} | 共 {len(neg_rows)} 单，累计毛利 {total_loss} 元 | 增设 ERP 折扣底价强拦截规则 |",
            f"| 低库存预警 | {', '.join(r['sku_id'] for r in ls_rows)} | 4 款 SKU 合计缺口 {sum(int(r['stock_gap']) for r in ls_rows)} 件 | 立即向对应供应商下发紧急补货单 |",
        ]

        md_res = await invoke(
            "export_summary_markdown",
            {
                "filename": "anomaly_audit_demo_report.md",
                "title": "企业多源经营异常排查审计简报",
                "key_findings": findings,
                "markdown_table": "\n".join(md_lines),
                "chart_paths": [chart1["file_path"], chart2["file_path"]],
            },
        )
        final_text = (
            "已完成多源经营异常排查闭环（离线 MCP 协议演练模式）：\n"
            + "\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1))
            + f"\n\n已导出完整审计简报：{md_res['file_path']}"
        )

    elapsed = time.perf_counter() - t_start
    printer.final_answer(
        content=final_text,
        total_steps=step,
        total_tool_calls=step,
        total_seconds=elapsed,
        artifacts=artifacts,
    )
    return AgentRunResult(
        final_answer=final_text,
        steps_used=step,
        tool_calls_count=step,
        elapsed_seconds=round(elapsed, 2),
        artifacts=artifacts,
        trace=trace,
    )


# ==============================================================================
# CLI 入口与主流程
# ==============================================================================


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp_chat_demo",
        description="独立 MCP Client + 硅基流动多轮 Agent 演示客户端（面试一键演示）",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--demo",
        choices=("anomaly", "sales"),
        help="内置演示场景：anomaly（异常排查审计+画图+简报）或 sales（月度渠道营收与 ROI 复盘）。",
    )
    group.add_argument(
        "--prompt",
        type=str,
        help="自定义中文自然语言分析指令。",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=8,
        help="多轮 Agent 最大推理循环次数（默认：8）。",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="覆盖 `.env` 中的 LLM_MODEL（默认：deepseek-ai/DeepSeek-V3）。",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="启用离线 MCP 协议演练模式（无需外部 LLM Key，直接通过真实 stdio MCP 协议执行内置演示闭环）。",
    )
    return parser


def _is_valid_api_key(key: str) -> bool:
    cleaned = (key or "").strip()
    if not cleaned:
        return False
    lowered = cleaned.lower()
    if "your_siliconflow_api_key" in lowered or lowered.startswith("sk-your"):
        return False
    return True


async def run_cli_async(args: argparse.Namespace) -> int:
    printer = ConsolePrinter()
    settings = load_settings()

    demo_mode = args.demo
    if not demo_mode and not args.prompt:
        demo_mode = "anomaly"
    user_prompt = args.prompt if args.prompt else DEMO_PROMPTS[demo_mode]
    model_name = args.model or settings.llm_model

    if not args.offline and not _is_valid_api_key(settings.siliconflow_api_key):
        printer.error(
            "未检测到有效的 `SILICONFLOW_API_KEY`（当前 `.env` 不存在或仍为示例占位符）。"
        )
        print(
            "请按以下步骤配置后重新运行：\n"
            "  1. 在项目根目录复制 `.env.example` 为 `.env`\n"
            "  2. 填入你的硅基流动密钥：`SILICONFLOW_API_KEY=sk-xxxx`\n"
            "  3. 重新执行：`python demo_client/mcp_chat_demo.py --demo anomaly`\n"
            "提示：如需在无密钥/离线环境下直接体验真实 MCP stdio 协议与绘图导出闭环，可追加 `--offline` 参数。"
        )
        return 2

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server", "--transport", "stdio"],
        cwd=str(PROJECT_ROOT),
        env=env,
    )

    printer.banner(
        "enterprise-ai-toolkit | 独立 MCP Client 端到端演示",
        {
            "运行模式": (
                f"离线 MCP 协议演练（--demo {demo_mode or 'anomaly'} --offline）"
                if args.offline
                else f"硅基流动多轮 Agent（{f'--demo {demo_mode}' if demo_mode else '--prompt'}）"
            ),
            "LLM 接口": (
                "离线确定性编排（未调用外部 API）"
                if args.offline
                else f"{settings.siliconflow_base_url} | 模型: {model_name}"
            ),
            "最大步数": f"max_steps={args.max_steps}",
            "MCP Server": f"{sys.executable} -m mcp_server.server --transport stdio",
            "输出目录": str(settings.mcp_output_dir),
        },
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_res = await session.initialize()
            server_info = getattr(init_res, "server_info", None) or getattr(
                init_res, "serverInfo", None
            )
            server_name = getattr(server_info, "name", "unknown")

            tools_resp = await session.list_tools()
            openai_tools = mcp_tools_to_openai_schema(tools_resp.tools)
            tool_names = [t["function"]["name"] for t in openai_tools]
            printer.info(
                f"MCP 握手成功（Server={server_name}），动态发现 {len(openai_tools)} 个工具：{', '.join(tool_names)}"
            )

            # 读取只读目录资源作为上下文，减少模型盲探步数
            catalog_text = ""
            try:
                catalog_resp = await session.read_resource("report://catalog")
                if catalog_resp.contents:
                    catalog_text = catalog_resp.contents[0].text
                    catalog_json = json.loads(catalog_text)
                    printer.info(
                        f"已读取资源 `report://catalog`：共加载 {catalog_json.get('table_count', 0)} 张企业经营逻辑表。"
                    )
            except Exception as exc:
                printer.warn(f"读取 `report://catalog` 失败（将回退由模型调用 list_datasets）：{exc}")

            if args.offline:
                await run_offline_playbook(
                    session=session,
                    demo_mode=demo_mode or "anomaly",
                    printer=printer,
                )
                return 0

            client = AsyncOpenAI(
                api_key=settings.siliconflow_api_key,
                base_url=settings.siliconflow_base_url,
                timeout=90.0,
            )
            try:
                await run_agent_loop(
                    session=session,
                    openai_client=client,
                    model=model_name,
                    user_prompt=user_prompt,
                    openai_tools=openai_tools,
                    catalog_context=catalog_text,
                    max_steps=max(1, args.max_steps),
                    printer=printer,
                )
            finally:
                await client.close()

    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_encoding()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return asyncio.run(run_cli_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
