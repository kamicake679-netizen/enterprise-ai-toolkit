"""一键生成仿真中小电商 / 智能硬件企业经营数据（固定随机种子，100% 可复现）。

生成产物（默认输出至 data/business_reports/）：
1. monthly_sales_2026.xlsx
   - Sheet1: sales_orders（300 条订单，埋入 10 月抖音 SKU-SW05 退货率飙升与 3 条负毛利大额折扣单）
   - Sheet2: channel_budget（4 个月 × 4 渠道月度投放预算与平台费用）
2. sku_inventory.csv（20 款 SKU 库存台账，埋入 4 款低于安全库存预警 SKU）
3. after_sales_log.db（SQLite 数据库，tickets 表 80 条售后工单）
"""

from __future__ import annotations

import os
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

SEED = 2026
CHANNELS = ["天猫", "抖音", "京东", "私域"]
MONTHS = ["2026-07", "2026-08", "2026-09", "2026-10"]
PHONE_PREFIXES = ["135", "136", "137", "138", "139", "150", "151", "158", "186", "188", "199"]

# 20 款智能硬件 / 数码电商 SKU 主数据
# 字段: (sku_id, sku_name, category, unit_price, unit_cost, safety_stock, supplier, lead_time_days)
SKU_CATALOG: list[tuple[str, str, str, float, float, int, str, int]] = [
    ("SKU-SW01", "轻享智能手环 Pro", "智能穿戴", 249.0, 128.0, 100, "深圳智联精密电子", 10),
    ("SKU-SW02", "运动定位手表 S3", "智能穿戴", 699.0, 390.0, 60, "深圳智联精密电子", 14),
    ("SKU-SW03", "睡眠监测指环 R1", "智能穿戴", 599.0, 320.0, 50, "东莞微感科技", 15),
    ("SKU-SW04", "骨传导蓝牙耳机 B2", "智能穿戴", 329.0, 175.0, 90, "惠州声学创新厂", 12),
    ("SKU-SW05", "主动降噪真无线耳机 T5", "智能穿戴", 399.0, 215.0, 120, "惠州声学创新厂", 12),
    ("SKU-SH01", "桌面空气净化器 Mini", "智能家居", 459.0, 245.0, 80, "宁波清风电器", 16),
    ("SKU-SH02", "智能恒温加湿器 H2", "智能家居", 299.0, 155.0, 75, "宁波清风电器", 12),
    ("SKU-SH03", "人体感应夜灯套装", "智能家居", 89.0, 42.0, 150, "中山光语照明", 7),
    ("SKU-SH04", "智能温湿度计 Pro", "智能家居", 119.0, 56.0, 120, "东莞微感科技", 9),
    ("SKU-SH05", "语音红外遥控中心", "智能家居", 159.0, 78.0, 80, "深圳智联精密电子", 10),
    ("SKU-DA01", "65W 氮化镓三口快充头", "数码配件", 149.0, 72.0, 150, "东莞芯能电源", 8),
    ("SKU-DA02", "磁吸无线充电宝 10000mAh", "数码配件", 189.0, 96.0, 110, "东莞芯能电源", 10),
    ("SKU-DA03", "雷电4高速数据线 1.5m", "数码配件", 99.0, 45.0, 160, "昆山精工线缆", 6),
    ("SKU-DA04", "铝合金折叠笔电支架", "数码配件", 129.0, 58.0, 90, "佛山铝艺精密", 9),
    ("SKU-DA05", "七合一 Type-C 扩展坞", "数码配件", 219.0, 108.0, 85, "昆山精工线缆", 11),
    ("SKU-CA01", "4K 前后双录行车记录仪", "车载智能", 549.0, 310.0, 60, "广州车联视界", 15),
    ("SKU-CA02", "车载磁吸无线快充支架", "车载智能", 139.0, 66.0, 100, "深圳智联精密电子", 8),
    ("SKU-CA03", "便携无线车载吸尘器", "车载智能", 229.0, 118.0, 70, "宁波清风电器", 12),
    ("SKU-CA04", "智能胎压监测仪", "车载智能", 269.0, 142.0, 65, "广州车联视界", 14),
    ("SKU-CA05", "车载香薰空气净化杯", "车载智能", 179.0, 88.0, 75, "中山光语照明", 9),
]

# 刻意埋入的 4 款低库存预警 SKU（current_stock < safety_stock）
LOW_STOCK_OVERRIDES: dict[str, int] = {
    "SKU-SW05": 28,  # safety_stock=120
    "SKU-DA01": 45,  # safety_stock=150
    "SKU-SH01": 18,  # safety_stock=80
    "SKU-CA01": 12,  # safety_stock=60
}

# 刻意埋入的退货率飙升目标（2026-10 抖音 SKU-SW05）
SPIKE_SKU_ID = "SKU-SW05"
SPIKE_CHANNEL = "抖音"
SPIKE_MONTH = "2026-10"

FAULT_TYPES = [
    "蓝牙断连/配对异常",
    "电池续航衰减",
    "物流破损",
    "充电接口故障",
    "外观划痕",
    "功能与宣传不符",
    "配件缺失",
    "APP连接失败",
]


def _random_phone(rng: random.Random) -> str:
    prefix = rng.choice(PHONE_PREFIXES)
    suffix = "".join(str(rng.randint(0, 9)) for _ in range(8))
    return f"{prefix}{suffix}"


def _random_date_in_month(rng: random.Random, ym: str) -> str:
    year, month = map(int, ym.split("-"))
    start = date(year, month, 1)
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    days_in_month = (next_month - start).days
    picked = start + timedelta(days=rng.randint(0, days_in_month - 1))
    return picked.isoformat()


def generate_inventory_df(rng: random.Random) -> pd.DataFrame:
    rows = []
    for sku_id, sku_name, category, unit_price, unit_cost, safety_stock, supplier, lead_time in SKU_CATALOG:
        if sku_id in LOW_STOCK_OVERRIDES:
            current_stock = LOW_STOCK_OVERRIDES[sku_id]
        else:
            current_stock = int(round(safety_stock * rng.uniform(1.35, 2.8)))
        rows.append(
            {
                "sku_id": sku_id,
                "sku_name": sku_name,
                "category": category,
                "current_stock": current_stock,
                "safety_stock": safety_stock,
                "unit_price": unit_price,
                "unit_cost": unit_cost,
                "supplier": supplier,
                "lead_time_days": lead_time,
            }
        )
    return pd.DataFrame(rows)


def generate_sales_and_budget(rng: random.Random) -> tuple[pd.DataFrame, pd.DataFrame]:
    sku_map = {item[0]: item for item in SKU_CATALOG}
    orders: list[dict] = []

    # 1) 刻意埋入：2026-10 抖音渠道 SKU-SW05 共 20 单，其中 9 单退货（退货率 45.0% > 35%）
    spike_sku = sku_map[SPIKE_SKU_ID]
    for i in range(20):
        qty = rng.randint(1, 3)
        discount = rng.uniform(0.90, 1.00)
        revenue = round(qty * spike_sku[3] * discount, 2)
        cost = round(qty * spike_sku[4], 2)
        is_returned = 1 if i < 9 else 0
        orders.append(
            {
                "order_date": _random_date_in_month(rng, SPIKE_MONTH),
                "channel": SPIKE_CHANNEL,
                "sku_id": spike_sku[0],
                "sku_name": spike_sku[1],
                "category": spike_sku[2],
                "quantity": qty,
                "revenue": revenue,
                "cost": cost,
                "is_returned": is_returned,
                "customer_phone": _random_phone(rng),
            }
        )

    # 2) 刻意埋入：3 条毛利为负的异常大额折扣单（例如活动叠券配置失误）
    neg_margin_specs = [
        ("2026-08-18", "天猫", "SKU-SW02", 25, 0.44),  # 运动定位手表 S3
        ("2026-09-22", "京东", "SKU-CA01", 20, 0.46),  # 4K 行车记录仪
        ("2026-10-15", "抖音", "SKU-SH01", 30, 0.42),  # 桌面空气净化器 Mini
    ]
    for order_dt, channel, sku_id, qty, crazy_discount in neg_margin_specs:
        sku = sku_map[sku_id]
        revenue = round(qty * sku[3] * crazy_discount, 2)
        cost = round(qty * sku[4], 2)
        assert revenue < cost, "异常折扣单必须满足毛利为负"
        orders.append(
            {
                "order_date": order_dt,
                "channel": channel,
                "sku_id": sku[0],
                "sku_name": sku[1],
                "category": sku[2],
                "quantity": qty,
                "revenue": revenue,
                "cost": cost,
                "is_returned": 0,
                "customer_phone": _random_phone(rng),
            }
        )

    # 3) 正常经营订单（补足至 300 条，覆盖 2026-07 ~ 2026-10）
    channel_weights = [0.34, 0.30, 0.24, 0.12]  # 天猫/抖音/京东/私域
    remaining = 300 - len(orders)
    for _ in range(remaining):
        ym = rng.choice(MONTHS)
        channel = rng.choices(CHANNELS, weights=channel_weights, k=1)[0]
        sku = rng.choice(SKU_CATALOG)
        # 避免干扰 10 月抖音 SKU-SW05 的精确异常退货率样本
        while ym == SPIKE_MONTH and channel == SPIKE_CHANNEL and sku[0] == SPIKE_SKU_ID:
            sku = rng.choice(SKU_CATALOG)

        qty = rng.choices([1, 2, 3, 4, 5, 8], weights=[48, 25, 14, 7, 4, 2], k=1)[0]
        # 保证正常订单毛利为正
        discount = rng.uniform(0.86, 1.00)
        revenue = round(qty * sku[3] * discount, 2)
        cost = round(qty * sku[4], 2)
        if revenue <= cost:
            revenue = round(cost * 1.15, 2)

        # 正常退货率约 5%~7%
        base_return_prob = 0.07 if channel == "抖音" else 0.05
        is_returned = 1 if rng.random() < base_return_prob else 0
        orders.append(
            {
                "order_date": _random_date_in_month(rng, ym),
                "channel": channel,
                "sku_id": sku[0],
                "sku_name": sku[1],
                "category": sku[2],
                "quantity": qty,
                "revenue": revenue,
                "cost": cost,
                "is_returned": is_returned,
                "customer_phone": _random_phone(rng),
            }
        )

    # 按日期排序并生成连续工单号
    orders.sort(key=lambda x: (x["order_date"], x["channel"], x["sku_id"]))
    for idx, row in enumerate(orders, start=1):
        row["order_id"] = f"ORD2026{idx:04d}"

    sales_cols = [
        "order_id",
        "order_date",
        "channel",
        "sku_id",
        "sku_name",
        "category",
        "quantity",
        "revenue",
        "cost",
        "is_returned",
        "customer_phone",
    ]
    sales_df = pd.DataFrame(orders)[sales_cols]

    # Sheet2: 各渠道月度投放费用与佣金比例
    base_budget = {
        "天猫": (18000.0, 0.05, 3500.0),
        "抖音": (22000.0, 0.06, 4800.0),
        "京东": (14000.0, 0.055, 2600.0),
        "私域": (4500.0, 0.01, 1500.0),
    }
    month_factor = {"2026-07": 0.92, "2026-08": 1.00, "2026-09": 1.06, "2026-10": 1.25}
    budget_rows = []
    for ym in MONTHS:
        for ch in CHANNELS:
            ad_base, comm_rate, sub_base = base_budget[ch]
            factor = month_factor[ym]
            ad_spend = round(ad_base * factor * rng.uniform(0.95, 1.06), 2)
            promo_subsidy = round(sub_base * factor * rng.uniform(0.92, 1.08), 2)
            budget_rows.append(
                {
                    "month": ym,
                    "channel": ch,
                    "ad_spend": ad_spend,
                    "platform_commission_rate": comm_rate,
                    "promo_subsidy": promo_subsidy,
                }
            )
    budget_df = pd.DataFrame(budget_rows)
    return sales_df, budget_df


def generate_after_sales_db(rng: random.Random, db_path: Path) -> pd.DataFrame:
    tickets: list[dict] = []

    # 1) 关联 10 月 SKU-SW05 批次质量异常：集中出现 18 条蓝牙断连/续航投诉
    for _ in range(18):
        fault = rng.choices(
            ["蓝牙断连/配对异常", "电池续航衰减", "充电接口故障"],
            weights=[0.70, 0.20, 0.10],
            k=1,
        )[0]
        tickets.append(
            {
                "created_date": _random_date_in_month(rng, SPIKE_MONTH),
                "sku_id": SPIKE_SKU_ID,
                "fault_type": fault,
                "resolution_hours": round(rng.uniform(14.0, 48.0), 1),
                "satisfaction_score": rng.choices([1, 2, 3], weights=[0.45, 0.40, 0.15], k=1)[0],
                "customer_phone": _random_phone(rng),
            }
        )

    # 2) 其余 62 条常规售后工单（总计 80 条）
    for _ in range(62):
        ym = rng.choice(MONTHS)
        sku = rng.choice(SKU_CATALOG)
        fault = rng.choice(FAULT_TYPES)
        tickets.append(
            {
                "created_date": _random_date_in_month(rng, ym),
                "sku_id": sku[0],
                "fault_type": fault,
                "resolution_hours": round(rng.uniform(2.0, 28.0), 1),
                "satisfaction_score": rng.choices([2, 3, 4, 5], weights=[0.08, 0.22, 0.40, 0.30], k=1)[0],
                "customer_phone": _random_phone(rng),
            }
        )

    tickets.sort(key=lambda x: (x["created_date"], x["sku_id"]))
    for idx, row in enumerate(tickets, start=1):
        row["ticket_id"] = f"TK2026{idx:04d}"

    cols = [
        "ticket_id",
        "created_date",
        "sku_id",
        "fault_type",
        "resolution_hours",
        "satisfaction_score",
        "customer_phone",
    ]
    tickets_df = pd.DataFrame(tickets)[cols]

    if db_path.exists():
        db_path.unlink()

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE tickets (
                ticket_id TEXT PRIMARY KEY,
                created_date TEXT NOT NULL,
                sku_id TEXT NOT NULL,
                fault_type TEXT NOT NULL,
                resolution_hours REAL NOT NULL,
                satisfaction_score INTEGER NOT NULL,
                customer_phone TEXT NOT NULL
            )
            """
        )
        tickets_df.to_sql("tickets", conn, if_exists="append", index=False)
        conn.commit()

    return tickets_df


def resolve_output_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    env_dir = os.getenv("MCP_DATA_DIR", "data/business_reports")
    out_dir = Path(env_dir)
    if not out_dir.is_absolute():
        out_dir = repo_root / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def main() -> None:
    rng = random.Random(SEED)
    out_dir = resolve_output_dir()

    excel_path = out_dir / "monthly_sales_2026.xlsx"
    csv_path = out_dir / "sku_inventory.csv"
    db_path = out_dir / "after_sales_log.db"

    inventory_df = generate_inventory_df(rng)
    sales_df, budget_df = generate_sales_and_budget(rng)
    tickets_df = generate_after_sales_db(rng, db_path)

    with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
        sales_df.to_excel(writer, sheet_name="sales_orders", index=False)
        budget_df.to_excel(writer, sheet_name="channel_budget", index=False)

    inventory_df.to_csv(csv_path, index=False, encoding="utf-8-sig")

    # ================= 打印生成结果与异常摘要 =================
    print("=" * 72)
    print(f"仿真企业经营数据生成完成（固定随机种子 SEED={SEED}）")
    print(f"输出目录: {out_dir}")
    print("=" * 72)

    print(f"\n[1] {excel_path.name}")
    print(f"  - Sheet1 `sales_orders`: {len(sales_df)} 行 | 列名: {list(sales_df.columns)}")
    print(f"  - Sheet2 `channel_budget`: {len(budget_df)} 行 | 列名: {list(budget_df.columns)}")

    print(f"\n[2] {csv_path.name}")
    print(f"  - 行数: {len(inventory_df)} 行 | 列名: {list(inventory_df.columns)}")

    print(f"\n[3] {db_path.name}")
    print(f"  - Table `tickets`: {len(tickets_df)} 行 | 列名: {list(tickets_df.columns)}")

    print("\n" + "-" * 72)
    print("刻意埋入的业务异常核验摘要")
    print("-" * 72)

    # 异常 1：10 月抖音渠道 SKU-SW05 退货率飙升
    sales_df["month"] = sales_df["order_date"].str.slice(0, 7)
    oct_douyin_spike = sales_df[
        (sales_df["month"] == SPIKE_MONTH)
        & (sales_df["channel"] == SPIKE_CHANNEL)
        & (sales_df["sku_id"] == SPIKE_SKU_ID)
    ]
    spike_total = len(oct_douyin_spike)
    spike_ret = int(oct_douyin_spike["is_returned"].sum())
    spike_rate = spike_ret / spike_total * 100 if spike_total else 0.0
    overall_rate = sales_df["is_returned"].mean() * 100
    print(
        f"1) 退货率异常: {SPIKE_MONTH} {SPIKE_CHANNEL} 渠道 {SPIKE_SKU_ID}（主动降噪真无线耳机 T5）"
        f"共 {spike_total} 单，退货 {spike_ret} 单，退货率 = {spike_rate:.1f}%（全局平均 {overall_rate:.1f}%）"
    )

    # 异常 2：3 条毛利为负的异常大额折扣单
    sales_df["gross_profit"] = (sales_df["revenue"] - sales_df["cost"]).round(2)
    neg_orders = sales_df[sales_df["gross_profit"] < 0]
    print(f"2) 负毛利异常大额折扣单: 共 {len(neg_orders)} 条")
    for _, row in neg_orders.iterrows():
        print(
            f"   - {row['order_id']} | {row['order_date']} | {row['channel']} | {row['sku_id']} "
            f"| 销量={row['quantity']} | 营收=¥{row['revenue']:.2f} | 成本=¥{row['cost']:.2f} "
            f"| 毛利=¥{row['gross_profit']:.2f}"
        )

    # 异常 3：4 款低于安全库存的预警 SKU
    low_stock = inventory_df[inventory_df["current_stock"] < inventory_df["safety_stock"]].copy()
    low_stock["shortage"] = low_stock["safety_stock"] - low_stock["current_stock"]
    print(f"3) 低库存预警 SKU: 共 {len(low_stock)} 款（低于安全库存阈值）")
    for _, row in low_stock.iterrows():
        print(
            f"   - {row['sku_id']} ({row['sku_name']}) | 当前库存={row['current_stock']} "
            f"| 安全库存={row['safety_stock']} | 缺口={row['shortage']} | 采购周期={row['lead_time_days']}天"
        )

    # 售后关联摘要
    oct_sw05_tickets = tickets_df[
        (tickets_df["sku_id"] == SPIKE_SKU_ID) & (tickets_df["created_date"].str.startswith(SPIKE_MONTH))
    ]
    print(
        f"4) 售后工单关联信号: `tickets` 总计 {len(tickets_df)} 条，其中 {SPIKE_MONTH} {SPIKE_SKU_ID} "
        f"集中爆发 {len(oct_sw05_tickets)} 条（平均满意度 {oct_sw05_tickets['satisfaction_score'].mean():.2f}/5，"
        f"平均处理时长 {oct_sw05_tickets['resolution_hours'].mean():.1f}h）"
    )
    print("=" * 72)


if __name__ == "__main__":
    main()
