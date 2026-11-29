"""MCP 协议端到端自动化测试（pytest-asyncio）。

通过官方 `mcp.ClientSession` + `stdio_client` 拉起真实子进程 `python -m mcp_server.server`，
完整验证：
1. 协议握手与服务标识（`initialize`）；
2. `list_tools()` 工具清单与 JSON Schema 完整性；
3. `list_resources()`、`read_resource("report://catalog")` 及模板资源 `report://schema/{table_name}`；
4. `list_prompts()` 与 `get_prompt()`；
5. 真实 `call_tool` 执行 `query_business_data`（含跨源联表、脱敏与 SQL 注入拦截）；
6. 真实 `call_tool` 执行 `generate_report_chart` 成功在隔离目录产出合法 PNG 图表；
7. 真实 `call_tool` 执行 `export_summary_markdown` 成功产出汇报文档并拦截路径穿越。
"""

from __future__ import annotations

import json
import os
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_RAW_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@asynccontextmanager
async def open_mcp_stdio_session(output_dir: Path) -> AsyncIterator[ClientSession]:
    """拉起真实 `python -m mcp_server.server` 子进程并建立隔离输出目录的 MCP 会话。"""
    env = os.environ.copy()
    env["MCP_OUTPUT_DIR"] = str(output_dir.resolve())
    env["PYTHONUTF8"] = "1"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server"],
        cwd=str(PROJECT_ROOT),
        env=env,
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            yield session


def _extract_tool_json(call_result) -> dict:
    """从 MCP CallToolResult 提取并反序列化 JSON 负载。"""
    is_error = getattr(call_result, "is_error", getattr(call_result, "isError", False))
    assert not is_error, f"MCP 协议层返回错误：{call_result}"
    assert call_result.content, "MCP 工具返回内容为空"
    return json.loads(call_result.content[0].text)


@pytest.mark.asyncio
async def test_mcp_protocol_capabilities_resources_and_prompts(tmp_path: Path) -> None:
    """验证真实子进程 MCP 协议下的 Tools / Resources / Prompts 发现与读取。"""
    async with open_mcp_stdio_session(tmp_path) as session:
        # 1. list_tools()
        tools_resp = await session.list_tools()
        tool_map = {t.name: t for t in tools_resp.tools}
        assert set(tool_map.keys()) == {
            "list_datasets",
            "inspect_dataset",
            "query_business_data",
            "generate_report_chart",
            "export_summary_markdown",
        }
        # 校验工具具备合法的 JSON Schema（兼容 mcp 1.x inputSchema 与 2.x input_schema）
        for name, tool in tool_map.items():
            schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
            assert isinstance(schema, dict), f"工具 {name} 缺少 inputSchema"
            assert schema.get("type") == "object"

        # 2. list_resources() + read_resource("report://catalog")
        resources_resp = await session.list_resources()
        resource_uris = {str(r.uri) for r in resources_resp.resources}
        assert "report://catalog" in resource_uris

        catalog_resp = await session.read_resource("report://catalog")
        catalog_data = json.loads(catalog_resp.contents[0].text)
        assert catalog_data["server"] == "biz-report-mcp"
        assert catalog_data["table_count"] >= 4
        table_names = {item["table_name"] for item in catalog_data["datasets"]}
        assert {
            "monthly_sales_2026__sales_orders",
            "monthly_sales_2026__channel_budget",
            "sku_inventory",
            "after_sales_log__tickets",
        }.issubset(table_names)

        # 顺带校验模板资源 report://schema/{table_name}
        schema_resp = await session.read_resource("report://schema/sku_inventory")
        schema_data = json.loads(schema_resp.contents[0].text)
        assert schema_data["status"] == "ok"
        assert schema_data["table_name"] == "sku_inventory"
        assert schema_data["row_count"] == 20

        # 3. list_prompts() + get_prompt()
        prompts_resp = await session.list_prompts()
        prompt_names = {p.name for p in prompts_resp.prompts}
        assert prompt_names == {"monthly_sales_review", "anomaly_detection_audit"}

        sales_prompt = await session.get_prompt("monthly_sales_review", {"month": "2026-10"})
        assert sales_prompt.messages
        assert "2026-10" in sales_prompt.messages[0].content.text

        anomaly_prompt = await session.get_prompt("anomaly_detection_audit")
        assert anomaly_prompt.messages
        assert "after_sales_log__tickets" in anomaly_prompt.messages[0].content.text


@pytest.mark.asyncio
async def test_mcp_protocol_call_tool_query_chart_and_markdown(tmp_path: Path) -> None:
    """验证真实子进程 `call_tool` 执行 SQL 查询、生成 PNG 图表与导出 Markdown 简报闭环。"""
    async with open_mcp_stdio_session(tmp_path) as session:
        # 1. call_tool: query_business_data（跨源联表查询低库存预警 + 脱敏校验）
        query_payload = _extract_tool_json(
            await session.call_tool(
                "query_business_data",
                {
                    "sql": (
                        "SELECT o.order_id, o.channel, o.sku_id, o.revenue, o.cost, "
                        "ROUND(o.revenue - o.cost, 2) AS gross_profit, o.customer_phone "
                        "FROM monthly_sales_2026__sales_orders AS o "
                        "WHERE o.revenue < o.cost "
                        "ORDER BY gross_profit ASC"
                    )
                },
            )
        )
        assert query_payload["status"] == "ok"
        assert query_payload["row_count"] == 3
        for row in query_payload["rows"]:
            assert row["gross_profit"] < 0
            assert not _RAW_PHONE_RE.search(str(row["customer_phone"]))
            assert "****" in str(row["customer_phone"])

        # 2. call_tool: query_business_data 安全拦截测试
        blocked_payload = _extract_tool_json(
            await session.call_tool(
                "query_business_data",
                {"sql": "SELECT 1; DROP TABLE sku_inventory"},
            )
        )
        assert blocked_payload["status"] == "error"
        assert blocked_payload["error_type"] == "SecurityError"

        # 3. call_tool: generate_report_chart 真实产出 PNG 图表
        chart_payload = _extract_tool_json(
            await session.call_tool(
                "generate_report_chart",
                {
                    "title": "协议测试：低库存预警 SKU 缺口对比",
                    "chart_type": "barh",
                    "labels": ["SKU-DA01", "SKU-SW05", "SKU-SH01", "SKU-CA01"],
                    "values": [105.0, 92.0, 62.0, 48.0],
                    "unit": "件",
                    "subtitle": "MCP stdio 协议自动化验证",
                },
            )
        )
        assert chart_payload["status"] == "ok"
        png_path = Path(chart_payload["file_path"])
        assert png_path.is_file()
        assert png_path.parent.resolve() == tmp_path.resolve()
        assert png_path.suffix.lower() == ".png"
        assert png_path.stat().st_size > 10_000
        # 验证 PNG 文件魔数
        assert png_path.read_bytes()[:8] == _PNG_SIGNATURE

        # 4. call_tool: export_summary_markdown 导出简报并拦截路径穿越
        md_payload = _extract_tool_json(
            await session.call_tool(
                "export_summary_markdown",
                {
                    "filename": "protocol_e2e_summary.md",
                    "title": "MCP 协议端到端验证简报",
                    "key_findings": [
                        "发现 3 条负毛利大额折扣订单，合计亏损 4776.8 元。",
                        "发现 4 款 SKU 低于安全库存，需尽快触发补货。",
                    ],
                    "markdown_table": "| SKU | 库存缺口(件) |\n| --- | ---: |\n| SKU-DA01 | 105 |",
                    "chart_paths": [str(png_path)],
                },
            )
        )
        assert md_payload["status"] == "ok"
        md_path = Path(md_payload["file_path"])
        assert md_path.is_file()
        assert chart_payload["filename"] in md_path.read_text(encoding="utf-8")

        traversal_payload = _extract_tool_json(
            await session.call_tool(
                "export_summary_markdown",
                {
                    "filename": "..\\.env",
                    "title": "越权测试",
                    "key_findings": ["应被路径沙箱拦截"],
                },
            )
        )
        assert traversal_payload["status"] == "error"
        assert traversal_payload["error_type"] == "SecurityError"


@pytest.mark.asyncio
async def test_demo_client_agent_loop_with_real_mcp_server(tmp_path: Path) -> None:
    """验证 `demo_client/mcp_chat_demo.py` 动态转换 OpenAI Tools Schema 及多轮 Agent 闭环。"""
    from types import SimpleNamespace

    from demo_client.mcp_chat_demo import (
        ConsolePrinter,
        mcp_tools_to_openai_schema,
        run_agent_loop,
    )

    # 构造模拟 OpenAI 响应序列：第 1 轮查低库存，第 2 轮画图，第 3 轮输出最终总结
    class _FakeCompletions:
        def __init__(self) -> None:
            self.call_count = 0

        async def create(self, **kwargs):
            self.call_count += 1
            if self.call_count == 1:
                assert "tools" in kwargs and len(kwargs["tools"]) == 5
                tc = SimpleNamespace(
                    id="call_step_1",
                    function=SimpleNamespace(
                        name="query_business_data",
                        arguments=json.dumps(
                            {
                                "sql": (
                                    "SELECT sku_id, (safety_stock - current_stock) AS gap "
                                    "FROM sku_inventory WHERE current_stock < safety_stock "
                                    "ORDER BY gap DESC"
                                )
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
                msg = SimpleNamespace(content="先查询低库存预警 SKU。", tool_calls=[tc])
            elif self.call_count == 2:
                tc = SimpleNamespace(
                    id="call_step_2",
                    function=SimpleNamespace(
                        name="generate_report_chart",
                        arguments=json.dumps(
                            {
                                "title": "Agent 闭环测试：低库存缺口",
                                "chart_type": "barh",
                                "labels": ["SKU-DA01", "SKU-SW05", "SKU-SH01", "SKU-CA01"],
                                "values": [105, 92, 62, 48],
                                "unit": "件",
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
                msg = SimpleNamespace(content="生成低库存缺口图表。", tool_calls=[tc])
            else:
                msg = SimpleNamespace(
                    content="已完成低库存预警排查并生成图表，共检出 4 款急需补货 SKU。",
                    tool_calls=[],
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    fake_openai = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

    async with open_mcp_stdio_session(tmp_path) as session:
        tools_resp = await session.list_tools()
        openai_tools = mcp_tools_to_openai_schema(tools_resp.tools)
        assert len(openai_tools) == 5
        for item in openai_tools:
            assert item["type"] == "function"
            assert "name" in item["function"]
            assert item["function"]["parameters"]["type"] == "object"

        run_res = await run_agent_loop(
            session=session,
            openai_client=fake_openai,
            model="mock-deepseek-v3",
            user_prompt="排查低库存并画图",
            openai_tools=openai_tools,
            max_steps=8,
            printer=ConsolePrinter(use_color=False),
        )
        assert run_res.steps_used == 3
        assert run_res.tool_calls_count == 2
        assert "4 款" in run_res.final_answer
        assert len(run_res.artifacts) == 1
        assert Path(run_res.artifacts[0]["path"]).is_file()

