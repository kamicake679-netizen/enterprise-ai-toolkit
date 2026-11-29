"""多源企业报表统一内存 SQLite 数据引擎。

自动扫描 `MCP_DATA_DIR` 下的 `.xlsx`、`.csv` 和 `.db` 文件，将异构数据源
统一加载为内存 SQLite 分析库中的标准逻辑表：
- `.xlsx` 按 Sheet 拆分为独立逻辑表：`{stem}__{sheet_name}`（如 `monthly_sales_2026__sales_orders`）
- `.csv` 映射为独立逻辑表：`{stem}`（如 `sku_inventory`）
- `.db` 按源库内表拆分为独立逻辑表：`{stem}__{table_name}`（如 `after_sales_log__tickets`）

对外提供数据集目录、表结构与脱敏样例、数据统计画像及受控只读 SQL 执行能力。
"""

from __future__ import annotations

import math
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pandas as pd

from mcp_server.config import load_settings
from mcp_server.security import (
    mask_rows,
    mask_sensitive_value,
    resolve_safe_path,
    validate_and_execute_readonly_sql,
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".csv", ".db"})
_ISO_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?(?:[ T]\d{2}:\d{2}:\d{2})?$")


def _sanitize_identifier(raw: str) -> str:
    """将文件名或 Sheet 名规范化为安全的 SQLite 表标识符。"""
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "_", raw.strip().lower())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = "table"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned


def _normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """清洗列头空白并将时间类型转为 ISO 字符串，保证 SQLite 查询返回可直接 JSON 序列化。"""
    out = df.copy()
    out.columns = [str(col).strip() for col in out.columns]
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.strftime("%Y-%m-%d %H:%M:%S").where(out[col].notna(), None)
    return out


def _read_csv_with_fallback(file_path: Path) -> pd.DataFrame:
    """兼容 UTF-8-SIG / UTF-8 / GB18030 中文企业 CSV 编码读取。"""
    last_err: Exception | None = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return pd.read_csv(file_path, encoding=enc)
        except UnicodeDecodeError as exc:
            last_err = exc
    raise UnicodeDecodeError(
        "utf-8",
        b"",
        0,
        1,
        f"无法解析 CSV 文件编码：{file_path.name}（最后错误：{last_err}）",
    )


def _safe_round(value: Any, digits: int = 4) -> float | None:
    """将浮点统计值安全四舍五入，过滤 NaN / Inf。"""
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return round(num, digits)


class DataEngine:
    """统一企业经营报表分析引擎（内存 SQLite 聚合层）。"""

    def __init__(
        self,
        data_dir: Path | str | None = None,
        max_rows: int | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        cfg = load_settings()
        self.data_dir: Path = Path(data_dir).resolve() if data_dir is not None else cfg.mcp_data_dir
        self.max_rows: int = max_rows if max_rows is not None else cfg.sql_max_rows
        self.timeout_seconds: float = (
            timeout_seconds if timeout_seconds is not None else cfg.sql_timeout_seconds
        )
        self._lock: threading.RLock = threading.RLock()
        self._conn: sqlite3.Connection = sqlite3.connect(":memory:", check_same_thread=False)
        self._datasets: dict[str, dict[str, Any]] = {}
        self.reload()

    def close(self) -> None:
        """关闭内存 SQLite 连接。"""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> DataEngine:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _allocate_table_name(self, candidate: str) -> str:
        """如遇重名表自动追加序号后缀，避免静默覆盖。"""
        if candidate not in self._datasets:
            return candidate
        idx = 2
        while f"{candidate}_{idx}" in self._datasets:
            idx += 1
        return f"{candidate}_{idx}"

    def _register_dataframe(
        self,
        table_name: str,
        df: pd.DataFrame,
        source_file: str,
        source_type: str,
        source_section: str,
    ) -> None:
        clean_df = _normalize_dataframe(df)
        final_name = self._allocate_table_name(table_name)
        clean_df.to_sql(final_name, self._conn, if_exists="replace", index=False)
        self._datasets[final_name] = {
            "table_name": final_name,
            "source_file": source_file,
            "source_type": source_type,
            "source_section": source_section,
            "row_count": int(len(clean_df)),
            "column_count": int(len(clean_df.columns)),
            "columns": list(clean_df.columns),
        }

    def reload(self) -> dict[str, Any]:
        """重新扫描 `data_dir` 并重建内存 SQLite 分析库。"""
        with self._lock:
            return self._reload_locked()

    def _reload_locked(self) -> dict[str, Any]:
        # 重建全新内存连接，彻底清除历史表结构
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._datasets = {}

        if not self.data_dir.exists():
            return {"data_dir": str(self.data_dir), "tables_loaded": 0, "tables": []}

        entries = sorted(self.data_dir.iterdir(), key=lambda p: p.name.lower())
        for entry in entries:
            if not entry.is_file():
                continue
            # 跳过隐藏文件、占位符与 Excel 临时锁文件
            if entry.name.startswith(".") or entry.name.startswith("~$"):
                continue
            ext = entry.suffix.lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue

            # 通过路径沙箱二次校验待加载文件
            safe_path = resolve_safe_path(self.data_dir, entry.name)
            stem = _sanitize_identifier(safe_path.stem)

            if ext == ".xlsx":
                sheets = pd.read_excel(safe_path, sheet_name=None, engine="openpyxl")
                for sheet_name, df in sheets.items():
                    safe_sheet = _sanitize_identifier(str(sheet_name))
                    logical_name = f"{stem}__{safe_sheet}"
                    self._register_dataframe(
                        table_name=logical_name,
                        df=df,
                        source_file=safe_path.name,
                        source_type="xlsx",
                        source_section=str(sheet_name),
                    )

            elif ext == ".csv":
                df = _read_csv_with_fallback(safe_path)
                self._register_dataframe(
                    table_name=stem,
                    df=df,
                    source_file=safe_path.name,
                    source_type="csv",
                    source_section=safe_path.name,
                )

            elif ext == ".db":
                uri = f"file:{safe_path.as_posix()}?mode=ro"
                with sqlite3.connect(uri, uri=True) as src_conn:
                    src_tables = [
                        row[0]
                        for row in src_conn.execute(
                            "SELECT name FROM sqlite_master "
                            "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
                            "ORDER BY name"
                        ).fetchall()
                    ]
                    for src_table in src_tables:
                        df = pd.read_sql_query(f'SELECT * FROM "{src_table}"', src_conn)
                        safe_src = _sanitize_identifier(str(src_table))
                        logical_name = f"{stem}__{safe_src}"
                        self._register_dataframe(
                            table_name=logical_name,
                            df=df,
                            source_file=safe_path.name,
                            source_type="sqlite",
                            source_section=str(src_table),
                        )

        return {
            "data_dir": str(self.data_dir),
            "tables_loaded": len(self._datasets),
            "tables": list(self._datasets.keys()),
        }

    def _require_table(self, table_name: str) -> dict[str, Any]:
        """校验逻辑表名合法性，避免元数据查询拼接未登记表名。"""
        if table_name not in self._datasets:
            available = ", ".join(sorted(self._datasets.keys())) or "（无可用表）"
            raise KeyError(f"未找到数据集 `{table_name}`。当前可用逻辑表：{available}")
        return self._datasets[table_name]

    def list_datasets(self) -> list[dict[str, Any]]:
        """列出当前内存分析库中所有可用逻辑表及其元信息。"""
        with self._lock:
            return [dict(meta) for meta in self._datasets.values()]

    def get_dataset_schema(self, table_name: str, sample_rows: int = 3) -> dict[str, Any]:
        """获取指定逻辑表的完整 Schema（列名、类型、行数、空值数及脱敏样例）。"""
        with self._lock:
            meta = self._require_table(table_name)
            limit = max(1, min(sample_rows, 20))

            pragma_rows = self._conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
            total_rows = int(self._conn.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0])

            # 拉取脱敏样例行
            sample_cursor = self._conn.execute(f'SELECT * FROM "{table_name}" LIMIT {limit}')
            col_names = [desc[0] for desc in sample_cursor.description] if sample_cursor.description else []
            raw_samples = [dict(zip(col_names, row)) for row in sample_cursor.fetchall()]
            masked_samples = mask_rows(raw_samples)

            columns_info: list[dict[str, Any]] = []
            for _, col_name, col_type, _, _, _ in pragma_rows:
                quoted_col = col_name.replace('"', '""')
                null_count, distinct_count = self._conn.execute(
                    f'SELECT SUM(CASE WHEN "{quoted_col}" IS NULL THEN 1 ELSE 0 END), '
                    f'COUNT(DISTINCT "{quoted_col}") '
                    f'FROM "{table_name}"'
                ).fetchone()
                null_cnt = int(null_count or 0)
                distinct_cnt = int(distinct_count or 0)

                col_samples = [
                    row[col_name]
                    for row in masked_samples
                    if col_name in row and row[col_name] is not None
                ]
                columns_info.append(
                    {
                        "name": col_name,
                        "type": col_type or "TEXT",
                        "null_count": null_cnt,
                        "non_null_count": total_rows - null_cnt,
                        "distinct_count": distinct_cnt,
                        "sample_values": col_samples,
                    }
                )

            return {
                "table_name": table_name,
                "source_file": meta["source_file"],
                "source_type": meta["source_type"],
                "source_section": meta["source_section"],
                "row_count": total_rows,
                "column_count": len(columns_info),
                "columns": columns_info,
                "sample_rows": masked_samples,
            }

    def get_dataset_profile(self, table_name: str, top_k: int = 5) -> dict[str, Any]:
        """获取指定逻辑表的统计画像（数值分布、分类 Top-K 频次、日期范围及重复行统计）。"""
        with self._lock:
            meta = self._require_table(table_name)
            df = pd.read_sql_query(f'SELECT * FROM "{table_name}"', self._conn)

        row_count = int(len(df))
        duplicate_rows = int(df.duplicated().sum()) if row_count > 0 else 0

        numeric_summary: dict[str, dict[str, Any]] = {}
        categorical_summary: dict[str, dict[str, Any]] = {}
        date_ranges: dict[str, dict[str, str]] = {}

        for col in df.columns:
            series = df[col]
            null_count = int(series.isna().sum())
            non_null = series.dropna()
            non_null_count = int(len(non_null))

            if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
                # 若列为 11 位手机号误判数值，按敏感文本分类列处理而非输出数值均值
                is_phone_numeric = (
                    non_null_count > 0
                    and pd.api.types.is_integer_dtype(series)
                    and bool(((non_null >= 13000000000) & (non_null <= 19999999999)).all())
                )
                if not is_phone_numeric:
                    numeric_summary[col] = {
                        "count": non_null_count,
                        "null_count": null_count,
                        "min": _safe_round(non_null.min()) if non_null_count else None,
                        "max": _safe_round(non_null.max()) if non_null_count else None,
                        "mean": _safe_round(non_null.mean()) if non_null_count else None,
                        "median": _safe_round(non_null.median()) if non_null_count else None,
                        "std": _safe_round(non_null.std()) if non_null_count > 1 else 0.0,
                        "sum": _safe_round(non_null.sum()) if non_null_count else None,
                    }
                    continue

            # 文本 / 分类 / 敏感字段画像（所有输出值强制脱敏）
            vc = non_null.value_counts().head(max(1, top_k))
            top_values = [
                {
                    "value": mask_sensitive_value(val.item() if hasattr(val, "item") else val),
                    "count": int(cnt),
                    "ratio": round(int(cnt) / non_null_count, 4) if non_null_count else 0.0,
                }
                for val, cnt in vc.items()
            ]
            categorical_summary[col] = {
                "count": non_null_count,
                "null_count": null_count,
                "distinct_count": int(non_null.nunique()),
                "top_values": top_values,
            }

            # 自动识别 ISO 日期列，补充时间跨度
            if non_null_count > 0:
                str_vals = non_null.astype(str)
                if bool(str_vals.head(20).map(lambda s: bool(_ISO_DATE_PATTERN.match(s))).all()):
                    date_ranges[col] = {
                        "min_date": str(str_vals.min()),
                        "max_date": str(str_vals.max()),
                    }

        return {
            "table_name": table_name,
            "source_file": meta["source_file"],
            "source_type": meta["source_type"],
            "row_count": row_count,
            "column_count": int(len(df.columns)),
            "duplicate_row_count": duplicate_rows,
            "numeric_columns": numeric_summary,
            "categorical_columns": categorical_summary,
            "date_ranges": date_ranges,
        }

    def execute_query(self, sql: str, max_rows: int | None = None) -> dict[str, Any]:
        """通过三道安全防线执行跨源只读 SQL 查询，返回脱敏且截断后的结果集。"""
        limit = max_rows if max_rows is not None else self.max_rows
        with self._lock:
            return validate_and_execute_readonly_sql(
                self._conn,
                sql,
                max_rows=limit,
                timeout_seconds=self.timeout_seconds,
            )


# ==============================================================================
# 模块级默认单例便捷接口
# ==============================================================================

_default_engine: DataEngine | None = None


def get_default_engine(force_reload: bool = False) -> DataEngine:
    """获取默认全局 `DataEngine` 单例。"""
    global _default_engine
    if _default_engine is None:
        _default_engine = DataEngine()
    elif force_reload:
        _default_engine.reload()
    return _default_engine


def list_datasets() -> list[dict[str, Any]]:
    return get_default_engine().list_datasets()


def get_dataset_schema(table_name: str, sample_rows: int = 3) -> dict[str, Any]:
    return get_default_engine().get_dataset_schema(table_name, sample_rows=sample_rows)


def get_dataset_profile(table_name: str, top_k: int = 5) -> dict[str, Any]:
    return get_default_engine().get_dataset_profile(table_name, top_k=top_k)


def execute_query(sql: str, max_rows: int | None = None) -> dict[str, Any]:
    return get_default_engine().execute_query(sql, max_rows=max_rows)
