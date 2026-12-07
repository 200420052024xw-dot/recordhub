"""Environment based configuration used by infrastructure tools."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from recordhub.external.llm.settings import DeepSeekSettings


@dataclass(frozen=True, slots=True)
class MySqlSettings:
    host: str
    port: int
    user: str
    password: str
    database: str
    charset: str = "utf8mb4"

    @property
    def configured(self) -> bool:
        return bool(self.host and self.user and self.database)


@dataclass(frozen=True, slots=True)
class WecomAccountSettings:
    corp_id: str
    secret: str
    agent_id: int


@dataclass(frozen=True, slots=True)
class WecomBotSettings:
    bot_id: str
    secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WecomSettings:
    accounts: dict[str, WecomAccountSettings]
    base_url: str = "https://qyapi.weixin.qq.com"
    admin_account: str = "default"
    admin_userid: str = ""
    bot_accounts: dict[str, WecomBotSettings] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        return bool(self.accounts or self.bot_accounts)


WECOM_ENV_PREFIX = "RECORDHUB_WECOM_"
WECOM_ENV_SUFFIXES = ("_BOT_SECRET", "_BOT_ID", "_CORPID", "_SECRET", "_AGENTID")


def _wecom_settings_from_env() -> WecomSettings | None:
    """账户名经大小写还原：<NAME> 形如 DEFAULT / CORP_B，对应 default / corp-b。"""
    names: set[str] = set()
    for key in os.environ:
        if not key.startswith(WECOM_ENV_PREFIX):
            continue
        tail = key[len(WECOM_ENV_PREFIX):]
        for suffix in WECOM_ENV_SUFFIXES:
            if tail.endswith(suffix):
                names.add(tail[: -len(suffix)])
                break
    accounts: dict[str, WecomAccountSettings] = {}
    bot_accounts: dict[str, WecomBotSettings] = {}
    for name in sorted(names):
        env_base = f"{WECOM_ENV_PREFIX}{name}"
        alias = name.lower().replace("_", "-")
        bot_id = os.getenv(f"{env_base}_BOT_ID", "").strip()
        bot_secret = os.getenv(f"{env_base}_BOT_SECRET", "").strip()
        if bot_id or bot_secret:
            if not (bot_id and bot_secret):
                raise ValueError(f"企业微信机器人 {alias} 需同时配置 BOT_ID 和 BOT_SECRET")
            bot_accounts[alias] = WecomBotSettings(bot_id, bot_secret)
            continue
        corp_id = os.getenv(f"{env_base}_CORPID", "").strip()
        secret = os.getenv(f"{env_base}_SECRET", "").strip()
        agent_raw = os.getenv(f"{env_base}_AGENTID", "").strip()
        if not (corp_id or secret or agent_raw):
            continue
        if not (corp_id and secret and agent_raw):
            raise ValueError(
                f"企业微信账户 {name.lower().replace('_', '-')} 配置残缺：需要 "
                f"{env_base}_CORPID、{env_base}_SECRET、{env_base}_AGENTID 三项齐全"
            )
        try:
            agent_id = int(agent_raw)
        except ValueError as exc:
            raise ValueError(f"{env_base}_AGENTID 必须是整数：{agent_raw}") from exc
        accounts[alias] = WecomAccountSettings(
            corp_id=corp_id, secret=secret, agent_id=agent_id
        )
    if not (accounts or bot_accounts):
        return None
    return WecomSettings(
        accounts=accounts,
        bot_accounts=bot_accounts,
        base_url=os.getenv("RECORDHUB_WECOM_BASE_URL", "https://qyapi.weixin.qq.com").rstrip("/"),
        admin_account=os.getenv("RECORDHUB_WECOM_ADMIN_ACCOUNT", "").strip().lower() or "default",
        admin_userid=os.getenv("RECORDHUB_WECOM_ADMIN_USERID", "").strip(),
    )


def _optional_date(name: str) -> date | None:
    """读取可选的日期配置（YYYY-MM-DD）；留空表示不启用。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 不是合法日期（YYYY-MM-DD）：{raw}") from exc


def load_env_file(path: str | Path = ".env", *, override: bool = False) -> None:
    """Load a dependency-free .env file into the process environment."""
    env_path = Path(path)
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value


@dataclass(frozen=True, slots=True)
class AppSettings:
    deepseek: DeepSeekSettings
    mysql: MySqlSettings | None = None
    wecom: WecomSettings | None = None
    http_timeout_seconds: float = 30.0
    state_dir: str = "data/state-v2"
    schedule_config_path: str = "config/schedules.toml"
    admin_token: str = ""
    workbuddy_token: str = ""
    llm_concurrency: int = 3
    # 单次日报预约最多处理多少条日志；并发仍由 llm_concurrency 控制。
    # 太小会把一天拆成很多次链式预约，默认一次处理完 50 条。
    llm_batch_size: int = 50
    llm_max_attempts: int = 3
    # 日志评价遇到接口/网络失败时的延后重试：间隔多少分钟、最多几次。
    llm_retry_interval_minutes: int = 60
    llm_retry_limit: int = 3
    # 已完成快照保留天数；周期分析可以从正式日志表重建材料。
    snapshot_retention_days: int = 2
    # 系统正式启用日（YYYY-MM-DD）。留空则「所有时间」从最早一条记录算起；
    # 配了则启用日之前不算应交日志的天数。
    start_date: date | None = None
    # 未完成的日期：超过多少天发管理员告警、超过多少天连状态文件一起清理。
    # 已完成的状态按 snapshot_retention_days 回收，未完成的只能靠这两档兜底。
    stale_incomplete_alert_days: int = 3
    stale_incomplete_purge_days: int = 7
    scheduler_enabled: bool = True
    workflow2_enabled: bool = False
    log_dir: str = "logs"
    log_retention_days: int = 3
    log_level: str = "INFO"
    log_max_bytes: int = 20 * 1024 * 1024
    log_directory_max_bytes: int = 1024 * 1024 * 1024
    alert_ai_enabled: bool = True
    alert_analysis_timeout_seconds: int = 15
    alert_summary_minutes: int = 360
    release: str = "unknown"
    # ops 运维接口的 Bearer Token；留空时 ops 接口 503 不可用。
    ops_token: str = ""
    # ops 运维接口的第二道口令（请求头 X-Ops-Password）；留空时 ops 接口 503 不可用。
    ops_password: str = ""
    # 网页端会话 cookie 的签名密钥；留空时网页端点 503 不可用。
    web_session_secret: str = ""
    # 网页端入口地址：通知消息里的「填写入口 / 评价入口 / 详情」链接都指向这里。
    web_base_url: str = ""
    # 评价督办收件人（总督查）的企微 userid；留空时部长未审核名单不发。
    review_supervisor_userid: str = ""

    @classmethod
    def from_env(cls) -> "AppSettings":
        return cls(
            deepseek=DeepSeekSettings(
                api_key=os.getenv("DEEPSEEK_API_KEY", ""),
                model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
                base_url=os.getenv(
                    "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
                ).rstrip("/"),
            ),
            mysql=MySqlSettings(
                host=os.getenv("RECORDHUB_MYSQL_HOST", "").strip(),
                port=int(os.getenv("RECORDHUB_MYSQL_PORT", "3306")),
                user=os.getenv("RECORDHUB_MYSQL_USER", "").strip(),
                password=os.getenv("RECORDHUB_MYSQL_PASSWORD", ""),
                database=os.getenv("RECORDHUB_MYSQL_DATABASE", "").strip(),
            ),
            wecom=_wecom_settings_from_env(),
            http_timeout_seconds=float(
                os.getenv("RECORDHUB_HTTP_TIMEOUT_SECONDS", "30")
            ),
            state_dir=os.getenv("RECORDHUB_STATE_DIR", "data/state-v2"),
            schedule_config_path=os.getenv(
                "RECORDHUB_SCHEDULE_CONFIG", "config/schedules.toml"
            ),
            admin_token=os.getenv("RECORDHUB_ADMIN_TOKEN", ""),
            workbuddy_token=os.getenv("RECORDHUB_WORKBUDDY_TOKEN", "").strip(),
            llm_concurrency=_positive_int("RECORDHUB_LLM_CONCURRENCY", 3),
            llm_batch_size=_positive_int("RECORDHUB_LLM_BATCH_SIZE", 50),
            llm_max_attempts=_positive_int("RECORDHUB_LLM_MAX_ATTEMPTS", 3),
            llm_retry_interval_minutes=_positive_int(
                "RECORDHUB_LLM_RETRY_INTERVAL_MINUTES", 60
            ),
            llm_retry_limit=_positive_int("RECORDHUB_LLM_RETRY_LIMIT", 3),
            snapshot_retention_days=_positive_int(
                "RECORDHUB_SNAPSHOT_RETENTION_DAYS", 2
            ),
            start_date=_optional_date("RECORDHUB_START_DATE"),
            stale_incomplete_alert_days=_positive_int(
                "RECORDHUB_STALE_INCOMPLETE_ALERT_DAYS", 3
            ),
            stale_incomplete_purge_days=_positive_int(
                "RECORDHUB_STALE_INCOMPLETE_PURGE_DAYS", 7
            ),
            scheduler_enabled=_boolean("RECORDHUB_SCHEDULER_ENABLED", True),
            workflow2_enabled=_boolean("RECORDHUB_WORKFLOW2_ENABLED", False),
            log_dir=os.getenv("RECORDHUB_LOG_DIR", "logs").strip() or "logs",
            log_retention_days=_positive_int(
                "RECORDHUB_LOG_RETENTION_DAYS", 3
            ),
            log_level=_log_level("RECORDHUB_LOG_LEVEL", "INFO"),
            log_max_bytes=_positive_int("RECORDHUB_LOG_MAX_BYTES", 20 * 1024 * 1024),
            log_directory_max_bytes=_positive_int("RECORDHUB_LOG_DIRECTORY_MAX_BYTES", 1024 * 1024 * 1024),
            alert_ai_enabled=_boolean("RECORDHUB_ALERT_AI_ENABLED", True),
            alert_analysis_timeout_seconds=_positive_int("RECORDHUB_ALERT_ANALYSIS_TIMEOUT_SECONDS", 15),
            alert_summary_minutes=_positive_int("RECORDHUB_ALERT_SUMMARY_MINUTES", 360),
            release=os.getenv("RECORDHUB_RELEASE", "unknown").strip() or "unknown",
            ops_token=os.getenv("RECORDHUB_OPS_TOKEN", "").strip(),
            ops_password=os.getenv("RECORDHUB_OPS_PASSWORD", "").strip(),
            web_session_secret=os.getenv("RECORDHUB_WEB_SESSION_SECRET", "").strip(),
            web_base_url=os.getenv("RECORDHUB_WEB_BASE_URL", "").strip().rstrip("/"),
            review_supervisor_userid=os.getenv("RECORDHUB_REVIEW_SUPERVISOR_USERID", "").strip(),
        )

    def missing_variables(self) -> list[str]:
        required = {
            "DEEPSEEK_API_KEY": self.deepseek.api_key,
            "DEEPSEEK_MODEL": self.deepseek.model,
            "RECORDHUB_MYSQL_HOST": self.mysql.host if self.mysql else "",
            "RECORDHUB_MYSQL_USER": self.mysql.user if self.mysql else "",
            "RECORDHUB_MYSQL_DATABASE": self.mysql.database if self.mysql else "",
        }
        return [name for name, value in required.items() if not value]

    def validate(self) -> None:
        if self.stale_incomplete_purge_days <= self.stale_incomplete_alert_days:
            raise ValueError(
                "RECORDHUB_STALE_INCOMPLETE_PURGE_DAYS 必须大于 "
                "RECORDHUB_STALE_INCOMPLETE_ALERT_DAYS，否则状态文件会在"
                "管理员收到告警之前就被删除")
        missing = self.missing_variables()
        if missing:
            raise ValueError(f"Missing environment variables: {', '.join(missing)}")


def _positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _log_level(name: str, default: str) -> str:
    value = os.getenv(name, default).strip().upper()
    if not isinstance(logging.getLevelName(value), int):
        raise ValueError(f"{name} must be one of DEBUG/INFO/WARNING/ERROR/CRITICAL")
    return value


def _boolean(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")
