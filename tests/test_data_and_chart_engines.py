"""多源报表数据引擎与中文商务图表引擎单元测试。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mcp_server.chart_engine import render_chart
from mcp_server.data_engine import DataEngine

_RAW_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


@pytest.fixture(scope="module")
def engine() -> DataEngine:
    eng = DataEngine()
    yield eng
    eng.close()


class TestDataEngine:
    """测试异构报表（.xlsx / .csv / .db）统一加载、画像脱敏与跨源联表查询。"""

    def test_loads_all_four_logical_tables(self, engine: DataEngine) -> None:
        datasets = engine.list_datasets()
        table_map = {item["table_name"]: item for item in datasets}

        assert {
            "monthly_sales_2026__sales_orders",
            "monthly_sales_2026__channel_budget",
            "sku_inventory",
            "after_sales_log__tickets",
        }.issubset(table_map.keys())

        assert table_map["monthly_sales_2026__sales_orders"]["source_type"] == "xlsx"
        assert table_map["sku_inventory"]["source_type"] == "csv"
        assert table_map["after_sales_log__tickets"]["source_type"] == "sqlite"

    def test_schema_and_profile_mask_phones(self, engine: DataEngine) -> None:
        schema = engine.get_dataset_schema("monthly_sales_2026__sales_orders", sample_rows=5)
        assert schema["row_count"] > 0
        for row in schema["sample_rows"]:
            phone = str(row.get("customer_phone", ""))
            assert not _RAW_PHONE_RE.search(phone)
            assert "****" in phone

        profile = engine.get_dataset_profile("after_sales_log__tickets")
        assert "customer_phone" in profile["categorical_columns"]
        for top_item in profile["categorical_columns"]["customer_phone"]["top_values"]:
            assert not _RAW_PHONE_RE.search(str(top_item["value"]))

    def test_cross_source_join_query(self, engine: DataEngine) -> None:
        sql = """
        SELECT
            o.sku_id,
            i.sku_name,
            i.current_stock,
            i.safety_stock,
            COUNT(DISTINCT o.order_id) AS order_cnt,
            COUNT(DISTINCT t.ticket_id) AS ticket_cnt
        FROM monthly_sales_2026__sales_orders AS o
        JOIN sku_inventory AS i ON o.sku_id = i.sku_id
        LEFT JOIN after_sales_log__tickets AS t ON o.sku_id = t.sku_id
        GROUP BY o.sku_id, i.sku_name, i.current_stock, i.safety_stock
        ORDER BY ticket_cnt DESC
        LIMIT 5
        """
        res = engine.execute_query(sql)
        assert res["row_count"] == 5
        assert res["columns"] == [
            "sku_id",
            "sku_name",
            "current_stock",
            "safety_stock",
            "order_cnt",
            "ticket_cnt",
        ]

    def test_missing_table_raises_key_error(self, engine: DataEngine) -> None:
        with pytest.raises(KeyError, match="未找到数据集"):
            engine.get_dataset_schema("non_existent_table")


class TestChartEngine:
    """测试 4 种中文商务图表渲染与参数校验。"""

    @pytest.mark.parametrize("chart_type", ["bar", "barh", "line", "pie"])
    def test_render_all_chart_types(self, tmp_path: Path, chart_type: str) -> None:
        result = render_chart(
            title=f"测试图表-{chart_type}",
            chart_type=chart_type,
            labels=["抖音旗舰店", "天猫官旗", "京东自营", "拼多多百亿"],
            values=[125.6, 98.4, 86.2, 54.0],
            unit="万元",
            subtitle="2026年10月口径测试",
            output_dir=tmp_path,
        )
        file_path = Path(result["file_path"])
        assert file_path.is_file()
        assert file_path.stat().st_size > 10_000
        assert result["chart_type"] == chart_type
        assert result["summary"]["max"]["label"] == "抖音旗舰店"
        assert result["summary"]["min"]["label"] == "拼多多百亿"

    def test_pie_auto_merges_more_than_six_items(self, tmp_path: Path) -> None:
        labels = [f"品类{i}" for i in range(1, 9)]
        values = [80, 70, 60, 50, 40, 30, 15, 10]
        result = render_chart(
            title="品类占比分布",
            chart_type="pie",
            labels=labels,
            values=values,
            unit="万元",
            output_dir=tmp_path,
        )
        assert result["summary"]["merged_other"] is True
        assert result["summary"]["merged_count"] == 2
        assert Path(result["file_path"]).is_file()

    def test_pie_rejects_negative_values(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="饼图不支持负数"):
            render_chart(
                title="非法饼图",
                chart_type="pie",
                labels=["A", "B"],
                values=[10, -5],
                output_dir=tmp_path,
            )

    def test_mismatched_lengths_rejected(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="不一致"):
            render_chart(
                title="长度不匹配",
                chart_type="bar",
                labels=["A", "B"],
                values=[10],
                output_dir=tmp_path,
            )
