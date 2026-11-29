"""企业经营报表 MCP Server（`biz-report-mcp`）全量功能与协议测试。

覆盖：
1. Resources / Tools / Prompts 注册完整性；
2. 2 个只读 Resources（`report://catalog`、`report://schema/{table_name}`）含空值率与脱敏校验；
3. 5 个标准 Tools 的正常路径、错误自修正提示、路径穿越拦截与脱敏兜底；
4. 2 个业务 SOP Prompts；
5. `stderr` 日志严格隔离与 CLI 参数解析；
6. 真实 `stdio` 子进程端到端 MCP JSON-RPC 握手与调用验证；
7. `streamable-http` Starlette ASGI 路由挂载验证。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from mcp_server import server as srv

_RAW_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


@pytest.fixture
def isolated_output_dir(tmp_path: Path):
    """为涉及文件输出的测试提供隔离输出目录，避免污染项目 `outputs/`。"""
    srv.set_runtime_overrides(output_dir=tmp_path)
    try:
        yield tmp_path
    finally:
        srv.reset_runtime_overrides()


class TestMcpRegistrations:
    """校验 MCP Server 名称及全部 Resources / Tools / Prompts 注册情况。"""

    async def test_server_metadata_and_capabilities(self) -> None:
        assert srv.mcp.name == "biz-report-mcp"

        tools = await srv.mcp.list_tools()
        assert {t.name for t in tools} == {
            "list_datasets",
            "inspect_dataset",
            "query_business_data",
            "generate_report_chart",
            "export_summary_markdown",
        }

        resources = await srv.mcp.list_resources()
        assert {str(r.uri) for r in resources} == {"report://catalog"}

        templates = await srv.mcp.list_resource_templates()
        assert {t.uri_template for t in templates} == {"report://schema/{table_name}"}

        prompts = await srv.mcp.list_prompts()
        assert {p.name for p in prompts} == {
            "monthly_sales_review",
            "anomaly_detection_audit",
        }


class TestMcpResources:
    """校验 `report://catalog` 与 `report://schema/{table_name}` 只读资源。"""

    def test_catalog_resource(self) -> None:
        payload = json.loads(srv.get_report_catalog())
        assert payload["server"] == "biz-report-mcp"
        assert payload["table_count"] >= 4

        tables = {item["table_name"]: item for item in payload["datasets"]}
        assert "monthly_sales_2026__sales_orders" in tables
        assert tables["sku_inventory"]["source_type"] == "csv"
        assert tables["sku_inventory"]["row_count"] > 0
        assert (
            tables["sku_inventory"]["schema_resource_uri"]
            == "report://schema/sku_inventory"
        )

    def test_schema_resource_contains_null_rate_and_masked_samples(self) -> None:
        payload = json.loads(srv.get_report_schema("monthly_sales_2026__sales_orders"))
        assert payload["status"] == "ok"
        assert payload["table_name"] == "monthly_sales_2026__sales_orders"
        assert len(payload["columns"]) > 0
        for col in payload["columns"]:
            assert "null_rate" in col
            assert "null_rate_pct" in col
            assert 0.0 <= col["null_rate"] <= 1.0

        # 确认脱敏样例无明文手机号泄露
        raw_text = json.dumps(payload["sample_rows"], ensure_ascii=False)
        assert not _RAW_PHONE_RE.search(raw_text)

    def test_schema_resource_unknown_table_returns_available_list(self) -> None:
        payload = json.loads(srv.get_report_schema("unknown_table"))
        assert payload["status"] == "error"
        assert payload["error_type"] == "TableNotFound"
        assert "sku_inventory" in payload["available_tables"]


class TestMcpTools:
    """校验 5 个 MCP 工具的正常调用、报错自修正与安全防线。"""

    def test_list_datasets_tool(self) -> None:
        payload = json.loads(srv.list_datasets())
        assert payload["status"] == "ok"
        assert payload["table_count"] >= 4
        names = [item["table_name"] for item in payload["datasets"]]
        assert "monthly_sales_2026__channel_budget" in names

    def test_inspect_dataset_tool_success_and_missing(self) -> None:
        ok_payload = json.loads(srv.inspect_dataset("sku_inventory"))
        assert ok_payload["status"] == "ok"
        assert ok_payload["source_type"] == "csv"
        assert "numeric_columns" in ok_payload
        assert "categorical_columns" in ok_payload
        assert all("null_rate" in c for c in ok_payload["columns"])

        err_payload = json.loads(srv.inspect_dataset("does_not_exist"))
        assert err_payload["status"] == "error"
        assert "sku_inventory" in err_payload["available_tables"]

    def test_query_business_data_success_and_masking(self) -> None:
        payload = json.loads(
            srv.query_business_data(
                "SELECT order_id, channel, revenue, customer_phone "
                "FROM monthly_sales_2026__sales_orders LIMIT 5"
            )
        )
        assert payload["status"] == "ok"
        assert payload["row_count"] == 5
        for row in payload["rows"]:
            assert not _RAW_PHONE_RE.search(str(row["customer_phone"]))
            assert "****" in str(row["customer_phone"])

    def test_query_business_data_errors_include_self_correction_hints(self) -> None:
        # 1. SQL 注入/写操作被安全沙箱拦截
        sec_payload = json.loads(srv.query_business_data("DROP TABLE sku_inventory"))
        assert sec_payload["status"] == "error"
        assert sec_payload["error_type"] == "SecurityError"
        assert "sku_inventory" in sec_payload["available_tables"]
        assert "hint" in sec_payload

        # 2. 表名/列名拼错返回 SQL 错误及表列清单，方便 LLM 自修正
        sql_err_payload = json.loads(
            srv.query_business_data("SELECT * FROM wrong_table_name LIMIT 3")
        )
        assert sql_err_payload["status"] == "error"
        assert sql_err_payload["error_type"] == "SQLError"
        assert "monthly_sales_2026__sales_orders" in sql_err_payload["available_tables"]
        assert "sku_inventory" in sql_err_payload["table_columns"]

    def test_generate_report_chart_tool(self, isolated_output_dir: Path) -> None:
        ok_payload = json.loads(
            srv.generate_report_chart(
                title="2026年10月渠道 GMV 对比",
                chart_type="bar",
                labels=["抖音", "天猫", "京东"],
                values=[210.5, 180.0, 145.2],
                unit="万元",
                subtitle="单元验证图表",
            )
        )
        assert ok_payload["status"] == "ok"
        chart_path = Path(ok_payload["file_path"])
        assert chart_path.is_file()
        assert chart_path.parent == isolated_output_dir

        err_payload = json.loads(
            srv.generate_report_chart(
                title="错误饼图",
                chart_type="pie",
                labels=["A", "B"],
                values=[10.0, -2.0],
            )
        )
        assert err_payload["status"] == "error"
        assert err_payload["error_type"] == "ValueError"

    def test_export_summary_markdown_success_and_security(
        self, isolated_output_dir: Path
    ) -> None:
        chart_payload = json.loads(
            srv.generate_report_chart(
                title="渠道趋势",
                chart_type="line",
                labels=["8月", "9月", "10月"],
                values=[100.0, 120.0, 155.0],
                unit="万元",
            )
        )

        # 正常导出（自动补全 .md 后缀、脱敏手机号、嵌入图表相对路径）
        ok_payload = json.loads(
            srv.export_summary_markdown(
                filename="monthly_review_202610",
                title="2026年10月经营复盘报告",
                key_findings=[
                    "抖音渠道 10 月 GMV 环比增长 29.2%。",
                    "售后回访联系人 13812345678 应自动脱敏。",
                ],
                markdown_table="| 渠道 | GMV(万元) |\n| --- | ---: |\n| 抖音 | 155.0 |",
                chart_paths=[chart_payload["file_path"]],
            )
        )
        assert ok_payload["status"] == "ok"
        assert ok_payload["filename"] == "monthly_review_202610.md"
        md_file = Path(ok_payload["file_path"])
        assert md_file.is_file()

        content = md_file.read_text(encoding="utf-8")
        assert "# 2026年10月经营复盘报告" in content
        assert "138****5678" in content
        assert "13812345678" not in content
        assert f"({chart_payload['filename']})" in content
        assert ok_payload["charts_embedded"][0]["exists_in_output_dir"] is True

        # 路径穿越与非法扩展名必须全部拦截，且不写入任何文件
        for bad_name in (
            "../outside.md",
            "..\\outside.md",
            "sub/../../escape.md",
            "C:\\Windows\\Temp\\evil.md",
            "/tmp/evil.md",
            "payload.py",
            "script.bat",
            "bad\x00name.md",
        ):
            err = json.loads(
                srv.export_summary_markdown(
                    filename=bad_name,
                    title="非法导出",
                    key_findings=["测试拦截"],
                )
            )
            assert err["status"] == "error", f"应拦截非法文件名：{bad_name}"
            assert err["error_type"] == "SecurityError"

        assert not (isolated_output_dir.parent / "outside.md").exists()


class TestMcpPromptsAndCli:
    """校验 Prompts 模板、日志 stderr 隔离与双传输 CLI 配置。"""

    def test_prompts_content(self) -> None:
        p1 = srv.monthly_sales_review(month="2026-10")
        assert "2026-10" in p1
        assert "query_business_data" in p1
        assert "export_summary_markdown" in p1

        p2 = srv.anomaly_detection_audit()
        assert "after_sales_log__tickets" in p2
        assert "sku_inventory" in p2
        assert "generate_report_chart" in p2

    def test_logging_strictly_uses_stderr(self) -> None:
        srv.configure_stderr_logging("INFO")
        root_handlers = logging.getLogger().handlers
        assert len(root_handlers) >= 1
        for handler in root_handlers:
            if isinstance(handler, logging.StreamHandler):
                assert handler.stream is sys.stderr

    def test_cli_arg_parser(self) -> None:
        parser = srv.build_arg_parser()

        default_args = parser.parse_args([])
        assert default_args.transport == "stdio"
        assert default_args.host == "127.0.0.1"
        assert default_args.port == 8000

        http_args = parser.parse_args(
            ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "9001"]
        )
        assert http_args.transport == "streamable-http"
        assert http_args.host == "0.0.0.0"
        assert http_args.port == 9001

    def test_streamable_http_app_mount(self) -> None:
        app = srv.mcp.streamable_http_app(host="127.0.0.1")
        route_paths = [getattr(r, "path", "") for r in app.routes]
        assert any("/mcp" in path for path in route_paths)


class TestStdioEndToEndProtocol:
    """真实拉起 `python -m mcp_server.server --transport stdio` 子进程完成端到端 MCP 协议验证。"""

    async def test_stdio_handshake_and_full_roundtrip(self) -> None:
        project_root = Path(__file__).resolve().parent.parent
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "mcp_server.server", "--transport", "stdio"],
            cwd=str(project_root),
        )

        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_result = await session.initialize()
                server_info = getattr(init_result, "server_info", None) or getattr(
                    init_result, "serverInfo"
                )
                assert server_info.name == "biz-report-mcp"

                # 1. 列出并调用 Tools
                tools_resp = await session.list_tools()
                assert {t.name for t in tools_resp.tools} == {
                    "list_datasets",
                    "inspect_dataset",
                    "query_business_data",
                    "generate_report_chart",
                    "export_summary_markdown",
                }

                call_resp = await session.call_tool(
                    "query_business_data",
                    {
                        "sql": (
                            "SELECT channel, COUNT(*) AS order_cnt, "
                            "ROUND(SUM(revenue), 2) AS total_gmv "
                            "FROM monthly_sales_2026__sales_orders "
                            "GROUP BY channel ORDER BY total_gmv DESC"
                        )
                    },
                )
                is_error = getattr(call_resp, "is_error", getattr(call_resp, "isError", False))
                assert not is_error
                tool_data = json.loads(call_resp.content[0].text)
                assert tool_data["status"] == "ok"
                assert tool_data["row_count"] >= 1

                # 2. 读取 Resources 与 Resource Templates
                res_resp = await session.list_resources()
                assert any(str(r.uri) == "report://catalog" for r in res_resp.resources)

                catalog_resp = await session.read_resource("report://catalog")
                catalog_data = json.loads(catalog_resp.contents[0].text)
                assert catalog_data["table_count"] >= 4

                schema_resp = await session.read_resource("report://schema/sku_inventory")
                schema_data = json.loads(schema_resp.contents[0].text)
                assert schema_data["status"] == "ok"
                assert schema_data["table_name"] == "sku_inventory"

                # 3. 读取 Prompts
                prompts_resp = await session.list_prompts()
                assert {p.name for p in prompts_resp.prompts} == {
                    "monthly_sales_review",
                    "anomaly_detection_audit",
                }
                prompt_resp = await session.get_prompt(
                    "monthly_sales_review", {"month": "2026-10"}
                )
                assert len(prompt_resp.messages) >= 1
                assert "2026-10" in prompt_resp.messages[0].content.text
