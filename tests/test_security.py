"""安全沙箱模块单元测试（路径穿越防御、敏感数据脱敏、只读 SQL 沙箱与超时守护）。"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from mcp_server.security import (
    SecurityError,
    _allow_all_authorizer,
    _readonly_authorizer,
    mask_rows,
    mask_sensitive_value,
    resolve_safe_path,
    sql_guard,
    validate_and_execute_readonly_sql,
)


class TestPathSandbox:
    """测试路径安全沙箱 `resolve_safe_path`。"""

    def test_valid_relative_paths(self, tmp_path: Path) -> None:
        p1 = resolve_safe_path(tmp_path, "report.md")
        assert p1 == (tmp_path / "report.md").resolve()

        p2 = resolve_safe_path(tmp_path, "sub/report.md")
        assert p2 == (tmp_path / "sub" / "report.md").resolve()

    @pytest.mark.parametrize(
        "malicious_path",
        [
            "",
            "   ",
            ".",
            "../../etc/passwd",
            "..\\.env",
            "../.env",
            "../secret.txt",
            "..\\secret.txt",
            "reports/../../secret.txt",
            "/etc/passwd",
            "\\Windows\\System32\\drivers\\etc\\hosts",
            "C:\\Windows\\win.ini",
            "D:/evil.md",
            "report\x00.md",
        ],
    )
    def test_reject_traversal_and_absolute_paths(
        self, tmp_path: Path, malicious_path: str
    ) -> None:
        with pytest.raises(SecurityError):
            resolve_safe_path(tmp_path, malicious_path)


class TestDataMasking:
    """测试手机号、18 位身份证号与邮箱自动脱敏。"""

    def test_mask_phone_string_and_int(self) -> None:
        assert mask_sensitive_value("13812345678") == "138****5678"
        assert mask_sensitive_value(13987654321) == "139****4321"
        assert mask_sensitive_value(42) == 42

    def test_mask_id_card_and_email(self) -> None:
        assert mask_sensitive_value("11010519900307123X") == "110105********123X"
        assert mask_sensitive_value("310101199505054321") == "310101********4321"
        assert mask_sensitive_value("zhangsan@example.com") == "zh***@example.com"
        assert mask_sensitive_value("a@b.cn") == "*@b.cn"
        assert mask_sensitive_value("ab@b.cn") == "a*@b.cn"

    def test_mask_mixed_text_and_rows(self) -> None:
        text = "客户手机18600001234，身份证310101199505054321，邮箱ops_team@corp.cn"
        masked = mask_sensitive_value(text)
        assert "186****1234" in masked
        assert "310101********4321" in masked
        assert "op***@corp.cn" in masked
        assert "18600001234" not in masked
        assert "310101199505054321" not in masked

        rows = mask_rows(
            [
                {
                    "phone": "13800138000",
                    "id_card": "11010519900307123X",
                    "amount": 99.5,
                }
            ]
        )
        assert rows == [
            {
                "phone": "138****8000",
                "id_card": "110105********123X",
                "amount": 99.5,
            }
        ]


class TestReadonlySqlSandbox:
    """测试只读 SQL 语法预检（`sql_guard`）、SQLite Authorizer、慢查询超时与截断脱敏。"""

    @pytest.fixture
    def mem_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE users ("
            "id INTEGER PRIMARY KEY, name TEXT, phone TEXT, id_card TEXT, note TEXT)"
        )
        conn.executemany(
            "INSERT INTO users (id, name, phone, id_card, note) VALUES (?, ?, ?, ?, ?)",
            [
                (
                    1,
                    "张三",
                    "13811112222",
                    "11010519900307123X",
                    "备注含 DROP 字样但属于普通字符串",
                ),
                (
                    2,
                    "李四",
                    "13933334444",
                    "310101199505054321",
                    "联系邮箱 lisi@corp.com",
                ),
                (
                    3,
                    "王五",
                    "18655556666",
                    "440301198812129876",
                    "正常订单",
                ),
            ],
        )
        conn.commit()
        yield conn
        conn.close()

    def test_select_with_masking_and_max_rows_truncation(
        self, mem_conn: sqlite3.Connection
    ) -> None:
        # 触发 max_rows 截断
        res = validate_and_execute_readonly_sql(
            mem_conn,
            "SELECT id, name, phone, id_card, note FROM users ORDER BY id;",
            max_rows=2,
        )
        assert res["columns"] == ["id", "name", "phone", "id_card", "note"]
        assert res["row_count"] == 2
        assert res["max_rows"] == 2
        assert res["truncated"] is True
        assert res["rows"][0]["phone"] == "138****2222"
        assert res["rows"][0]["id_card"] == "110105********123X"
        assert res["rows"][1]["id_card"] == "310101********4321"
        assert res["rows"][1]["note"] == "联系邮箱 li***@corp.com"

        # 未超出 max_rows 不触发截断
        full_res = validate_and_execute_readonly_sql(
            mem_conn,
            "SELECT id, phone, id_card FROM users ORDER BY id",
            max_rows=10,
        )
        assert full_res["row_count"] == 3
        assert full_res["truncated"] is False

    def test_string_literal_containing_keyword_is_allowed(
        self, mem_conn: sqlite3.Connection
    ) -> None:
        res = validate_and_execute_readonly_sql(
            mem_conn,
            "SELECT name FROM users WHERE note LIKE '%DROP%'",
        )
        assert res["row_count"] == 1
        assert res["rows"][0]["name"] == "张三"

    def test_with_cte_select_allowed(self, mem_conn: sqlite3.Connection) -> None:
        res = validate_and_execute_readonly_sql(
            mem_conn,
            "WITH t AS (SELECT id, phone FROM users) SELECT COUNT(*) AS cnt FROM t",
        )
        assert res["rows"] == [{"cnt": 3}]

    @pytest.mark.parametrize(
        "bad_sql",
        [
            "",
            "   -- only comment",
            "DROP TABLE users",
            "DELETE FROM users WHERE id = 1",
            "INSERT INTO users VALUES (4, 'a', '13800000000', '11010519900307123X', 'x')",
            "UPDATE users SET name = 'hack'",
            "PRAGMA table_info(users)",
            "ATTACH DATABASE ':memory:' AS extra",
            "SELECT * FROM users; DROP TABLE users",
            "SELECT 1; DELETE FROM users",
            "/* unclosed comment SELECT 1",
            "WITH c AS (SELECT 1) DELETE FROM users",
        ],
    )
    def test_forbidden_sql_rejected_by_sql_guard_and_sandbox(
        self, mem_conn: sqlite3.Connection, bad_sql: str
    ) -> None:
        with pytest.raises(SecurityError):
            sql_guard(bad_sql)
        with pytest.raises(SecurityError):
            validate_and_execute_readonly_sql(mem_conn, bad_sql)

    @pytest.mark.parametrize(
        "write_or_admin_sql",
        [
            "DROP TABLE users",
            "DELETE FROM users WHERE id = 1",
            "UPDATE users SET name = 'hack' WHERE id = 1",
            "INSERT INTO users VALUES (9, 'evil', '13800000000', '11010519900307123X', 'x')",
            "PRAGMA table_info(users)",
            "ATTACH DATABASE ':memory:' AS extra",
        ],
    )
    def test_sqlite_set_authorizer_blocks_write_and_pragma_directly(
        self, mem_conn: sqlite3.Connection, write_or_admin_sql: str
    ) -> None:
        """独立验证第二道防线：即使绕过静态 sql_guard，SQLite set_authorizer 仍 100% 拦截。"""
        mem_conn.set_authorizer(_readonly_authorizer)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                mem_conn.execute(write_or_admin_sql)
        finally:
            if sys.version_info >= (3, 11):
                mem_conn.set_authorizer(None)
            else:
                mem_conn.set_authorizer(_allow_all_authorizer)

        # 验证数据未被篡改且表仍然完整
        count = mem_conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        assert count == 3

    def test_recursive_cte_blocked_by_authorizer(self, mem_conn: sqlite3.Connection) -> None:
        recursive_sql = """
        WITH RECURSIVE cnt(x) AS (
            SELECT 1
            UNION ALL
            SELECT x + 1 FROM cnt WHERE x < 100
        )
        SELECT SUM(x) FROM cnt
        """
        with pytest.raises(SecurityError, match="安全授权器"):
            validate_and_execute_readonly_sql(mem_conn, recursive_sql)

    def test_slow_query_timeout_interrupted(self, mem_conn: sqlite3.Connection) -> None:
        # 构造 100 行基础表，再做 4 重笛卡尔积（1 亿次组合），确保触发 progress_handler 超时守护
        mem_conn.execute("CREATE TABLE nums (n INTEGER)")
        mem_conn.executemany("INSERT INTO nums (n) VALUES (?)", [(i,) for i in range(100)])
        mem_conn.commit()
        slow_sql = """
        SELECT COUNT(*)
        FROM nums a
        CROSS JOIN nums b
        CROSS JOIN nums c
        CROSS JOIN nums d
        """
        with pytest.raises(SecurityError, match="超时"):
            validate_and_execute_readonly_sql(mem_conn, slow_sql, timeout_seconds=0.1)
