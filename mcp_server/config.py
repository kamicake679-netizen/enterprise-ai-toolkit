"""MCP Server 集中配置模块。

负责从 `.env` 与系统环境变量加载路径及运行参数：
- 将 `MCP_DATA_DIR` 和 `MCP_OUTPUT_DIR` 统一解析为绝对路径；
- 自动确保 `MCP_OUTPUT_DIR` 目录存在；
- 与全局零硬编码约束保持一致，支持通过环境变量或 `.env` 灵活覆盖。
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 项目根目录（enterprise-ai-toolkit/）
PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent


def _resolve_project_path(raw_path: Path | str) -> Path:
    """将相对路径基于项目根目录转为规范化绝对路径。"""
    path = Path(raw_path)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


class Settings(BaseSettings):
    """MCP Server 运行时配置模型。"""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    mcp_data_dir: Path = Field(
        default=Path("data/business_reports"),
        description="企业报表数据源目录（支持相对路径或绝对路径）",
    )
    mcp_output_dir: Path = Field(
        default=Path("outputs"),
        description="图表与报告产物输出目录（自动创建）",
    )
    sql_max_rows: int = Field(
        default=100,
        ge=1,
        le=5000,
        description="单次只读 SQL 查询允许返回的最大行数",
    )
    sql_timeout_seconds: float = Field(
        default=2.0,
        gt=0.1,
        le=30.0,
        description="单次 SQL 查询超时时间（秒）",
    )

    # 预留兼容大模型配置项（供后续 Demo 客户端复用）
    siliconflow_api_key: str = Field(default="", description="硅基流动 API Key")
    siliconflow_base_url: str = Field(
        default="https://api.siliconflow.cn/v1",
        description="OpenAI 兼容接口地址",
    )
    llm_model: str = Field(
        default="deepseek-ai/DeepSeek-V3",
        description="默认对话大模型名称",
    )

    @field_validator("mcp_data_dir", "mcp_output_dir", mode="before")
    @classmethod
    def _normalize_dir(cls, value: Path | str) -> Path:
        return _resolve_project_path(value)

    def ensure_output_dir(self) -> Path:
        """确保输出目录存在并返回绝对路径。"""
        self.mcp_output_dir.mkdir(parents=True, exist_ok=True)
        return self.mcp_output_dir


def load_settings() -> Settings:
    """加载配置并自动确保输出目录存在。"""
    cfg = Settings()
    cfg.ensure_output_dir()
    return cfg


# 默认全局配置实例与常用路径别名
settings: Settings = load_settings()
MCP_DATA_DIR: Path = settings.mcp_data_dir
MCP_OUTPUT_DIR: Path = settings.mcp_output_dir
