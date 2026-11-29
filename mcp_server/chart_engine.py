"""中文商务图表生成引擎（基于 Matplotlib Agg 非交互后端）。

特性：
- 强制使用非交互后端 `Agg`，适配无头服务器 / MCP 子进程环境；
- 自动探测 Windows / macOS / Linux 可用中文字体，并关闭 `axes.unicode_minus` 解决负号乱码；
- 支持 `bar`、`barh`、`line`、`pie`（超过 6 项自动合并为“其他”）四种商务图表；
- 干净克制的咨询报告配色，去除顶部与右侧边框，柱顶/点位直接标注数值；
- 高清 PNG 输出至 `MCP_OUTPUT_DIR`，返回文件路径与极值统计摘要。
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import matplotlib

matplotlib.use("Agg")

import matplotlib.font_manager as fm
import matplotlib.pyplot as plt

from mcp_server.config import load_settings
from mcp_server.security import resolve_safe_path

SUPPORTED_CHART_TYPES: frozenset[str] = frozenset({"bar", "barh", "line", "pie"})

# 跨平台中文字体优先级列表（Windows -> macOS -> Linux）
_CJK_FONT_CANDIDATES: tuple[str, ...] = (
    "Microsoft YaHei",
    "SimHei",
    "DengXian",
    "PingFang SC",
    "Hiragino Sans GB",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "WenQuanYi Micro Hei",
    "WenQuanYi Zen Hei",
    "SimSun",
    "Arial Unicode MS",
    "Droid Sans Fallback",
)

# 商务报告克制配色方案
PRIMARY_COLOR = "#2563EB"  # 主色：深钴蓝
NEGATIVE_COLOR = "#DC2626"  # 负值警示：克制红
LINE_FILL_COLOR = "#DBEAFE"  # 折线淡蓝面积填充
TEXT_DARK = "#0F172A"  # 主标题 / 主文字
TEXT_MUTED = "#475569"  # 副标题 / 坐标轴标签
GRID_COLOR = "#E2E8F0"  # 浅灰网格线
SPINE_COLOR = "#CBD5E1"  # 坐标轴边框线
OTHER_GRAY = "#94A3B8"  # 饼图“其他”归并灰

PIE_PALETTE: tuple[str, ...] = (
    "#2563EB",
    "#0D9488",
    "#4F46E5",
    "#D97706",
    "#0284C7",
    "#7C3AED",
)

_ACTIVE_FONT: str | None = None


def configure_chinese_font() -> str:
    """自动检测并配置当前系统中文字体与负号显示，返回最终选用的主字体名。"""
    global _ACTIVE_FONT
    available = {font.name for font in fm.fontManager.ttflist}
    matched = [name for name in _CJK_FONT_CANDIDATES if name in available]

    font_chain = matched + ["DejaVu Sans"]
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = font_chain
    plt.rcParams["axes.unicode_minus"] = False

    _ACTIVE_FONT = matched[0] if matched else "DejaVu Sans"
    return _ACTIVE_FONT


# 模块加载时立即初始化中文字体配置
configure_chinese_font()


def _format_number(value: float, unit: str = "") -> str:
    """将数值格式化为适合商务图表直接标注的紧凑文本。"""
    abs_val = abs(value)
    if float(value).is_integer():
        num_text = f"{int(round(value)):,}"
    elif abs_val >= 1000:
        num_text = f"{value:,.1f}"
    elif abs_val >= 10:
        num_text = f"{value:.1f}"
    else:
        num_text = f"{value:.2f}".rstrip("0").rstrip(".")

    clean_unit = unit.strip()
    if not clean_unit:
        return num_text
    if clean_unit == "%":
        return f"{num_text}%"
    if clean_unit[0].isascii() and clean_unit[0].isalnum():
        return f"{num_text} {clean_unit}"
    return f"{num_text}{clean_unit}"


def _apply_clean_axes_style(ax: plt.Axes, grid_axis: str = "y") -> None:
    """统一应用商务报告风格：去顶部/右侧边框、淡化底左边框与虚线网格。"""
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(SPINE_COLOR)
    ax.spines["bottom"].set_color(SPINE_COLOR)
    ax.spines["left"].set_linewidth(0.9)
    ax.spines["bottom"].set_linewidth(0.9)

    ax.tick_params(axis="both", colors=TEXT_MUTED, labelsize=10, length=0, pad=6)
    ax.set_axisbelow(True)
    ax.grid(axis=grid_axis, linestyle="--", linewidth=0.8, color=GRID_COLOR, alpha=0.85)


def _apply_titles(fig: plt.Figure, title: str, subtitle: str = "") -> None:
    """统一绘制清晰层次的主标题与可选副标题（按画布物理高度自适应间距）。"""
    fig_h = max(fig.get_figheight(), 3.0)
    title_y = 0.975
    if subtitle.strip():
        # 固定约 0.36 英寸的物理间距，避免矮画布下主副标题贴近或重叠
        subtitle_y = title_y - (0.36 / fig_h)
        fig.suptitle(
            title,
            fontsize=14.5,
            fontweight="bold",
            color=TEXT_DARK,
            x=0.05,
            y=title_y,
            ha="left",
        )
        fig.text(
            0.05,
            subtitle_y,
            subtitle.strip(),
            fontsize=10,
            color=TEXT_MUTED,
            ha="left",
            va="top",
        )
    else:
        fig.suptitle(
            title,
            fontsize=14.5,
            fontweight="bold",
            color=TEXT_DARK,
            x=0.05,
            y=0.96,
            ha="left",
        )


def _validate_inputs(
    title: str,
    chart_type: str,
    labels: Sequence[Any],
    values: Sequence[Any],
) -> tuple[str, list[str], list[float]]:
    if not isinstance(title, str) or not title.strip():
        raise ValueError("图表标题 `title` 不能为空。")

    norm_type = chart_type.strip().lower()
    if norm_type not in SUPPORTED_CHART_TYPES:
        allowed = ", ".join(sorted(SUPPORTED_CHART_TYPES))
        raise ValueError(f"不支持的图表类型 `{chart_type}`，仅支持：{allowed}")

    label_list = [str(item) for item in labels]
    if not label_list:
        raise ValueError("图表数据 `labels` 不能为空。")
    if len(label_list) != len(values):
        raise ValueError(
            f"`labels` 长度（{len(label_list)}）与 `values` 长度（{len(values)}）不一致。"
        )

    float_values: list[float] = []
    for idx, raw_val in enumerate(values):
        try:
            num = float(raw_val)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"第 {idx + 1} 项数值无法转为浮点数：{raw_val!r}") from exc
        if math.isnan(num) or math.isinf(num):
            raise ValueError(f"第 {idx + 1} 项数值包含非法 NaN/Inf：{raw_val!r}")
        float_values.append(num)

    if norm_type == "pie":
        if any(v < 0 for v in float_values):
            raise ValueError("饼图不支持负数数值，请改用 `bar` 或 `barh`。")
        if sum(float_values) <= 0:
            raise ValueError("饼图数值总和必须大于 0。")

    return norm_type, label_list, float_values


def render_chart(
    title: str,
    chart_type: str,
    labels: Sequence[Any],
    values: Sequence[Any],
    unit: str = "",
    subtitle: str = "",
    output_dir: Path | str | None = None,
) -> dict[str, Any]:
    """渲染高清商务中文图表并保存为 PNG，返回文件路径与极值摘要。

    Args:
        title: 图表主标题。
        chart_type: 图表类型，支持 `bar`、`barh`、`line`、`pie`。
        labels: 分类或时间轴标签列表。
        values: 对应的数值列表。
        unit: 数值单位（如 `元`、`%`、`件`、`万元`），默认空字符串。
        subtitle: 图表副标题 / 口径说明，默认空字符串。
        output_dir: 可选输出目录，默认读取配置中的 `MCP_OUTPUT_DIR`。

    Returns:
        包含 `file_path`、`filename`、`chart_type`、`font_used`、`summary` 等信息的字典。
    """
    norm_type, label_list, float_values = _validate_inputs(title, chart_type, labels, values)
    font_name = configure_chinese_font()

    if output_dir is not None:
        target_dir = Path(output_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
    else:
        target_dir = load_settings().ensure_output_dir()

    # 计算原始序列极值摘要
    max_idx = max(range(len(float_values)), key=lambda i: float_values[i])
    min_idx = min(range(len(float_values)), key=lambda i: float_values[i])
    total_val = sum(float_values)
    avg_val = total_val / len(float_values)

    merged_other = False
    merged_count = 0

    # 按图表类型与数据量动态确定画布尺寸
    if norm_type == "barh":
        fig_height = max(4.6, min(10.0, 2.2 + len(label_list) * 0.55))
        fig, ax = plt.subplots(figsize=(9.2, fig_height), dpi=200)
    elif norm_type == "pie":
        fig, ax = plt.subplots(figsize=(9.2, 5.4), dpi=200)
    else:
        fig_width = max(8.6, min(13.0, 5.2 + len(label_list) * 0.72))
        fig, ax = plt.subplots(figsize=(fig_width, 5.4), dpi=200)

    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")

    try:
        if norm_type == "bar":
            positions = list(range(len(label_list)))
            colors = [NEGATIVE_COLOR if v < 0 else PRIMARY_COLOR for v in float_values]
            bars = ax.bar(positions, float_values, width=0.56, color=colors, edgecolor="none", zorder=3)
            _apply_clean_axes_style(ax, grid_axis="y")

            if any(v < 0 for v in float_values):
                ax.axhline(0, color=TEXT_MUTED, linewidth=0.9, zorder=4)

            ax.set_xticks(positions)
            max_label_len = max(len(lbl) for lbl in label_list)
            if len(label_list) > 6 or max_label_len > 6:
                ax.set_xticklabels(label_list, rotation=28, ha="right")
            else:
                ax.set_xticklabels(label_list)

            if unit.strip():
                ax.set_ylabel(f"单位：{unit.strip()}", color=TEXT_MUTED, fontsize=10, labelpad=8)

            ax.margins(y=0.18)
            y_min, y_max = ax.get_ylim()
            y_span = max(y_max - y_min, 1e-6)
            offset = y_span * 0.025

            for bar, val in zip(bars, float_values):
                x_center = bar.get_x() + bar.get_width() / 2.0
                label_text = _format_number(val, unit)
                if val >= 0:
                    ax.text(
                        x_center,
                        val + offset,
                        label_text,
                        ha="center",
                        va="bottom",
                        fontsize=9.5,
                        fontweight="medium",
                        color=TEXT_DARK,
                    )
                else:
                    ax.text(
                        x_center,
                        val - offset,
                        label_text,
                        ha="center",
                        va="top",
                        fontsize=9.5,
                        fontweight="medium",
                        color=NEGATIVE_COLOR,
                    )

        elif norm_type == "barh":
            positions = list(range(len(label_list)))
            colors = [NEGATIVE_COLOR if v < 0 else PRIMARY_COLOR for v in float_values]
            bars = ax.barh(positions, float_values, height=0.58, color=colors, edgecolor="none", zorder=3)
            _apply_clean_axes_style(ax, grid_axis="x")

            if any(v < 0 for v in float_values):
                ax.axvline(0, color=TEXT_MUTED, linewidth=0.9, zorder=4)

            ax.set_yticks(positions)
            ax.set_yticklabels(label_list)
            ax.invert_yaxis()

            if unit.strip():
                ax.set_xlabel(f"单位：{unit.strip()}", color=TEXT_MUTED, fontsize=10, labelpad=8)

            ax.margins(x=0.22)
            x_min, x_max = ax.get_xlim()
            x_span = max(x_max - x_min, 1e-6)
            offset = x_span * 0.02

            for bar, val in zip(bars, float_values):
                y_center = bar.get_y() + bar.get_height() / 2.0
                label_text = _format_number(val, unit)
                if val >= 0:
                    ax.text(
                        val + offset,
                        y_center,
                        label_text,
                        ha="left",
                        va="center",
                        fontsize=9.5,
                        fontweight="medium",
                        color=TEXT_DARK,
                    )
                else:
                    ax.text(
                        val - offset,
                        y_center,
                        label_text,
                        ha="right",
                        va="center",
                        fontsize=9.5,
                        fontweight="medium",
                        color=NEGATIVE_COLOR,
                    )

        elif norm_type == "line":
            positions = list(range(len(label_list)))
            ax.plot(
                positions,
                float_values,
                color=PRIMARY_COLOR,
                linewidth=2.4,
                marker="o",
                markersize=6.5,
                markerfacecolor="white",
                markeredgecolor=PRIMARY_COLOR,
                markeredgewidth=2.0,
                zorder=4,
            )
            if all(v >= 0 for v in float_values):
                ax.fill_between(positions, float_values, 0, color=LINE_FILL_COLOR, alpha=0.38, zorder=2)

            _apply_clean_axes_style(ax, grid_axis="y")
            if any(v < 0 for v in float_values):
                ax.axhline(0, color=TEXT_MUTED, linewidth=0.9, zorder=3)

            ax.set_xticks(positions)
            max_label_len = max(len(lbl) for lbl in label_list)
            if len(label_list) > 7 or max_label_len > 7:
                ax.set_xticklabels(label_list, rotation=28, ha="right")
            else:
                ax.set_xticklabels(label_list)

            if unit.strip():
                ax.set_ylabel(f"单位：{unit.strip()}", color=TEXT_MUTED, fontsize=10, labelpad=8)

            if all(v >= 0 for v in float_values):
                top_val = max(float_values)
                ax.set_ylim(bottom=0, top=(top_val * 1.24 if top_val > 0 else 1.0))
            else:
                ax.margins(y=0.22)

            y_min, y_max = ax.get_ylim()
            y_span = max(y_max - y_min, 1e-6)
            offset = y_span * 0.04

            for x_pos, val in zip(positions, float_values):
                ax.text(
                    x_pos,
                    val + offset,
                    _format_number(val, unit),
                    ha="center",
                    va="bottom",
                    fontsize=9.2,
                    fontweight="medium",
                    color=TEXT_DARK,
                    bbox={
                        "boxstyle": "round,pad=0.18",
                        "facecolor": "white",
                        "edgecolor": "none",
                        "alpha": 0.85,
                    },
                    zorder=5,
                )

        elif norm_type == "pie":
            paired = sorted(zip(label_list, float_values), key=lambda item: item[1], reverse=True)
            if len(paired) > 6:
                top_items = paired[:6]
                rest_items = paired[6:]
                other_sum = sum(v for _, v in rest_items)
                pie_labels = [k for k, _ in top_items] + ["其他"]
                pie_values = [v for _, v in top_items] + [other_sum]
                pie_colors = list(PIE_PALETTE[:6]) + [OTHER_GRAY]
                merged_other = True
                merged_count = len(rest_items)
            else:
                pie_labels = [k for k, _ in paired]
                pie_values = [v for _, v in paired]
                pie_colors = list(PIE_PALETTE[: len(paired)])

            pie_total = sum(pie_values)
            wedges, _, autotexts = ax.pie(
                pie_values,
                colors=pie_colors,
                startangle=90,
                counterclock=False,
                pctdistance=0.72,
                wedgeprops={"edgecolor": "white", "linewidth": 2.0},
                autopct=lambda pct: f"{pct:.1f}%" if pct >= 4.0 else "",
            )
            for txt in autotexts:
                txt.set_color("white")
                txt.set_fontsize(9.5)
                txt.set_fontweight("bold")

            legend_labels = [
                f"{lbl}  ({_format_number(val, unit)} | {val / pie_total * 100:.1f}%)"
                for lbl, val in zip(pie_labels, pie_values)
            ]
            ax.legend(
                wedges,
                legend_labels,
                loc="center left",
                bbox_to_anchor=(1.02, 0.5),
                frameon=False,
                fontsize=9.5,
                labelcolor=TEXT_DARK,
            )
            ax.set_aspect("equal")

        _apply_titles(fig, title.strip(), subtitle)
        fig_h = max(fig.get_figheight(), 3.0)
        header_inches = 0.85 if subtitle.strip() else 0.58
        top_margin = max(0.72, 1.0 - header_inches / fig_h)
        fig.subplots_adjust(left=0.10, right=0.95 if norm_type != "pie" else 0.62, top=top_margin, bottom=0.14)

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        short_id = uuid.uuid4().hex[:6]
        filename = f"chart_{norm_type}_{timestamp}_{short_id}.png"
        output_path = resolve_safe_path(target_dir, filename)

        fig.savefig(output_path, dpi=200, bbox_inches="tight", facecolor="white")
    finally:
        plt.close(fig)

    return {
        "file_path": str(output_path),
        "filename": output_path.name,
        "chart_type": norm_type,
        "title": title.strip(),
        "subtitle": subtitle.strip(),
        "unit": unit.strip(),
        "font_used": font_name,
        "data_points": len(label_list),
        "summary": {
            "total": round(total_val, 4),
            "average": round(avg_val, 4),
            "max": {
                "label": label_list[max_idx],
                "value": float_values[max_idx],
                "formatted": _format_number(float_values[max_idx], unit),
            },
            "min": {
                "label": label_list[min_idx],
                "value": float_values[min_idx],
                "formatted": _format_number(float_values[min_idx], unit),
            },
            "merged_other": merged_other,
            "merged_count": merged_count,
        },
    }
