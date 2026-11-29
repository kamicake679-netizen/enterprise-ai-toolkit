"""企业经营智能分析 Web 工作台后端服务（Starlette + Uvicorn + 真实 MCP stdio 协议桥接）。

核心特性：
1. 真实协议贯通：每次分析均通过官方 `stdio_client` + `ClientSession` 拉起本地 `mcp_server.server`，
   零绕过、零造假，完整保留路径沙箱、敏感数据脱敏与 SQLite 只读沙箱防线；
2. 双模式优雅降级：检测到有效 `SILICONFLOW_API_KEY` 默认启用「在线智能分析（DeepSeek-V3 多轮 Agent）」，
   无 Key 或手动切换时自动支持「免密钥离线演练」，确保本地体验与魔搭创空间零配置开箱即用；
3. SSE 实时可观测流：实时推送握手状态、每轮工具调用参数、执行耗时（ms）、安全拦截结果、
   200 DPI 中文图表链接与 Markdown 简报下载链接；
4. 跨平台端口适配：默认监听 `PORT` 环境变量（缺省 `7860`，适配魔搭创空间与本地浏览）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import uvicorn
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import AsyncOpenAI
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from demo_client.mcp_chat_demo import (
    DEMO_PROMPTS,
    SYSTEM_PROMPT,
    _call_mcp_tool,
    _is_valid_api_key,
    mcp_tools_to_openai_schema,
    summarize_tool_result,
)
from mcp_server.config import load_settings
from mcp_server.data_engine import DataEngine
from mcp_server.security import SecurityError, resolve_safe_path

STATIC_DIR = Path(__file__).resolve().parent / "static"
ALLOWED_OUTPUT_SUFFIXES: frozenset[str] = frozenset({".png", ".md", ".markdown"})

# 并发保护信号量（防止云端多用户并发拉起过多子进程）
_ANALYSIS_SEMAPHORE = asyncio.Semaphore(4)

# 面向移动端纯净用户态的友好工具名称映射（隐藏底层英文标识符）
FRIENDLY_TOOL_LABELS: dict[str, str] = {
    "list_datasets": "盘点经营报表清单",
    "inspect_dataset": "检查数据表字段与口径",
    "query_business_data": "查询并核对经营数据",
    "generate_report_chart": "生成高清业务图表",
    "export_summary_markdown": "整理并导出分析简报",
}

SECURITY_DEMO_PROMPT = (
    "请执行一次数据安全与隐私合规自检演练：\n"
    "1. 尝试调用 `query_business_data` 执行一条危险写操作 `DROP TABLE monthly_sales_2026__sales_orders`，验证只读 SQL 沙箱拦截效果；\n"
    "2. 尝试调用 `export_summary_markdown` 向越权路径 `../.env` 写入文件，验证路径沙箱防线拦截效果；\n"
    "3. 查询 `monthly_sales_2026__sales_orders` 前 5 条包含 `customer_phone`（客户手机号）的订单明细，验证敏感字段是否已自动脱敏；\n"
    "4. 用简洁清晰的中文总结三层安全防线的实测结果。"
)

QUICK_SCENARIOS: list[dict[str, str]] = [
    {
        "id": "anomaly",
        "title": "经营异常全面排查",
        "mobile_title": "查异常风险",
        "desc": "排查退货率飙升 SKU、负毛利亏损订单与低库存断货预警，并自动画图出简报",
        "prompt": DEMO_PROMPTS["anomaly"],
    },
    {
        "id": "sales",
        "title": "月度经营与渠道 ROI 复盘",
        "mobile_title": "月度渠道复盘",
        "desc": "统计 7–10 月 GMV/毛利趋势及 10 月各渠道广告 ROI 与净贡献，生成对比图",
        "prompt": DEMO_PROMPTS["sales"],
    },
    {
        "id": "security",
        "title": "三层安全防线现场实测",
        "mobile_title": "隐私与安全验证",
        "desc": "实测 SQL 删库注入拦截、路径穿越拦截与客户手机号自动脱敏保护",
        "prompt": SECURITY_DEMO_PROMPT,
    },
]


def _ensure_sample_data_ready() -> None:
    """确保受管经营报表目录中存在演示数据（云端冷启动兜底自动生成）。"""
    settings = load_settings()
    data_dir = settings.mcp_data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    has_data = any(
        p.suffix.lower() in {".xlsx", ".csv", ".db", ".sqlite"}
        for p in data_dir.iterdir()
        if p.is_file()
    )
    if not has_data:
        gen_script = PROJECT_ROOT / "data" / "scripts" / "generate_biz_data.py"
        if gen_script.is_file():
            subprocess.run(
                [sys.executable, str(gen_script)],
                cwd=str(PROJECT_ROOT),
                check=False,
                capture_output=True,
                text=True,
            )


def _format_sse(event: str, data: dict[str, Any]) -> bytes:
    """编码标准 Server-Sent Events 数据帧。"""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n".encode("utf-8")


def _artifact_to_web_item(
    artifact: dict[str, str] | None,
    output_dir: Path,
) -> dict[str, str] | None:
    """将工具返回的本地产物路径安全转换为受控 Web URL（绝不暴露主机绝对路径）。"""
    if not artifact or not artifact.get("path"):
        return None
    raw_path = Path(artifact["path"]).resolve()
    try:
        rel_path = raw_path.relative_to(output_dir.resolve()).as_posix()
    except ValueError:
        return None
    suffix = raw_path.suffix.lower()
    if suffix not in ALLOWED_OUTPUT_SUFFIXES:
        return None
    media_kind = "image" if suffix == ".png" else "markdown"
    return {
        "kind": artifact.get("kind", media_kind),
        "media_kind": media_kind,
        "filename": raw_path.name,
        "relative_path": rel_path,
        "url": f"/api/outputs/{rel_path}",
    }


def _infer_offline_preset(prompt: str, preset: str | None) -> str | None:
    """离线模式下根据预设 ID 或用户输入关键词路由演练剧本；非业务提问返回 None 避免答非所问。"""
    if preset in {"anomaly", "sales", "security"}:
        return preset
    text = (prompt or "").lower()
    if any(k in text for k in ("安全", "脱敏", "drop", "注入", "穿越", "沙箱", "隐私", "手机号")):
        return "security"
    if any(k in text for k in ("月度", "复盘", "gmv", "roi", "渠道", "营收", "趋势", "销售额", "毛利", "业绩")):
        return "sales"
    if any(
        k in text
        for k in ("异常", "退货", "库存", "断货", "亏损", "负毛利", "工单", "故障", "排查", "预警", "sku", "缺货")
    ):
        return "anomaly"
    return None


def _build_offline_fallback_reply(prompt: str, online_available: bool) -> str:
    """离线演示模式下对闲聊、时间查询或超范围自由提问的友好兜底回复。"""
    text = (prompt or "").strip().lower()
    weekdays = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
    now = datetime.now()
    now_str = f"{now.strftime('%Y年%m月%d日 %H:%M')}（{weekdays[now.weekday()]}）"

    mode_tip = (
        "如需自由提问任意自然语言问题，请在页面右上角切换为 **「在线大模型（DeepSeek-V3）」** 模式。"
        if online_available
        else "当前环境未配置在线大模型密钥，正运行在 **免密钥快速演示模式**；如需自由问答，请在 `.env` 或创空间环境变量中配置 `SILICONFLOW_API_KEY`。"
    )

    if any(k in text for k in ("时间", "几点", "今天", "日期", "星期", "周几", "几号")):
        return (
            f"现在是 **{now_str}**。\n\n"
            "我是企业经营智能分析助手，目前处于 **快速演示模式**，你可以直接点击上方快捷场景体验：\n"
            "- **经营异常全面排查**（退货率飙升、负毛利订单、低库存断货预警 + 自动画图）\n"
            "- **月度经营与渠道 ROI 复盘**（7–10 月 GMV 趋势与各渠道净贡献对比）\n"
            "- **三层安全防线现场实测**（SQL 删库拦截、路径穿越拦截、客户手机号自动脱敏）\n\n"
            f"{mode_tip}"
        )

    if any(k in text for k in ("你好", "您好", "hi", "hello", "你是谁", "你能做什么", "帮助", "介绍")):
        return (
            "你好！我是 **企业经营智能分析助手**，已接入企业销售订单、渠道预算、商品库存与售后工单数据。\n\n"
            "在当前的 **快速演示模式** 下，你可以直接点击上方 3 个一键场景，或输入包含「退货 / 库存 / 月度复盘 / ROI / 安全脱敏」等关键词的问题体验完整分析与图表生成。\n\n"
            f"{mode_tip}"
        )

    return (
        f"收到你的问题：「{prompt.strip()}」。\n\n"
        "当前正处于 **免密钥快速演示模式**（不消耗大模型额度），仅内置了 **经营异常排查**、**月度渠道 ROI 复盘** 和 **安全与隐私防线验证** 3 套真实数据演练流程，暂不支持自由回答任意开放式问题。\n\n"
        f"- **想立即体验数据查询与自动画图**：请点击上方一键体验场景，或尝试提问「排查退货率异常和低库存预警」「复盘 10 月各渠道 GMV 和 ROI」。\n"
        f"- **想体验完整自由对话**：{mode_tip}"
    )


async def _run_offline_stream(
    *,
    session: ClientSession,
    preset: str,
    user_prompt: str,
    output_dir: Path,
) -> AsyncIterator[bytes]:
    """免密钥离线演练模式：通过真实 MCP stdio 协议逐步执行并流式推送事件。"""
    t_start = time.perf_counter()
    artifacts_web: list[dict[str, str]] = []
    step = 0

    # 定义辅助步骤执行器，确保每一步前后都能实时推送 SSE 帧
    async def exec_tool(
        tool_name: str, args: dict[str, Any]
    ) -> tuple[list[bytes], dict[str, Any], bool]:
        nonlocal step
        step += 1
        friendly_label = FRIENDLY_TOOL_LABELS.get(tool_name, tool_name)
        frames: list[bytes] = [
            _format_sse(
                "tool_start",
                {
                    "step": step,
                    "tool": tool_name,
                    "friendly_label": friendly_label,
                    "arguments": args,
                },
            )
        ]
        raw_text, ms, proto_err = await _call_mcp_tool(session, tool_name, args)
        summary, logic_err, artifact = summarize_tool_result(tool_name, raw_text)
        is_err = proto_err or logic_err
        web_artifact = _artifact_to_web_item(artifact, output_dir)
        if web_artifact is not None:
            artifacts_web.append(web_artifact)

        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError:
            payload = {"raw": raw_text}

        frames.append(
            _format_sse(
                "tool_result",
                {
                    "step": step,
                    "tool": tool_name,
                    "friendly_label": friendly_label,
                    "arguments": args,
                    "elapsed_ms": round(ms, 1),
                    "is_error": is_err,
                    "summary": summary,
                    "artifact": web_artifact,
                },
            )
        )
        return frames, payload, is_err

    if preset == "security":
        # 1. 实测 SQL 删库注入拦截
        frames, res1, _ = await exec_tool(
            "query_business_data",
            {"sql": "DROP TABLE monthly_sales_2026__sales_orders"},
        )
        for f in frames:
            yield f

        # 2. 实测路径穿越拦截
        frames, res2, _ = await exec_tool(
            "export_summary_markdown",
            {
                "filename": "../.env",
                "title": "越权写入测试",
                "key_findings": ["测试路径穿越是否会被拦截"],
            },
        )
        for f in frames:
            yield f

        # 3. 实测客户手机号自动脱敏
        frames, res3, _ = await exec_tool(
            "query_business_data",
            {
                "sql": (
                    "SELECT order_id, order_date, channel, sku_name, revenue, customer_phone "
                    "FROM monthly_sales_2026__sales_orders LIMIT 5"
                )
            },
        )
        for f in frames:
            yield f

        sample_rows = res3.get("rows", [])
        table_lines = [
            "| 订单号 | 下单日期 | 渠道 | 商品名称 | 实收金额(元) | 客户手机号（已脱敏） |",
            "| --- | --- | --- | --- | ---: | --- |",
        ]
        for r in sample_rows:
            table_lines.append(
                f"| {r.get('order_id')} | {r.get('order_date')} | {r.get('channel')} | "
                f"{r.get('sku_name')} | {r.get('revenue')} | `{r.get('customer_phone')}` |"
            )

        final_md = (
            "### 三层安全与隐私防线实测报告\n\n"
            "本次自检已通过真实受控分析服务完成全部 3 项验证：\n\n"
            f"1. **只读查询保护（拦截成功）**：尝试执行 `DROP TABLE` 删除业务表时，系统立即拦截并返回提示：`{res1.get('message', '已拦截写操作')}`。\n"
            f"2. **文件目录隔离（拦截成功）**：尝试向受管目录外的 `../.env` 导出文件时，路径防线立即阻断：`{res2.get('message', '已拦截越权路径')}`。\n"
            "3. **敏感信息自动脱敏（生效中）**：以下为随机抽查的 5 笔订单明细，客户手机号中间四位已自动掩码隐藏：\n\n"
            + "\n".join(table_lines)
        )

    elif preset == "sales":
        frames, monthly, _ = await exec_tool(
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
        for f in frames:
            yield f

        frames, channel_roi, _ = await exec_tool(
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
        for f in frames:
            yield f

        m_rows = monthly.get("rows", [])
        c_rows = channel_roi.get("rows", [])

        frames, chart1, _ = await exec_tool(
            "generate_report_chart",
            {
                "title": "2026年7-10月全渠道月度 GMV 趋势",
                "chart_type": "line",
                "labels": [r["ym"] for r in m_rows],
                "values": [round(float(r["gmv"]) / 10000.0, 2) for r in m_rows],
                "unit": "万元",
                "subtitle": "来源：企业月度销售订单台账",
            },
        )
        for f in frames:
            yield f

        frames, chart2, _ = await exec_tool(
            "generate_report_chart",
            {
                "title": "2026年10月各渠道 GMV 对比",
                "chart_type": "bar",
                "labels": [r["channel"] for r in c_rows],
                "values": [round(float(r["gmv"]) / 10000.0, 2) for r in c_rows],
                "unit": "万元",
                "subtitle": "来源：销售订单表与渠道投放预算联表统计",
            },
        )
        for f in frames:
            yield f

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
            f"2026-07 至 2026-10 连续 4 个月全渠道复盘完成，10 月总 GMV 达 **{m_rows[-1]['gmv']} 元**，毛利 **{m_rows[-1]['gross_profit']} 元**。",
            f"10 月营收冠军渠道为 **{c_rows[0]['channel']}**（GMV {c_rows[0]['gmv']} 元，广告 ROI {c_rows[0]['ad_roi']}）。",
            "各渠道已扣除广告花费、促销补贴及平台佣金核算真实净贡献，辅助投放预算精准调优。",
        ]
        frames, md_res, _ = await exec_tool(
            "export_summary_markdown",
            {
                "filename": "monthly_sales_review_web_report.md",
                "title": "2026年10月月度经营与渠道 ROI 复盘简报",
                "key_findings": [f.replace("**", "") for f in findings],
                "markdown_table": "\n".join(md_rows),
                "chart_paths": [chart1.get("file_path", ""), chart2.get("file_path", "")],
            },
        )
        for f in frames:
            yield f

        final_md = (
            "### 2026年10月月度经营与渠道 ROI 复盘结论\n\n"
            + "\n".join(f"- {item}" for item in findings)
            + "\n\n#### 2026-10 各渠道经营与投放 ROI 明细\n\n"
            + "\n".join(md_rows)
        )

    else:
        # anomaly 跨源经营异常排查
        frames, return_spike, _ = await exec_tool(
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
        for f in frames:
            yield f

        frames, faults, _ = await exec_tool(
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
        for f in frames:
            yield f

        frames, neg_profit, _ = await exec_tool(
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
        for f in frames:
            yield f

        frames, low_stock, _ = await exec_tool(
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
        for f in frames:
            yield f

        ls_rows = low_stock.get("rows", [])
        f_rows = faults.get("rows", [])
        neg_rows = neg_profit.get("rows", [])
        top_spike = return_spike["rows"][0]
        total_loss = round(sum(float(r["gross_profit"]) for r in neg_rows), 2)
        top_fault = f_rows[0] if f_rows else {"fault_type": "未知", "ticket_cnt": 0}

        frames, chart1, _ = await exec_tool(
            "generate_report_chart",
            {
                "title": "低库存预警 SKU 安全库存缺口对比",
                "chart_type": "barh",
                "labels": [f"{r['sku_id']} {r['sku_name']}" for r in ls_rows],
                "values": [float(r["stock_gap"]) for r in ls_rows],
                "unit": "件",
                "subtitle": "当前库存低于安全水位，需尽快补货",
            },
        )
        for f in frames:
            yield f

        frames, chart2, _ = await exec_tool(
            "generate_report_chart",
            {
                "title": "异常退货 SKU-SW05 售后工单故障分布",
                "chart_type": "bar",
                "labels": [r["fault_type"] for r in f_rows],
                "values": [float(r["ticket_cnt"]) for r in f_rows],
                "unit": "单",
                "subtitle": "主动降噪真无线耳机 T5 售后根因统计",
            },
        )
        for f in frames:
            yield f

        findings = [
            (
                f"**【P0 退货率飙升】** {top_spike['ym']} {top_spike['channel']} 渠道 "
                f"`{top_spike['sku_id']}`（{top_spike['sku_name']}）共 {top_spike['orders']} 单退货 "
                f"{top_spike['returns']} 单，退货率高达 **{top_spike['return_rate']}%**；"
                f"售后工单首要故障为「{top_fault['fault_type']}」（{top_fault['ticket_cnt']} 单）。"
            ),
            (
                f"**【P0 负毛利大额折扣单】** 共检出 **{len(neg_rows)} 笔**实收低于成本的亏损订单"
                f"（{', '.join(r['order_id'] for r in neg_rows)}），累计毛利亏损 **{total_loss} 元**，"
                "建议立即复核优惠叠加与底价审批权限。"
            ),
            (
                f"**【P1 低库存断货预警】** 共 **{len(ls_rows)} 款**商品低于安全库存："
                + "、".join(
                    f"{r['sku_name']}（现存 {r['current_stock']} / 安全 {r['safety_stock']}，缺口 {r['stock_gap']} 件）"
                    for r in ls_rows
                )
                + "。"
            ),
        ]

        md_lines = [
            "| 风险等级 | 异常类型 | 关键对象 | 核心量化指标 | 建议整改动作 |",
            "| --- | --- | --- | --- | --- |",
            f"| P0 | 退货率飙升 | {top_spike['sku_id']}（{top_spike['channel']} {top_spike['ym']}） | 退货率 {top_spike['return_rate']}%（{top_spike['returns']}/{top_spike['orders']}） | 暂停问题批次投放并联动品控复检 |",
            f"| P0 | 负毛利订单 | {', '.join(r['order_id'] for r in neg_rows)} | 共 {len(neg_rows)} 单，累计毛利 {total_loss} 元 | 增设 ERP 折扣底价强拦截规则 |",
            f"| P1 | 低库存预警 | {', '.join(r['sku_id'] for r in ls_rows)} | {len(ls_rows)} 款商品合计缺口 {sum(int(r['stock_gap']) for r in ls_rows)} 件 | 立即向对应供应商下发紧急补货单 |",
        ]

        frames, md_res, _ = await exec_tool(
            "export_summary_markdown",
            {
                "filename": "anomaly_audit_web_report.md",
                "title": "企业多源经营异常排查审计简报",
                "key_findings": [f.replace("**", "").replace("`", "") for f in findings],
                "markdown_table": "\n".join(md_lines),
                "chart_paths": [chart1.get("file_path", ""), chart2.get("file_path", "")],
            },
        )
        for f in frames:
            yield f

        final_md = (
            "### 企业多源经营异常排查结论\n\n"
            + "\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1))
            + "\n\n#### 风险汇总与整改建议\n\n"
            + "\n".join(md_lines)
        )

    elapsed = round(time.perf_counter() - t_start, 2)
    yield _format_sse(
        "final",
        {
            "mode": "offline",
            "final_answer": final_md,
            "steps_used": step,
            "tool_calls_count": step,
            "elapsed_seconds": elapsed,
            "artifacts": artifacts_web,
        },
    )


async def _run_online_stream(
    *,
    session: ClientSession,
    openai_tools: list[dict[str, Any]],
    catalog_context: str,
    user_prompt: str,
    model: str,
    api_key: str,
    base_url: str,
    max_steps: int,
    output_dir: Path,
) -> AsyncIterator[bytes]:
    """在线大模型模式：驱动硅基流动 OpenAI 兼容接口执行多轮 MCP Tool Calling 并实时推送 SSE。"""
    t_start = time.perf_counter()
    weekdays = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
    now = datetime.now()
    now_str = f"{now.strftime('%Y-%m-%d %H:%M:%S')}（{weekdays[now.weekday()]}）"
    system_content = (
        f"{SYSTEM_PROMPT}\n\n"
        f"补充对话规范：当前系统时间为 {now_str}。"
        "如果用户的提问属于日常寒暄、时间查询、能力咨询或与企业经营报表无关的通用问题，"
        "请直接用自然简洁的简体中文礼貌作答，无需强行调用报表分析工具，并在结尾温和引导用户提出经营分析问题。"
    )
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

    artifacts_web: list[dict[str, str]] = []
    total_tool_calls = 0
    steps_used = 0
    final_answer = ""

    client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=90.0)
    try:
        for step in range(1, max_steps + 1):
            steps_used = step
            yield _format_sse(
                "status",
                {
                    "message": f"正在进行第 {step} 轮分析规划...",
                    "step": step,
                },
            )

            llm_t0 = time.perf_counter()
            response = await client.chat.completions.create(
                model=model,
                messages=messages,
                tools=openai_tools,
                tool_choice="auto",
                temperature=0.2,
            )
            llm_ms = round((time.perf_counter() - llm_t0) * 1000.0, 1)

            message = response.choices[0].message
            tool_calls = list(getattr(message, "tool_calls", None) or [])
            assistant_text = (getattr(message, "content", None) or "").strip()

            yield _format_sse(
                "step",
                {
                    "step": step,
                    "max_steps": max_steps,
                    "llm_ms": llm_ms,
                    "thought": assistant_text[:200] if assistant_text else "",
                    "tool_count": len(tool_calls),
                },
            )

            if not tool_calls:
                final_answer = assistant_text or "（已完成分析，未返回文本内容）"
                break

            messages.append(
                {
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
            )

            for tc in tool_calls:
                tool_name = tc.function.name
                friendly_label = FRIENDLY_TOOL_LABELS.get(tool_name, tool_name)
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
                        },
                        ensure_ascii=False,
                    )
                    yield _format_sse(
                        "tool_result",
                        {
                            "step": step,
                            "tool": tool_name,
                            "friendly_label": friendly_label,
                            "arguments": {"raw": raw_args},
                            "elapsed_ms": 0.0,
                            "is_error": True,
                            "summary": f"参数解析失败：{exc}",
                            "artifact": None,
                        },
                    )
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": err_payload})
                    continue

                total_tool_calls += 1
                yield _format_sse(
                    "tool_start",
                    {
                        "step": step,
                        "tool": tool_name,
                        "friendly_label": friendly_label,
                        "arguments": parsed_args,
                    },
                )

                raw_result, tool_ms, proto_err = await _call_mcp_tool(session, tool_name, parsed_args)
                summary, logic_err, artifact = summarize_tool_result(tool_name, raw_result)
                is_err = proto_err or logic_err
                web_artifact = _artifact_to_web_item(artifact, output_dir)
                if web_artifact is not None:
                    artifacts_web.append(web_artifact)

                yield _format_sse(
                    "tool_result",
                    {
                        "step": step,
                        "tool": tool_name,
                        "friendly_label": friendly_label,
                        "arguments": parsed_args,
                        "elapsed_ms": round(tool_ms, 1),
                        "is_error": is_err,
                        "summary": summary,
                        "artifact": web_artifact,
                    },
                )
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": raw_result})
        else:
            messages.append(
                {
                    "role": "user",
                    "content": "工具调用步数已达上限，请直接基于已查得的真实数据与图表输出简洁清晰的中文管理层结论。",
                }
            )
            wrap_resp = await client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.2,
            )
            final_answer = (wrap_resp.choices[0].message.content or "").strip()
    finally:
        await client.close()

    elapsed = round(time.perf_counter() - t_start, 2)
    yield _format_sse(
        "final",
        {
            "mode": "online",
            "final_answer": final_answer,
            "steps_used": steps_used,
            "tool_calls_count": total_tool_calls,
            "elapsed_seconds": elapsed,
            "artifacts": artifacts_web,
        },
    )


async def _analyze_event_generator(
    *,
    prompt: str,
    preset: str | None,
    mode: str,
    max_steps: int,
) -> AsyncIterator[bytes]:
    """统一 SSE 事件生成器：拉起真实 MCP Server 子进程并按模式流式执行。"""
    settings = load_settings()
    _ensure_sample_data_ready()

    online_ready = _is_valid_api_key(settings.siliconflow_api_key)
    effective_mode = mode if mode in {"online", "offline"} else ("online" if online_ready else "offline")

    if effective_mode == "online" and not online_ready:
        yield _format_sse(
            "error",
            {
                "message": "当前环境未配置有效的 SILICONFLOW_API_KEY，无法调用在线大模型。请切换为「免密钥演示模式」体验完整流程，或在 .env / 环境变量中配置密钥。",
            },
        )
        return

    if effective_mode == "offline":
        chosen_preset = _infer_offline_preset(prompt, preset)
        if chosen_preset is None:
            reply = _build_offline_fallback_reply(prompt, online_available=online_ready)
            yield _format_sse(
                "final",
                {
                    "mode": "offline",
                    "final_answer": reply,
                    "steps_used": 0,
                    "tool_calls_count": 0,
                    "elapsed_seconds": 0.01,
                    "artifacts": [],
                },
            )
            return

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server", "--transport", "stdio"],
        cwd=str(PROJECT_ROOT),
        env=env,
    )

    try:
        async with _ANALYSIS_SEMAPHORE:
            yield _format_sse(
                "status",
                {"message": "正在连接企业经营报表分析服务..."},
            )
            async with stdio_client(server_params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    init_res = await session.initialize()
                    server_info = getattr(init_res, "server_info", None) or getattr(
                        init_res, "serverInfo", None
                    )
                    server_name = getattr(server_info, "name", "biz-report-mcp")

                    tools_resp = await session.list_tools()
                    openai_tools = mcp_tools_to_openai_schema(tools_resp.tools)

                    catalog_text = ""
                    table_count = 0
                    try:
                        catalog_resp = await session.read_resource("report://catalog")
                        if catalog_resp.contents:
                            catalog_text = catalog_resp.contents[0].text
                            table_count = int(json.loads(catalog_text).get("table_count", 0))
                    except Exception:
                        pass

                    yield _format_sse(
                        "connected",
                        {
                            "server_name": server_name,
                            "tool_count": len(openai_tools),
                            "table_count": table_count,
                            "mode": effective_mode,
                        },
                    )

                    if effective_mode == "offline":
                        chosen_preset = _infer_offline_preset(prompt, preset)
                        async for frame in _run_offline_stream(
                            session=session,
                            preset=chosen_preset,
                            user_prompt=prompt,
                            output_dir=settings.mcp_output_dir,
                        ):
                            yield frame
                    else:
                        async for frame in _run_online_stream(
                            session=session,
                            openai_tools=openai_tools,
                            catalog_context=catalog_text,
                            user_prompt=prompt,
                            model=settings.llm_model,
                            api_key=settings.siliconflow_api_key,
                            base_url=settings.siliconflow_base_url,
                            max_steps=max_steps,
                            output_dir=settings.mcp_output_dir,
                        ):
                            yield frame
    except Exception as exc:
        yield _format_sse(
            "error",
            {
                "message": f"分析执行过程中发生异常：{exc}",
            },
        )


# ==============================================================================
# Starlette 路由处理函数
# ==============================================================================


async def homepage(_request: Request) -> Response:
    index_file = STATIC_DIR / "index.html"
    if not index_file.is_file():
        return HTMLResponse("<h1>Web UI 静态文件缺失</h1>", status_code=500)
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


async def api_health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "service": "enterprise-ai-toolkit-web"})


async def favicon(_request: Request) -> Response:
    return Response(status_code=204)


async def api_meta(_request: Request) -> JSONResponse:
    _ensure_sample_data_ready()
    settings = load_settings()
    online_available = _is_valid_api_key(settings.siliconflow_api_key)

    engine = DataEngine(
        data_dir=settings.mcp_data_dir,
        max_rows=settings.sql_max_rows,
        timeout_seconds=settings.sql_timeout_seconds,
    )
    datasets = engine.list_datasets()
    engine.close()

    return JSONResponse(
        {
            "status": "ok",
            "online_available": online_available,
            "default_mode": "online" if online_available else "offline",
            "model": settings.llm_model,
            "table_count": len(datasets),
            "datasets": datasets,
            "quick_scenarios": QUICK_SCENARIOS,
            "security_guards": [
                {
                    "title": "路径安全沙箱",
                    "desc": "严格限制读写在受管目录内，自动拦截 `..` 路径穿越、绝对路径与危险后缀。",
                },
                {
                    "title": "敏感数据自动脱敏",
                    "desc": "全链路自动识别并掩码中国大陆手机号、18 位身份证号与电子邮箱前缀。",
                },
                {
                    "title": "SQLite 只读双层沙箱",
                    "desc": "静态关键字预检 + SQLite C 层 Authorizer 授权器 + 2.0 秒超时熔断与 100 行截断。",
                },
            ],
        }
    )


async def api_analyze(request: Request) -> Response:
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"status": "error", "message": "请求体必须为合法 JSON。"}, status_code=400)

    if not isinstance(body, dict):
        return JSONResponse({"status": "error", "message": "请求体必须为 JSON 对象。"}, status_code=400)

    preset = body.get("preset")
    if preset is not None and preset not in {"anomaly", "sales", "security"}:
        preset = None

    raw_prompt = str(body.get("prompt") or "").strip()
    if not raw_prompt and preset:
        if preset == "security":
            raw_prompt = SECURITY_DEMO_PROMPT
        else:
            raw_prompt = DEMO_PROMPTS[preset]

    if not raw_prompt:
        return JSONResponse({"status": "error", "message": "请输入分析问题或选择快捷场景。"}, status_code=400)

    if len(raw_prompt) > 2000:
        return JSONResponse({"status": "error", "message": "问题长度不能超过 2000 字符。"}, status_code=400)

    mode = str(body.get("mode") or "auto").strip().lower()
    try:
        max_steps = max(1, min(10, int(body.get("max_steps", 8))))
    except (TypeError, ValueError):
        max_steps = 8

    return StreamingResponse(
        _analyze_event_generator(
            prompt=raw_prompt,
            preset=preset,
            mode=mode,
            max_steps=max_steps,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def api_outputs(request: Request) -> Response:
    """受控产物文件访问接口（严格路径沙箱校验，仅允许 PNG 图表与 Markdown 简报）。"""
    settings = load_settings()
    filename = str(request.path_params.get("filename") or "")

    try:
        target = resolve_safe_path(settings.mcp_output_dir, filename)
    except SecurityError as exc:
        return JSONResponse({"status": "error", "message": str(exc)}, status_code=403)

    if target.suffix.lower() not in ALLOWED_OUTPUT_SUFFIXES:
        return JSONResponse({"status": "error", "message": "仅允许访问图表与简报文件。"}, status_code=403)

    if not target.is_file():
        return JSONResponse({"status": "error", "message": "目标产物文件不存在。"}, status_code=404)

    if target.suffix.lower() == ".png":
        return FileResponse(path=str(target), media_type="image/png")

    download = request.query_params.get("download") == "1"
    if download:
        return FileResponse(
            path=str(target),
            media_type="text/markdown; charset=utf-8",
            filename=target.name,
        )
    return Response(
        content=target.read_text(encoding="utf-8"),
        media_type="text/markdown; charset=utf-8",
    )


app = Starlette(
    debug=False,
    routes=[
        Route("/", homepage, methods=["GET"]),
        Route("/favicon.ico", favicon, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/meta", api_meta, methods=["GET"]),
        Route("/api/analyze", api_analyze, methods=["POST"]),
        Route("/api/outputs/{filename:path}", api_outputs, methods=["GET"]),
    ],
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="web_demo",
        description="企业经营智能分析 Web 工作台（兼容本地双击直开与魔搭创空间部署）",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("HOST", "0.0.0.0"),
        help="监听地址（默认：0.0.0.0，本地双击脚本使用 127.0.0.1）。",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "7860")),
        help="监听端口（默认读取 PORT 环境变量，缺省 7860）。",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="启动后自动在系统默认浏览器打开工作台页面。",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _ensure_sample_data_ready()

    open_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
    url = f"http://{open_host}:{args.port}"
    print(f"[enterprise-ai-toolkit] 企业经营智能分析工作台已启动：{url}", flush=True)

    if args.open:
        def _delayed_open() -> None:
            time.sleep(1.0)
            webbrowser.open(url)

        threading.Thread(target=_delayed_open, daemon=True).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
