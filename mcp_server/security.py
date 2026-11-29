"""企业级三道安全防线模块。

1. 路径沙箱防线：`resolve_safe_path` 严格限制文件访问在受控目录内，拦截路径穿越与绝对路径越权；
2. 敏感数据脱敏防线：`mask_sensitive_value` / `mask_rows` 自动识别并脱敏中国大陆手机号、18 位身份证号与邮箱前缀；
3. 只读 SQL 沙箱防线：`validate_and_execute_readonly_sql` 结合语法预检、SQLite `set_authorizer`、
   `set_progress_handler`（2 秒超时）、强制行数截断及全量结果脱敏，确保查询安全可控。
"""

from __future__ import annotations

import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any


class SecurityError(Exception):
    """安全沙箱拦截异常（路径越权、非法 SQL、慢查询超时等）。"""


# ==============================================================================
# 防线一：路径安全沙箱
# ==============================================================================


def resolve_safe_path(base_dir: Path | str, filename: str) -> Path:
    """解析受控目录下的安全文件路径，彻底拦截路径穿越与绝对路径越权。

    Args:
        base_dir: 允许访问的根目录。
        filename: 相对于 `base_dir` 的文件名或相对子路径。

    Returns:
        已规范化的绝对路径（保证严格位于 `base_dir` 内部）。

    Raises:
        SecurityError: 当路径为空、包含空字节、为绝对路径、包含 `..` 或解析后越界时抛出。
    """
    if not isinstance(filename, str) or not filename.strip():
        raise SecurityError("文件名不能为空。")

    if "\x00" in filename:
        raise SecurityError("文件路径包含非法空字节。")

    raw_str = filename.strip()
    # 兼容 Windows / POSIX 绝对路径与 UNC 路径检测
    if raw_str.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw_str):
        raise SecurityError(f"禁止使用绝对路径越权访问：{filename}")

    rel_path = Path(raw_str)
    if rel_path.is_absolute():
        raise SecurityError(f"禁止使用绝对路径越权访问：{filename}")

    if ".." in rel_path.parts:
        raise SecurityError(f"检测到路径穿越字符 `..`，已拦截：{filename}")

    base_resolved = Path(base_dir).resolve()
    candidate = (base_resolved / rel_path).resolve()

    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise SecurityError(
            f"目标路径越出允许目录范围（base={base_resolved}, target={candidate}）。"
        ) from exc

    if candidate == base_resolved:
        raise SecurityError("目标路径不能直接指向根目录本身。")

    return candidate


# ==============================================================================
# 防线二：敏感数据自动正则脱敏
# ==============================================================================

# 18 位中国大陆居民身份证号（优先于手机号匹配，避免内部 11 位子串被误匹配）
_ID_CARD_PATTERN = re.compile(
    r"(?<!\d)([1-9]\d{5})(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}([\dXx])(?!\d)"
)
# 中国大陆 11 位手机号（13x ~ 19x）
_PHONE_PATTERN = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
# 常见电子邮箱地址
_EMAIL_PATTERN = re.compile(r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+)(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def _mask_id_card_match(match: re.Match[str]) -> str:
    full = match.group(0)
    # 保留前 6 位行政区划码与后 4 位校验特征，隐藏中间 8 位出生日期
    return f"{full[:6]}********{full[-4:]}"


def _mask_email_match(match: re.Match[str]) -> str:
    prefix, domain = match.group(1), match.group(2)
    if len(prefix) <= 1:
        masked_prefix = "*"
    elif len(prefix) == 2:
        masked_prefix = f"{prefix[0]}*"
    else:
        masked_prefix = f"{prefix[:2]}***"
    return f"{masked_prefix}{domain}"


def mask_sensitive_value(value: Any) -> Any:
    """对单个值执行敏感信息脱敏（手机号、18 位身份证号、邮箱前缀）。

    支持字符串、被解析为整数的 11 位手机号，以及嵌套 dict/list/tuple。
    """
    if value is None or isinstance(value, (bool, float)):
        return value

    if isinstance(value, int):
        # 防止 Excel/CSV 将 11 位手机号误解析为整型导致漏脱敏
        if 13000000000 <= value <= 19999999999:
            text = str(value)
            return f"{text[:3]}****{text[-4:]}"
        return value

    if isinstance(value, str):
        # 严格按 身份证号 -> 手机号 -> 邮箱 顺序执行
        masked = _ID_CARD_PATTERN.sub(_mask_id_card_match, value)
        masked = _PHONE_PATTERN.sub(r"\1****\2", masked)
        masked = _EMAIL_PATTERN.sub(_mask_email_match, masked)
        return masked

    if isinstance(value, dict):
        return {k: mask_sensitive_value(v) for k, v in value.items()}

    if isinstance(value, list):
        return [mask_sensitive_value(item) for item in value]

    if isinstance(value, tuple):
        return tuple(mask_sensitive_value(item) for item in value)

    return value


def mask_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对查询结果集的所有行执行字段值自动脱敏。"""
    return [{key: mask_sensitive_value(val) for key, val in row.items()} for row in rows]


# ==============================================================================
# 防线三：只读 SQL 语法预检 + 数据库层 Authorizer + 慢查询超时保护
# ==============================================================================

_ALLOWED_AUTHORIZER_ACTIONS: frozenset[int] = frozenset(
    {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
    }
)

_FORBIDDEN_SQL_KEYWORDS = re.compile(
    r"\b("
    r"INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|PRAGMA|VACUUM|"
    r"REINDEX|BEGIN|COMMIT|ROLLBACK|SAVEPOINT|RELEASE|EXPLAIN|TRIGGER"
    r")\b|\bREPLACE\s+INTO\b",
    re.IGNORECASE,
)


def _strip_comments_and_extract_structure(sql: str) -> tuple[str, str]:
    """去除 SQL 注释，同时生成将字符串字面量替换为占位的结构串用于安全校验。

    Returns:
        (cleaned_sql, structural_sql):
        - cleaned_sql: 去除注释后的可执行 SQL；
        - structural_sql: 字符串常量被替换为空占位 `''` 的结构 SQL，避免误伤包含关键字的业务文本。
    """
    cleaned_chars: list[str] = []
    struct_chars: list[str] = []

    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # 单引号字符串字面量（支持 '' 转义）
        if ch == "'":
            cleaned_chars.append(ch)
            struct_chars.append("'")
            i += 1
            while i < n:
                cleaned_chars.append(sql[i])
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        cleaned_chars.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            struct_chars.append("'")
            continue

        # 双引号 / 反引号标识符
        if ch in ('"', "`"):
            quote = ch
            cleaned_chars.append(ch)
            struct_chars.append(ch)
            i += 1
            while i < n:
                cleaned_chars.append(sql[i])
                struct_chars.append(sql[i])
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        cleaned_chars.append(quote)
                        struct_chars.append(quote)
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue

        # 单行注释 -- ...
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] not in ("\n", "\r"):
                i += 1
            cleaned_chars.append(" ")
            struct_chars.append(" ")
            continue

        # 块注释 /* ... */
        if ch == "/" and nxt == "*":
            end_idx = sql.find("*/", i + 2)
            if end_idx == -1:
                raise SecurityError("SQL 存在未闭合的块注释 /* ... */，已拦截。")
            i = end_idx + 2
            cleaned_chars.append(" ")
            struct_chars.append(" ")
            continue

        cleaned_chars.append(ch)
        struct_chars.append(ch)
        i += 1

    return "".join(cleaned_chars).strip(), "".join(struct_chars).strip()


def sql_guard(sql: str) -> str:
    """对 SQL 进行静态只读预检（第一道防线），返回去除注释与尾部单分号后的可执行 SQL。"""
    if not isinstance(sql, str) or not sql.strip():
        raise SecurityError("SQL 语句不能为空。")

    cleaned_sql, structural_sql = _strip_comments_and_extract_structure(sql)
    if not cleaned_sql:
        raise SecurityError("去除注释后 SQL 为空，已拦截。")

    # 允许最多一个语句末尾的分号，拦截多语句注入
    if structural_sql.endswith(";"):
        structural_sql = structural_sql[:-1].rstrip()
        cleaned_sql = cleaned_sql[:-1].rstrip()

    if ";" in structural_sql:
        raise SecurityError("检测到多语句分号 `;`，仅允许执行单条只读查询。")

    # 仅允许 SELECT 或 WITH ... SELECT 开头
    first_token_match = re.match(r"^\s*([A-Za-z_]+)\b", structural_sql)
    if not first_token_match:
        raise SecurityError("无法识别 SQL 起始关键字，仅允许 SELECT 或 WITH ... SELECT。")

    first_keyword = first_token_match.group(1).upper()
    if first_keyword not in {"SELECT", "WITH"}:
        raise SecurityError(
            f"仅允许执行只读 SELECT / WITH 查询，已拦截危险操作：{first_keyword}"
        )

    if first_keyword == "WITH" and not re.search(r"\bSELECT\b", structural_sql, re.IGNORECASE):
        raise SecurityError("WITH 公共表表达式必须以 SELECT 查询结尾。")

    forbidden = _FORBIDDEN_SQL_KEYWORDS.search(structural_sql)
    if forbidden:
        raise SecurityError(f"检测到禁止执行的 SQL 关键字：{forbidden.group(0).upper()}")

    return cleaned_sql


# 保留内部历史名称兼容引用
_precheck_readonly_sql = sql_guard


def _readonly_authorizer(
    action_code: int,
    arg1: str | None,
    arg2: str | None,
    db_name: str | None,
    trigger_name: str | None,
) -> int:
    """SQLite 数据库层只读授权回调：仅放行 SELECT / READ / FUNCTION。"""
    if action_code in _ALLOWED_AUTHORIZER_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _allow_all_authorizer(
    action_code: int,
    arg1: str | None,
    arg2: str | None,
    db_name: str | None,
    trigger_name: str | None,
) -> int:
    """兼容 Python 3.10 sqlite3 的默认放行回调（绕过 `set_authorizer(None)` 失效缺陷）。"""
    return sqlite3.SQLITE_OK


def validate_and_execute_readonly_sql(
    conn: sqlite3.Connection,
    sql: str,
    max_rows: int = 100,
    timeout_seconds: float = 2.0,
) -> dict[str, Any]:
    """校验并在受控沙箱中执行只读 SQL，返回脱敏且截断后的结构化结果。

    Args:
        conn: 目标 SQLite 连接。
        sql: 待执行的只读 SQL 语句。
        max_rows: 最大返回行数（超出自动截断并标记 `truncated=True`）。
        timeout_seconds: 最大执行耗时（秒），默认 2.0 秒。

    Returns:
        包含 `columns`、`rows`、`row_count`、`truncated`、`max_rows`、`execution_ms` 的字典。

    Raises:
        SecurityError: 当 SQL 未通过预检、被 SQLite Authorizer 拒绝或执行超时时抛出。
    """
    if max_rows < 1:
        raise ValueError("max_rows 必须大于等于 1。")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds 必须大于 0。")

    cleaned_sql = _precheck_readonly_sql(sql)

    start_time = time.monotonic()
    timed_out = False

    def _progress_handler() -> int:
        nonlocal timed_out
        if (time.monotonic() - start_time) > timeout_seconds:
            timed_out = True
            return 1
        return 0

    conn.set_authorizer(_readonly_authorizer)
    conn.set_progress_handler(_progress_handler, 1000)

    try:
        cursor = conn.execute(cleaned_sql)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        raw_rows = cursor.fetchmany(max_rows + 1)
    except sqlite3.DatabaseError as exc:
        msg = str(exc)
        if timed_out or "interrupted" in msg.lower():
            raise SecurityError(
                f"SQL 查询执行超时（超过 {timeout_seconds:.1f} 秒），已由进度守护强制中止。"
            ) from exc
        if "not authorized" in msg.lower():
            raise SecurityError(f"SQLite 安全授权器已拒绝该操作：{msg}") from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
        # Python 3.10 的 sqlite3.set_authorizer(None) 不会卸载 C 层回调反而导致后续操作报 not authorized
        if sys.version_info >= (3, 11):
            conn.set_authorizer(None)
        else:
            conn.set_authorizer(_allow_all_authorizer)

    truncated = len(raw_rows) > max_rows
    if truncated:
        raw_rows = raw_rows[:max_rows]

    dict_rows = [dict(zip(columns, row)) for row in raw_rows]
    masked_rows = mask_rows(dict_rows)
    elapsed_ms = round((time.monotonic() - start_time) * 1000.0, 2)

    return {
        "columns": columns,
        "rows": masked_rows,
        "row_count": len(masked_rows),
        "truncated": truncated,
        "max_rows": max_rows,
        "execution_ms": elapsed_ms,
    }
