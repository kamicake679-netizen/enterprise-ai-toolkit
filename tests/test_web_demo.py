"""Web 工作台后端接口、产物路径沙箱与 SSE MCP 桥接自动化测试。"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from web_demo.app import app


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.split("\n\n"):
        if not block.strip():
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


def test_web_homepage_health_and_meta() -> None:
    with TestClient(app) as client:
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "企业经营智能分析工作台" in r_home.text

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_meta = client.get("/api/meta")
        assert r_meta.status_code == 200
        data = r_meta.json()
        assert data["status"] == "ok"
        assert data["table_count"] >= 4
        assert len(data["quick_scenarios"]) == 3
        assert len(data["security_guards"]) == 3


@pytest.mark.parametrize(
    "malicious_path",
    [
        "../.env",
        "..%2F.env",
        "../../etc/passwd",
        "evil.py",
        "subdir/../../secret.txt",
    ],
)
def test_outputs_endpoint_blocks_traversal_and_unsafe_extensions(malicious_path: str) -> None:
    with TestClient(app) as client:
        resp = client.get(f"/api/outputs/{malicious_path}")
        assert resp.status_code in {400, 403, 404}
        if resp.status_code == 403:
            assert resp.json()["status"] == "error"


def test_analyze_sse_security_and_anomaly_offline_flow() -> None:
    with TestClient(app) as client:
        # 1. 安全防线实测剧本（验证 SQL 注入拦截 + 路径穿越拦截 + 手机号脱敏）
        r_sec = client.post(
            "/api/analyze",
            json={"preset": "security", "mode": "offline"},
        )
        assert r_sec.status_code == 200
        sec_events = _parse_sse_events(r_sec.text)
        ev_names = [name for name, _ in sec_events]
        assert "connected" in ev_names
        assert "tool_result" in ev_names
        assert "final" in ev_names

        tool_results = [payload for name, payload in sec_events if name == "tool_result"]
        assert len(tool_results) == 3
        assert tool_results[0]["is_error"] is True  # DROP TABLE 被拦截
        assert tool_results[1]["is_error"] is True  # ../.env 被拦截
        assert tool_results[2]["is_error"] is False  # 脱敏查询成功

        final_sec = [payload for name, payload in sec_events if name == "final"][-1]
        assert "****" in final_sec["final_answer"]

        # 2. 经营异常排查剧本（验证 200 DPI PNG 图表和 Markdown 简报可通过安全 URL 访问）
        r_anom = client.post(
            "/api/analyze",
            json={"preset": "anomaly", "mode": "offline"},
        )
        assert r_anom.status_code == 200
        anom_events = _parse_sse_events(r_anom.text)
        final_anom = [payload for name, payload in anom_events if name == "final"][-1]
        artifacts = final_anom["artifacts"]
        image_arts = [a for a in artifacts if a["media_kind"] == "image"]
        md_arts = [a for a in artifacts if a["media_kind"] == "markdown"]
        assert len(image_arts) >= 2
        assert len(md_arts) >= 1

        img_resp = client.get(image_arts[0]["url"])
        assert img_resp.status_code == 200
        assert img_resp.headers["content-type"].startswith("image/png")
        assert len(img_resp.content) > 5000

        md_resp = client.get(md_arts[0]["url"])
        assert md_resp.status_code == 200
        assert "企业多源经营异常排查审计简报" in md_resp.text


def test_offline_casual_question_does_not_trigger_anomaly_dump() -> None:
    with TestClient(app) as client:
        r_time = client.post(
            "/api/analyze",
            json={"prompt": "今天什么时间", "mode": "offline"},
        )
        assert r_time.status_code == 200
        events = _parse_sse_events(r_time.text)
        final_ev = [payload for name, payload in events if name == "final"][-1]
        assert final_ev["tool_calls_count"] == 0
        assert "现在是" in final_ev["final_answer"]
        assert "企业多源经营异常排查结论" not in final_ev["final_answer"]

        r_chat = client.post(
            "/api/analyze",
            json={"prompt": "帮我写一首关于春天的诗", "mode": "offline"},
        )
        assert r_chat.status_code == 200
        chat_events = _parse_sse_events(r_chat.text)
        chat_final = [payload for name, payload in chat_events if name == "final"][-1]
        assert chat_final["tool_calls_count"] == 0
        assert "免密钥快速演示模式" in chat_final["final_answer"]

