"""Organization database bootstrap."""

from __future__ import annotations

from importlib import resources
from typing import Any

from recordhub.composition.settings import AppSettings
from recordhub.external.persistence.mysql_organization import (
    MySqlConnection,
    init_schema,
)
from recordhub.external.persistence.mysql_workflow_migration import upgrade_worklog_submission


def _connection(settings: AppSettings) -> MySqlConnection:
    if settings.mysql is None or not settings.mysql.configured:
        raise ValueError(
            "未配置组织数据库：请设置 RECORDHUB_MYSQL_HOST / _USER / _DATABASE"
        )
    return MySqlConnection(
        host=settings.mysql.host,
        port=settings.mysql.port,
        user=settings.mysql.user,
        password=settings.mysql.password,
        database=settings.mysql.database,
        charset=settings.mysql.charset,
    )


def init_organization_database(settings: AppSettings) -> dict[str, Any]:
    """Create the organization tables; safe to run repeatedly."""
    schema = resources.files("recordhub.external.persistence")
    connection = _connection(settings)
    applied = init_schema(connection, schema.joinpath("organization_schema.sql").read_text(encoding="utf-8"))
    if upgrade_worklog_submission(connection):
        applied.append("ALTER TABLE worklog_submission")
    applied.extend(init_schema(connection, schema.joinpath("workflow_schema.sql").read_text(encoding="utf-8")))
    return {"status": "ready", "statements": applied}
