"""企业经营报表分析 MCP Server（服务名：`biz-report-mcp`）。

基于官方 Python `mcp` SDK 构建（兼容 `mcp` 2.x `MCPServer` 与 1.x `FastMCP`）：
- Resources（只读上下文资源）：
  - `report://catalog`：返回受管目录中全部可用逻辑表清单、来源类型与行数（JSON）。
  - `report://schema/{table_name}`：返回指定表的完整 Schema、空值率与脱敏样例（JSON）。
- Tools（5 个标准化工具）：
  - `list_datasets`
  - `inspect_dataset`
  - `query_business_data`
  - `generate_report_chart`
  - `export_summary_markdown`
- Prompts（2 个业务 SOP 模板）：
  - `monthly_sales_review`
  - `anomaly_detection_audit`
- 双传输协议 CLI 入口：
  - `--transport stdio`（默认，适用于 Antigravity / Cursor / OpenCode / Claude Desktop 本地挂载）
  - `--transport streamable-http --host 127.0.0.1 --port 8000`（适用于 Dify 等远程 HTTP MCP 客户端）

注意：`stdio` 模式下严禁向 `stdout` 写入任何非 JSON-RPC 文本，所有日志强制定向至 `stderr`。
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

# 兼容直接以脚本方式运行 `python mcp_server/server.py` 时的模块导入路径
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# 兼容官方 mcp SDK v2（MCPServer）与 v1（FastMCP）
try:
    from mcp.server.mcpserver import MCPServer as FastMCP

    _MCP_SDK_MAJOR = 2
except ModuleNotFoundError:  # pragma: no cover - 兼容 mcp 1.x 环境
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]

    _MCP_SDK_MAJOR = 1

from mcp_server.chart_engine import render_chart
from mcp_server.config import load_settings
from mcp_server.data_engine import DataEngine, get_default_engine
from mcp_server.security import SecurityError, mask_sensitive_value, resolve_safe_path

SERVER_NAME = "biz-report-mcp"
SERVER_INSTRUCTIONS = (
    "企业经营报表只读分析与可视化服务（biz-report-mcp）。"
    "请优先通过 `list_datasets` 或资源 `report://catalog` 盘点可用逻辑表，"
    "再用 `inspect_dataset` / `report://schema/{table_name}` 核对字段与口径，"
    "随后使用 `query_business_data` 执行只读 SQLite 聚合或跨表关联分析，"
    "并结合 `generate_report_chart` 与 `export_summary_markdown` 沉淀可视化与可汇报文档。"
)

_ALLOWED_MARKDOWN_SUFFIXES: frozenset[str] = frozenset({".md", ".markdown"})


def configure_stderr_logging(level: str = "INFO") -> logging.Logger:
    """配置全局日志严格输出到 `sys.stderr`，确保 `stdio` 模式 JSON-RPC 帧不被污染。"""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    # 清除所有可能指向 stdout 的既有 Handler，统一绑定 stderr
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(numeric_level)
    stderr_handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root_logger.addHandler(stderr_handler)

    server_logger = logging.getLogger(SERVER_NAME)
    server_logger.setLevel(numeric_level)
    return server_logger


logger = configure_stderr_logging("INFO")


# ==============================================================================
# 运行时依赖获取（支持单元测试注入隔离引擎与输出目录）
# ==============================================================================

_engine_override: DataEngine | None = None
_output_dir_override: Path | None = None


def set_runtime_overrides(
    *,
    engine: DataEngine | None = None,
    output_dir: Path | str | None = None,
) -> None:
    """仅供测试或嵌入式宿主替换默认 DataEngine 与输出目录。"""
    global _engine_override, _output_dir_override
    _engine_override = engine
    _output_dir_override = Path(output_dir).resolve() if output_dir is not None else None


def reset_runtime_overrides() -> None:
    """恢复默认全局配置与数据引擎单例。"""
    global _engine_override, _output_dir_override
    _engine_override = None
    _output_dir_override = None


def _get_engine() -> DataEngine:
    return _engine_override if _engine_override is not None else get_default_engine()


def _get_output_dir() -> Path:
    if _output_dir_override is not None:
        _output_dir_override.mkdir(parents=True, exist_ok=True)
        return _output_dir_override
    return load_settings().ensure_output_dir()


def _to_json(payload: dict[str, Any]) -> str:
    """统一将结构化结果序列化为可读 UTF-8 JSON 字符串。"""
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def _enrich_schema_with_null_rates(schema: dict[str, Any]) -> dict[str, Any]:
    """为 Schema 的每一列补充标准 `null_rate`（0~1）与 `null_rate_pct`（百分比字符串）。"""
    row_count = int(schema.get("row_count", 0))
    enriched_columns: list[dict[str, Any]] = []
    for col in schema.get("columns", []):
        col_copy = dict(col)
        null_count = int(col_copy.get("null_count", 0))
        null_rate = round(null_count / row_count, 4) if row_count > 0 else 0.0
        col_copy["null_rate"] = null_rate
        col_copy["null_rate_pct"] = f"{null_rate * 100:.2f}%"
        enriched_columns.append(col_copy)

    enriched = dict(schema)
    enriched["columns"] = enriched_columns
    return enriched


def _build_available_tables_summary(engine: DataEngine) -> tuple[list[str], dict[str, list[str]]]:
    """提取当前可用逻辑表名及各表列名，用于错误响应中辅助 LLM 自我修正。"""
    datasets = engine.list_datasets()
    table_names = [item["table_name"] for item in datasets]
    table_columns = {item["table_name"]: item["columns"] for item in datasets}
    return table_names, table_columns


# ==============================================================================
# 初始化 FastMCP / MCPServer 实例
# ==============================================================================

mcp = FastMCP(
    name=SERVER_NAME,
    instructions=SERVER_INSTRUCTIONS,
)


# ==============================================================================
# 1. Resources（只读上下文资源）
# ==============================================================================


@mcp.resource(
    "report://catalog",
    name="business_report_catalog",
    title="企业经营报表目录",
    description="返回当前受管目录中全部可用逻辑表清单、来源文件、来源类型和行数（JSON）。",
    mime_type="application/json",
)
def get_report_catalog() -> str:
    """返回受管数据目录中所有可用逻辑表的清单（JSON）。"""
    engine = _get_engine()
    datasets = engine.list_datasets()
    catalog_items = [
        {
            "table_name": item["table_name"],
            "source_file": item["source_file"],
            "source_type": item["source_type"],
            "source_section": item["source_section"],
            "row_count": item["row_count"],
            "column_count": item["column_count"],
            "columns": item["columns"],
            "schema_resource_uri": f"report://schema/{item['table_name']}",
        }
        for item in datasets
    ]
    return _to_json(
        {
            "server": SERVER_NAME,
            "data_dir": str(engine.data_dir),
            "table_count": len(catalog_items),
            "datasets": catalog_items,
        }
    )


@mcp.resource(
    "report://schema/{table_name}",
    name="business_report_schema",
    title="逻辑表结构与脱敏样例",
    description="返回指定逻辑表的完整 Schema（字段类型、空值数、空值率、去重数）与脱敏样例行（JSON）。",
    mime_type="application/json",
)
def get_report_schema(table_name: str) -> str:
    """返回指定逻辑表的完整 Schema、空值率与脱敏样例（JSON）。"""
    engine = _get_engine()
    try:
        schema = engine.get_dataset_schema(table_name, sample_rows=5)
    except KeyError as exc:
        available_tables, _ = _build_available_tables_summary(engine)
        return _to_json(
            {
                "status": "error",
                "error_type": "TableNotFound",
                "message": str(exc),
                "requested_table": table_name,
                "available_tables": available_tables,
                "hint": "请从 `available_tables` 中选择正确的逻辑表名，或先读取 `report://catalog`。",
            }
        )

    enriched = _enrich_schema_with_null_rates(schema)
    return _to_json(
        {
            "status": "ok",
            "resource_uri": f"report://schema/{table_name}",
            **enriched,
        }
    )


# ==============================================================================
# 2. Tools（5 个标准化工具）
# ==============================================================================


@mcp.tool()
def list_datasets() -> str:
    """列出企业受管数据目录中当前已加载的全部可用逻辑表清单。

    返回 JSON 字符串，包含每张逻辑表的 `table_name`、`source_file`、`source_type`
    （`xlsx` / `csv` / `sqlite`）、`source_section`、`row_count`、`column_count` 与 `columns`。
    建议在编写任何 SQL 查询前先调用本工具确认准确表名。
    """
    engine = _get_engine()
    datasets = engine.list_datasets()
    return _to_json(
        {
            "status": "ok",
            "data_dir": str(engine.data_dir),
            "table_count": len(datasets),
            "datasets": datasets,
            "hint": "可对任意 `table_name` 调用 `inspect_dataset` 查看字段类型、空值率、统计画像与脱敏样例，或直接用 `query_business_data` 执行只读 SQLite 跨表关联查询。",
        }
    )


@mcp.tool()
def inspect_dataset(table_name: str) -> str:
    """查看指定逻辑表的完整 Schema、空值率、脱敏样例行与数据统计画像。

    Args:
        table_name: 逻辑表名（可通过 `list_datasets` 获取，例如 `monthly_sales_2026__sales_orders`、`sku_inventory`）。

    Returns:
        JSON 字符串，包含字段类型、空值数/空值率、去重值数、脱敏样例行、数值列分布统计、
        分类列 Top-K 频次（已脱敏）、日期列时间跨度及重复行数。
    """
    engine = _get_engine()
    try:
        schema = _enrich_schema_with_null_rates(engine.get_dataset_schema(table_name, sample_rows=5))
        profile = engine.get_dataset_profile(table_name, top_k=5)
    except KeyError as exc:
        available_tables, _ = _build_available_tables_summary(engine)
        return _to_json(
            {
                "status": "error",
                "error_type": "TableNotFound",
                "message": str(exc),
                "requested_table": table_name,
                "available_tables": available_tables,
                "hint": "请检查表名拼写，并从 `available_tables` 中选择正确的逻辑表名重试。",
            }
        )

    return _to_json(
        {
            "status": "ok",
            "table_name": schema["table_name"],
            "source_file": schema["source_file"],
            "source_type": schema["source_type"],
            "source_section": schema["source_section"],
            "row_count": schema["row_count"],
            "column_count": schema["column_count"],
            "duplicate_row_count": profile["duplicate_row_count"],
            "columns": schema["columns"],
            "sample_rows": schema["sample_rows"],
            "numeric_columns": profile["numeric_columns"],
            "categorical_columns": profile["categorical_columns"],
            "date_ranges": profile["date_ranges"],
        }
    )


@mcp.tool()
def query_business_data(sql: str) -> str:
    """在只读安全沙箱中执行 SQLite 查询并返回自动脱敏后的结构化结果。

    支持跨 `.xlsx` / `.csv` / `.db` 逻辑表执行 `SELECT` / `WITH ... SELECT`、`JOIN`、`GROUP BY`、
    窗口函数及聚合计算。所有写操作（`INSERT`/`UPDATE`/`DELETE`/`DROP`/`PRAGMA` 等）、多语句注入与
    慢查询超时均会被安全沙箱拦截；查询结果中的手机号、身份证号、邮箱会自动脱敏。

    Args:
        sql: 单条只读 SQLite `SELECT` 或 `WITH ... SELECT` 查询语句。

    Returns:
        JSON 字符串。成功时返回 `columns`、`rows`、`row_count`、`truncated`、`execution_ms`；
        失败时返回错误类型、修复建议以及当前可用表清单与列清单，便于自我修正。
    """
    engine = _get_engine()
    try:
        result = engine.execute_query(sql)
    except SecurityError as exc:
        available_tables, table_columns = _build_available_tables_summary(engine)
        logger.warning("SQL 安全沙箱拦截：%s | SQL=%s", exc, sql)
        return _to_json(
            {
                "status": "error",
                "error_type": "SecurityError",
                "message": str(exc),
                "hint": "本工具仅支持单条只读 SELECT 或 WITH ... SELECT 查询，且单次执行不得超过超时上限。请移除写操作、分号多语句或复杂笛卡尔积后重试。",
                "available_tables": available_tables,
                "table_columns": table_columns,
            }
        )
    except sqlite3.Error as exc:
        available_tables, table_columns = _build_available_tables_summary(engine)
        logger.warning("SQLite 查询执行失败：%s | SQL=%s", exc, sql)
        return _to_json(
            {
                "status": "error",
                "error_type": "SQLError",
                "message": f"SQLite 执行报错：{exc}",
                "hint": "请核对表名、列名与 SQLite 语法（注意逻辑表名通常包含双下划线 `__`）。参考下方 `available_tables` 与 `table_columns` 修正后重试。",
                "available_tables": available_tables,
                "table_columns": table_columns,
            }
        )
    except Exception as exc:  # pragma: no cover - 兜底未知异常
        available_tables, _ = _build_available_tables_summary(engine)
        logger.exception("执行 query_business_data 发生未预期异常")
        return _to_json(
            {
                "status": "error",
                "error_type": type(exc).__name__,
                "message": str(exc),
                "hint": "请检查 SQL 语句格式，或先调用 `list_datasets` / `inspect_dataset` 确认表结构。",
                "available_tables": available_tables,
            }
        )

    return _to_json(
        {
            "status": "ok",
            **result,
        }
    )


@mcp.tool()
def generate_report_chart(
    title: str,
    chart_type: Literal["bar", "barh", "line", "pie"],
    labels: list[str],
    values: list[float],
    unit: str = "",
    subtitle: str = "",
) -> str:
    """根据聚合分析结果渲染高清中文商务图表（200 DPI PNG）并保存至受控输出目录。

    Args:
        title: 图表主标题（建议使用简洁中文业务标题，如“2026年10月各渠道 GMV 对比”）。
        chart_type: 图表类型，支持 `"bar"`（纵向柱状图）、`"barh"`（横向条形图）、
            `"line"`（趋势折线图）、`"pie"`（占比饼图，超过 6 项自动归并为“其他”）。
        labels: 分类或时间轴标签列表，与 `values` 一一对应。
        values: 数值列表，与 `labels` 长度一致（`pie` 类型不允许负数且总和须大于 0）。
        unit: 数值单位，如 `"元"`、`"万元"`、`"%"`、`"件"`，默认空字符串。
        subtitle: 可选副标题或统计口径说明，默认空字符串。

    Returns:
        JSON 字符串，包含生成的 `file_path`、`filename`、中文字体及极值统计摘要 `summary`。
    """
    try:
        chart_result = render_chart(
            title=title,
            chart_type=chart_type,
            labels=labels,
            values=values,
            unit=unit,
            subtitle=subtitle,
            output_dir=_get_output_dir(),
        )
    except (ValueError, SecurityError) as exc:
        logger.warning("图表生成参数或安全校验失败：%s", exc)
        return _to_json(
            {
                "status": "error",
                "error_type": type(exc).__name__,
                "message": str(exc),
                "hint": "请检查 `chart_type`（仅支持 bar/barh/line/pie）、`labels` 与 `values` 长度是否一致，以及饼图是否包含负数或零总和。",
            }
        )

    return _to_json(
        {
            "status": "ok",
            **chart_result,
        }
    )


def _normalize_chart_markdown_link(raw_chart_path: str, output_dir: Path) -> tuple[str, str, bool]:
    """将图表路径规范化为适合嵌入 Markdown 报告的相对链接，返回 `(alt_text, md_link, exists)`。"""
    cleaned = raw_chart_path.strip()
    candidate = Path(cleaned)

    resolved: Path | None = None
    if candidate.is_absolute():
        resolved_abs = candidate.resolve()
        try:
            rel_to_out = resolved_abs.relative_to(output_dir)
            resolved = resolved_abs
            md_link = rel_to_out.as_posix()
        except ValueError:
            # 若图表位于受控输出目录外，仅保留其 basename 避免泄露绝对主机路径
            md_link = resolved_abs.name
    else:
        try:
            resolved = resolve_safe_path(output_dir, cleaned)
            md_link = resolved.relative_to(output_dir).as_posix()
        except SecurityError:
            md_link = Path(cleaned).name

    exists = bool(resolved is not None and resolved.is_file())
    alt_text = Path(md_link).stem or "业务分析图表"
    return alt_text, md_link, exists


@mcp.tool()
def export_summary_markdown(
    filename: str,
    title: str,
    key_findings: list[str],
    markdown_table: str = "",
    chart_paths: list[str] = [],  # noqa: B006 - 保持明确 JSON Schema 数组签名且函数内只读复制
) -> str:
    """将经营分析结论、明细数据表与图表汇总导出为标准 Markdown 汇报文档。

    内置路径安全沙箱校验，严格拦截 `..` 路径穿越、绝对路径越权、空字节及非 `.md`/`.markdown`
    危险扩展名；同时对写入内容执行敏感信息脱敏兜底，确保报告安全合规。

    Args:
        filename: 导出文件名（相对于受控输出目录 `MCP_OUTPUT_DIR`，如 `"2026_10_sales_review.md"`；
            若省略 `.md` 后缀将自动补全；严禁包含 `..` 或绝对路径）。
        title: 报告主标题。
        key_findings: 核心业务发现列表（至少 1 条建议性或事实性结论）。
        markdown_table: 可选的 Markdown 表格字符串（如关键指标汇总表或渠道对比表）。
        chart_paths: 可选的图表文件路径列表（支持 `generate_report_chart` 返回的 `file_path` 或 `filename`）。

    Returns:
        JSON 字符串，包含导出的 `file_path`、`filename`、`bytes_written`、`findings_count` 与 `charts_embedded`。
    """
    output_dir = _get_output_dir()

    if not isinstance(title, str) or not title.strip():
        return _to_json(
            {
                "status": "error",
                "error_type": "ValueError",
                "message": "报告标题 `title` 不能为空。",
                "hint": "请提供清晰的中文报告标题。",
            }
        )

    cleaned_findings = [str(item).strip() for item in key_findings if str(item).strip()]
    if not cleaned_findings:
        return _to_json(
            {
                "status": "error",
                "error_type": "ValueError",
                "message": "核心发现 `key_findings` 不能为空列表。",
                "hint": "请至少提供 1 条基于查询数据的核心业务发现。",
            }
        )

    if not isinstance(filename, str) or not filename.strip():
        return _to_json(
            {
                "status": "error",
                "error_type": "SecurityError",
                "message": "导出文件名 `filename` 不能为空。",
                "hint": "请传入安全的文件名（例如 `monthly_review_202610.md`）。",
            }
        )

    raw_name = filename.strip()
    # 先对原始输入执行路径沙箱检查，确保任何穿越/绝对路径在补全后缀前即被拦截
    try:
        candidate_path = resolve_safe_path(output_dir, raw_name)
    except SecurityError as exc:
        logger.warning("Markdown 导出路径安全拦截：%s | filename=%r", exc, filename)
        return _to_json(
            {
                "status": "error",
                "error_type": "SecurityError",
                "message": str(exc),
                "hint": "请仅传入受控输出目录内的安全相对文件名（例如 `monthly_review_202610.md`），禁止使用 `..` 或绝对路径。",
            }
        )

    suffix = candidate_path.suffix.lower()
    if not suffix:
        raw_name = f"{raw_name}.md"
        try:
            target_path = resolve_safe_path(output_dir, raw_name)
        except SecurityError as exc:
            return _to_json(
                {
                    "status": "error",
                    "error_type": "SecurityError",
                    "message": str(exc),
                    "hint": "请传入合法的 `.md` 文件名。",
                }
            )
    elif suffix not in _ALLOWED_MARKDOWN_SUFFIXES:
        return _to_json(
            {
                "status": "error",
                "error_type": "SecurityError",
                "message": f"仅允许导出 Markdown 文件（.md / .markdown），已拦截扩展名：{suffix}",
                "hint": "请将文件名后缀修改为 `.md` 后重试。",
            }
        )
    else:
        target_path = candidate_path

    # 确保受控子目录存在（若用户传入如 `reports/2026_10.md`）
    target_path.parent.mkdir(parents=True, exist_ok=True)

    # 内容安全脱敏兜底
    safe_title = str(mask_sensitive_value(title.strip()))
    safe_findings = [str(mask_sensitive_value(item)) for item in cleaned_findings]
    safe_table = str(mask_sensitive_value(markdown_table.strip())) if markdown_table else ""

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        f"# {safe_title}",
        "",
        f"> 生成时间：{generated_at}  ",
        f"> 数据来源：`{SERVER_NAME}` 企业经营报表分析引擎（已启用只读沙箱与敏感信息自动脱敏）",
        "",
        "## 一、核心经营发现",
        "",
    ]

    for idx, finding in enumerate(safe_findings, start=1):
        lines.append(f"{idx}. {finding}")

    if safe_table:
        lines.extend(
            [
                "",
                "## 二、关键指标数据表",
                "",
                safe_table,
            ]
        )

    safe_chart_inputs = [str(p).strip() for p in (chart_paths or []) if str(p).strip()]
    embedded_charts: list[dict[str, Any]] = []
    if safe_chart_inputs:
        section_no = "三" if safe_table else "二"
        lines.extend(
            [
                "",
                f"## {section_no}、数据可视化图表",
                "",
            ]
        )
        for chart_raw in safe_chart_inputs:
            alt_text, md_link, exists = _normalize_chart_markdown_link(chart_raw, output_dir)
            lines.append(f"![{alt_text}]({md_link})")
            lines.append("")
            embedded_charts.append(
                {
                    "input": chart_raw,
                    "markdown_link": md_link,
                    "exists_in_output_dir": exists,
                }
            )

    lines.extend(
        [
            "---",
            "",
            "*注：本报告由 `biz-report-mcp` 自动汇总导出，所有明细查询均经过只读 SQL 沙箱与敏感信息脱敏校验。*",
            "",
        ]
    )

    content = "\n".join(lines)
    target_path.write_text(content, encoding="utf-8")
    bytes_written = target_path.stat().st_size

    return _to_json(
        {
            "status": "ok",
            "file_path": str(target_path),
            "filename": target_path.name,
            "relative_path": target_path.relative_to(output_dir).as_posix(),
            "bytes_written": bytes_written,
            "findings_count": len(safe_findings),
            "has_markdown_table": bool(safe_table),
            "charts_embedded": embedded_charts,
        }
    )


# ==============================================================================
# 3. Prompts（2 个业务 SOP 模板）
# ==============================================================================


@mcp.prompt(
    name="monthly_sales_review",
    title="月度经营复盘 SOP",
    description="面向管理层的月度销售、毛利、渠道投放 ROI 与库存健康度全链路复盘 SOP。",
)
def monthly_sales_review(month: str = "2026-10") -> str:
    """生成指定月份的企业月度经营复盘标准作业流程（SOP）提示词。

    Args:
        month: 目标复盘月份，格式 `YYYY-MM`（默认 `"2026-10"`）。
    """
    target_month = month.strip() or "2026-10"
    return f"""你现在是企业的资深经营分析顾问，请严格按照以下 SOP 完成 **{target_month}** 的月度经营复盘，所有结论必须以工具查询返回的真实数据为唯一依据，严禁估算或编造任何数字。

### 第一步：盘点数据资产与字段口径
1. 调用 `list_datasets()`（或读取资源 `report://catalog`）获取全部可用逻辑表。
2. 对核心表（如 `monthly_sales_2026__sales_orders`、`monthly_sales_2026__channel_budget`、`sku_inventory`、`after_sales_log__tickets`）调用 `inspect_dataset(table_name)`，核对字段名、日期格式、空值率与金额口径。

### 第二步：核心经营指标 SQL 分析（使用 `query_business_data`）
请围绕目标月份 `{target_month}` 依次执行只读 SQL 分析：
1. **月度大盘与环比**：统计 `{target_month}` 及前一月的订单量、总销量、总 GMV（`revenue`）、总成本（`cost`）、毛利额（`revenue - cost`）、毛利率、退货单数与退货率（`is_returned`），计算环比变化。
2. **渠道业绩与投放 ROI**：将 `monthly_sales_2026__sales_orders` 与 `monthly_sales_2026__channel_budget` 按月份与渠道关联，核算各渠道的 GMV、毛利、广告花费（`ad_spend`）、平台佣金、促销补贴（`promo_subsidy`）、广告 ROI（`GMV / ad_spend`）及扣除投放/佣金/补贴后的净贡献。
3. **重点品类与 SKU 排名**：拆解 `{target_month}` 各品类与 Top/Bottom SKU 的销售额、毛利率及退货表现。
4. **库存与售后联动检查**：关联 `sku_inventory` 与 `after_sales_log__tickets`，核查热销 SKU 是否存在低库存断货预警，以及当月退货率偏高商品是否对应售后工单激增。

### 第三步：生成商务可视化图表（使用 `generate_report_chart`）
至少生成 2 张高清中文图表，例如：
- `{target_month}` 各渠道 GMV 或净贡献对比柱状图（`bar` / `barh`）；
- 近期月度 GMV / 退货率趋势折线图（`line`）或品类销售占比饼图（`pie`）。

### 第四步：导出可汇报 Markdown 复盘文档（使用 `export_summary_markdown`）
将核心结论、关键指标 Markdown 汇总表与生成的图表路径导出至 `monthly_sales_review_{target_month.replace('-', '')}.md`，报告内容需包含：
- 一句话管理层执行摘要；
- 关键经营亮点与核心风险点（附精准数据支撑）；
- 分部门（运营/投放/供应链/品控）可执行整改建议。
"""


@mcp.prompt(
    name="anomaly_detection_audit",
    title="跨源经营异常排查审计 SOP",
    description="跨销售订单、渠道投放、SKU 库存与售后工单的系统化异常检测与根因定位 SOP。",
)
def anomaly_detection_audit() -> str:
    """生成企业多源经营数据异常检测与根因审计标准作业流程（SOP）提示词。"""
    return """你现在是企业的经营风控与数据审计专家，请基于受管数据目录中的跨源报表（Excel 订单与预算、CSV 库存、SQLite 售后工单），严格按以下 SOP 开展全量经营异常排查与根因定位。所有结论必须通过 SQL 查询量化佐证。

### 第一步：建立全局数据视图
1. 调用 `list_datasets()` 盘点全部逻辑表；
2. 对每张表调用 `inspect_dataset(table_name)` 检查行数、日期覆盖范围、空值率与分布概况。

### 第二步：四大维度跨源异常审计（使用 `query_business_data`）
1. **品控与退货率异动审计**：
   - 按 `sku_id`、`sku_name` 与月份聚合 `monthly_sales_2026__sales_orders` 的订单量、退货量及退货率，识别明显高于大盘均值的异常 SKU 及爆发月份；
   - 联表 `after_sales_log__tickets` 按 `sku_id` 与 `fault_type` 统计售后工单量、平均处理时长（`resolution_hours`）和满意度（`satisfaction_score`），定位故障根因。
2. **供应链断货风险审计**：
   - 联合 `sku_inventory` 与 `monthly_sales_2026__sales_orders`，筛选当前库存低于安全库存（`current_stock < safety_stock`）或结合近期销量测算可售天数低于供应商补货周期（`lead_time_days`）的断货高危 SKU，标注对应供应商与缺口量。
3. **渠道投放与盈利倒挂审计**：
   - 联表 `monthly_sales_2026__sales_orders` 与 `monthly_sales_2026__channel_budget`，分月份、分渠道计算毛利、广告费（`ad_spend`）、佣金与促销补贴（`promo_subsidy`），识别 ROI 断崖式下滑、获客成本畸高或扣除投放费用后出现净亏损的异常渠道与月份。
4. **数据质量与隐私合规复核**：
   - 确认所有查询返回中的客户手机号、邮箱等敏感字段均已自动脱敏；排查是否存在负金额、异常高单价或孤立脏数据。

### 第三步：异常定位可视化（使用 `generate_report_chart`）
针对发现的最突出异常（如退货率 Top SKU 横向条形图 `barh`、异常渠道月度 ROI/净利趋势图 `line`），生成 2~3 张清晰商务图表。

### 第四步：沉淀结构化审计报告（使用 `export_summary_markdown`）
调用 `export_summary_markdown` 导出 `anomaly_detection_audit_report.md`，按风险等级（**P0 紧急止损 / P1 重点跟进 / P2 持续观察**）输出：
- 异常现象与受影响范围（精确到 SKU、渠道、月份与金额/比率）；
- 跨源数据交叉验证后的根因分析；
- 可落地的止损措施、责任团队与预期改善目标。
"""


# ==============================================================================
# 4. 双传输协议 CLI 入口
# ==============================================================================


def build_arg_parser() -> argparse.ArgumentParser:
    """构建双传输协议命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        prog=SERVER_NAME,
        description="企业经营报表分析 MCP Server（支持 stdio 与 streamable-http 双传输协议）",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP 传输协议：stdio（默认，本地直连）或 streamable-http（远程/Dify HTTP 接入）。",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="streamable-http 监听主机地址（默认：127.0.0.1）。",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="streamable-http 监听端口（默认：8000）。",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default="INFO",
        help="日志级别（所有日志严格输出至 stderr，默认：INFO）。",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """CLI 主入口：初始化数据引擎并按指定传输协议启动 MCP Server。"""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    configure_stderr_logging(args.log_level)

    # 预热数据引擎，将加载摘要记录到 stderr（绝不写入 stdout）
    engine = _get_engine()
    datasets = engine.list_datasets()
    logger.info(
        "启动 %s（transport=%s, tables=%d, data_dir=%s, output_dir=%s）",
        SERVER_NAME,
        args.transport,
        len(datasets),
        engine.data_dir,
        _get_output_dir(),
    )

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return

    logger.info(
        "%s Streamable HTTP 服务即将监听 http://%s:%d/mcp",
        SERVER_NAME,
        args.host,
        args.port,
    )
    if _MCP_SDK_MAJOR >= 2:
        mcp.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
        )
    else:  # pragma: no cover - 兼容 mcp 1.x
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
