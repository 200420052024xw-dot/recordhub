from recordhub.external.persistence.mysql_organization import MySqlConnection


WORKFLOW_TABLES = frozenset({
    "worklog_ai_evaluation", "worklog_review_task", "worklog_review_submission",
    "worklog_submission_stats",
    "analysis_cycle", "department_analysis", "department_stage_progress",
    "department_monthly_personnel", "department_monthly_ideas", "department_monthly_meeting_focus",
})


def require_workflow_schema(connection: MySqlConnection) -> None:
    rows = connection.query("SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()")
    missing = WORKFLOW_TABLES - {row["name"] for row in rows}
    if missing:
        raise ValueError("MySQL 工作流表尚未初始化，请先运行 recordhub database init")
    columns = {row["Field"]: row["Null"] for row in connection.query("SHOW COLUMNS FROM worklog_submission")}
    if columns.get("department_id") != "NO" or "name" in columns or "role" in columns:
        raise ValueError("工作日志表仍为旧暂存结构，请先核对待迁记录并运行 recordhub database init")


def upgrade_worklog_submission(connection: MySqlConnection) -> bool:
    """Upgrade the legacy staging table in one ALTER after verifying its references."""
    with connection.transaction() as db, db.cursor() as cursor:
        cursor.execute("SHOW COLUMNS FROM worklog_submission")
        columns = {row["Field"]: row["Null"] for row in cursor.fetchall()}
        if "name" not in columns and "role" not in columns and columns.get("department_id") == "NO":
            return False
        cursor.execute(
            "SELECT COUNT(*) AS unresolved FROM worklog_submission s "
            "LEFT JOIN org_person p ON p.person_id=s.person_id "
            "LEFT JOIN org_department d ON d.department_id=s.department_id "
            "WHERE p.person_id IS NULL OR d.department_id IS NULL"
        )
        unresolved = cursor.fetchone()["unresolved"]
        if unresolved:
            raise ValueError(f"工作日志暂存表有 {unresolved} 条人员或部门待核对，原记录已保留")
        clauses = [f"DROP COLUMN {column}" for column in ("name", "role") if column in columns]
        clauses.extend([
            "MODIFY department_id VARCHAR(16) NOT NULL",
            "ADD CONSTRAINT fk_worklog_submission_person FOREIGN KEY (person_id) REFERENCES org_person (person_id)",
            "ADD CONSTRAINT fk_worklog_submission_department FOREIGN KEY (department_id) REFERENCES org_department (department_id)",
            "COMMENT='正式工作日志'",
        ])
        cursor.execute("ALTER TABLE worklog_submission " + ", ".join(clauses))
    return True
