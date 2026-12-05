"""MySQL-backed organization directory.

The database stores facts only: who exists, which department they belong to,
what role they hold there and which backbone reviews which student. Everything
the domain model also exposes as a convenience (``Person.role``,
``Person.leader_id``, ``Department.minister_id``) is derived here on load.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

import pymysql
from pymysql.cursors import DictCursor

from recordhub.external.persistence.errors import DataError
from recordhub.internal.organization import (
    Department,
    Membership,
    Organization,
    Person,
)
from recordhub.internal.organization.rules import (
    MEMBERSHIP_ROLES,
    ROLE_BACKBONE,
    ROLE_BASIC,
    ROLE_LEADER,
    ROLE_MINISTER,
    find_anomalies,
    team_leader_id,
)


class OrganizationStoreError(DataError):
    """The organization database could not satisfy a request."""


def init_schema(connection: MySqlConnection, sql: str) -> list[str]:
    """Apply the organization schema statement by statement (idempotent)."""
    applied: list[str] = []
    with connection.transaction() as db:
        with db.cursor() as cursor:
            for chunk in sql.split(";"):
                statement = chunk.strip()
                if not statement:
                    continue
                body = [
                    line
                    for line in statement.splitlines()
                    if line.strip() and not line.strip().startswith("--")
                ]
                if not body:
                    continue
                cursor.execute(statement)
                applied.append(body[0].strip()[:80])
    return applied


class MySqlConnection:
    """One PyMySQL connection per thread, reconnected on demand."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
        charset: str = "utf8mb4",
    ) -> None:
        self._options = {
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "database": database,
            "charset": charset,
            "cursorclass": DictCursor,
            "autocommit": True,
        }
        self._local = threading.local()

    def _connection(self):
        connection = getattr(self._local, "connection", None)
        if connection is None:
            try:
                connection = pymysql.connect(**self._options)
            except pymysql.MySQLError as exc:
                raise OrganizationStoreError(f"无法连接组织数据库：{exc}") from exc
            self._local.connection = connection
        return connection

    def _reset(self) -> None:
        connection = getattr(self._local, "connection", None)
        if connection is not None:
            try:
                connection.close()
            except pymysql.MySQLError:
                pass
        self._local.connection = None

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        for attempt in (1, 2):
            connection = self._connection()
            try:
                with connection.cursor() as cursor:
                    cursor.execute(sql, tuple(params))
                    return list(cursor.fetchall())
            except pymysql.OperationalError as exc:
                self._reset()
                if attempt == 2:
                    raise OrganizationStoreError(f"组织数据库查询失败：{exc}") from exc
            except pymysql.MySQLError as exc:
                raise OrganizationStoreError(f"组织数据库查询失败：{exc}") from exc
        return []

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        connection = self._connection()
        try:
            with connection.cursor() as cursor:
                affected = cursor.execute(sql, tuple(params))
            connection.commit()
            return affected
        except pymysql.MySQLError as exc:
            connection.rollback()
            raise OrganizationStoreError(f"组织数据库写入失败：{exc}") from exc

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        connection = self._connection()
        try:
            connection.begin()
            yield connection
            connection.commit()
        except pymysql.MySQLError as exc:
            connection.rollback()
            raise OrganizationStoreError(f"组织数据库写入失败：{exc}") from exc
        except Exception:
            connection.rollback()
            raise

    @contextmanager
    def cursor_transaction(self) -> Iterator[Any]:
        """A raw cursor inside one transaction, for callers that build their own SQL."""
        connection = self._connection()
        cursor = connection.cursor()
        try:
            connection.begin()
            yield cursor
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            cursor.close()


class MySqlOrganizationDirectory:
    """OrganizationDirectory backed by MySQL, with a short in-process cache."""

    def __init__(self, connection: MySqlConnection, *, cache_seconds: float = 60.0) -> None:
        self.connection = connection
        self.cache_seconds = cache_seconds
        self._lock = threading.RLock()
        self._cached: Organization | None = None
        self._cached_at = 0.0

    # ------------------------------------------------------------------ 读

    def get(self) -> Organization:
        with self._lock:
            if self._cached is not None and time.monotonic() - self._cached_at < self.cache_seconds:
                return self._cached
            return self.refresh()

    def refresh(self) -> Organization:
        with self._lock:
            organization = self._load()
            self._cached = organization
            self._cached_at = time.monotonic()
            return organization

    def _invalidate(self) -> None:
        with self._lock:
            self._cached = None
            self._cached_at = 0.0

    def _load(self) -> Organization:
        department_rows = self.connection.query(
            "SELECT department_id, name, minister_id, active "
            "FROM org_department ORDER BY department_id"
        )
        person_rows = self.connection.query(
            "SELECT person_id, name, org_office, mobile, wecom_account, "
            "wecom_userid, home_department_id, active FROM org_person ORDER BY person_id"
        )
        membership_rows = self.connection.query(
            "SELECT membership_id, person_id, department_id, role "
            "FROM org_membership ORDER BY membership_id"
        )
        assignment_rows = self.connection.query(
            "SELECT department_id, backbone_id, student_id "
            "FROM org_backbone_assignment"
        )

        minister_by_department = {
            row["department_id"]: row["minister_id"] for row in department_rows
        }
        reviewer: dict[tuple[str, str], str] = {
            (row["department_id"], row["student_id"]): row["backbone_id"]
            for row in assignment_rows
        }
        leader = next(
            (
                row["person_id"]
                for row in person_rows
                if row["org_office"] == ROLE_LEADER
            ),
            None,
        )

        memberships_by_person: dict[str, list[Membership]] = {}
        for row in membership_rows:
            department_id = row["department_id"]
            role = row["role"]
            person_id = row["person_id"]
            memberships_by_person.setdefault(person_id, []).append(
                Membership(
                    department_id=department_id,
                    role=role,
                    leader_id=self._leader_for(
                        role,
                        person_id,
                        department_id,
                        reviewer,
                        minister_by_department,
                        leader,
                    ),
                    primary=False,
                )
            )

        persons: list[Person] = []
        for row in person_rows:
            person_id = row["person_id"]
            home = row["home_department_id"]
            memberships = memberships_by_person.get(person_id, [])
            memberships = self._ordered(memberships, home)
            primary = next((item for item in memberships if item.primary), None)
            office = row["org_office"]
            persons.append(
                Person(
                    person_id=person_id,
                    name=row["name"],
                    role=office or (primary.role if primary else ""),
                    department_id=home,
                    leader_id=primary.leader_id if primary else None,
                    memberships=memberships,
                    wecom_account=row["wecom_account"],
                    wecom_userid=row["wecom_userid"],
                    mobile=row["mobile"],
                    org_office=office,
                    active=bool(row["active"]),
                )
            )

        departments = [
            Department(
                department_id=row["department_id"],
                name=row["name"],
                minister_id=row["minister_id"],
                active=bool(row["active"]),
            )
            for row in department_rows
        ]
        return Organization(
            persons=persons,
            departments=departments,
            team_leader_id=team_leader_id(persons),
            anomalies=find_anomalies(departments, persons),
        )

    @staticmethod
    def _ordered(memberships: list[Membership], home: str | None) -> list[Membership]:
        """主部门那条必须排在最前：日报与周期材料都取第一行做兜底。"""
        ordered: list[Membership] = []
        for item in memberships:
            item.primary = home is not None and item.department_id == home
            ordered.append(item)
        ordered.sort(key=lambda item: (not item.primary, item.department_id))
        return ordered

    @staticmethod
    def _leader_for(
        role: str,
        person_id: str,
        department_id: str,
        reviewer: Mapping[tuple[str, str], str],
        minister_by_department: Mapping[str, str | None],
        team_leader: str | None,
    ) -> str | None:
        if role == ROLE_BASIC:
            return reviewer.get((department_id, person_id))
        if role == ROLE_BACKBONE:
            return minister_by_department.get(department_id)
        if role == ROLE_MINISTER:
            return team_leader
        return None

    # ------------------------------------------------------------------ 写

    def add_person(self, person: Person) -> Organization:
        with self._lock:
            with self.connection.transaction() as connection:
                with connection.cursor() as cursor:
                    if self._exists(cursor, "org_person", "person_id", person.person_id):
                        raise ValueError(f"人员 {person.person_id} 已存在")
                    cursor.execute(
                        "INSERT INTO org_person (person_id, name, org_office, mobile, "
                        "wecom_account, wecom_userid, home_department_id, active) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            person.person_id,
                            person.name,
                            person.org_office,
                            person.mobile,
                            person.wecom_account,
                            person.wecom_userid,
                            person.department_id,
                            int(person.active),
                        ),
                    )
                    self._write_tenures(cursor, person)
            self._invalidate()
            return self.refresh()

    def update_person(self, person_id: str, changes: Mapping[str, Any]) -> Organization:
        with self._lock:
            organization = self.get()
            person = organization.person_map().get(person_id)
            if person is None:
                raise ValueError(f"人员 {person_id} 不存在")
            updated = person.model_copy(deep=True)
            for key, value in changes.items():
                if key == "memberships":
                    updated.memberships = [
                        Membership.model_validate(item) for item in value
                    ]
                    continue
                if not hasattr(updated, key):
                    raise ValueError(f"不支持的人员字段：{key}")
                setattr(updated, key, value)
            with self.connection.transaction() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE org_person SET name=%s, org_office=%s, mobile=%s, "
                        "wecom_account=%s, wecom_userid=%s, home_department_id=%s, "
                        "active=%s WHERE person_id=%s",
                        (
                            updated.name,
                            updated.org_office,
                            updated.mobile,
                            updated.wecom_account,
                            updated.wecom_userid,
                            updated.department_id,
                            int(updated.active),
                            person_id,
                        ),
                    )
                    cursor.execute(
                        "DELETE FROM org_membership WHERE person_id=%s", (person_id,)
                    )
                    cursor.execute(
                        "DELETE FROM org_backbone_assignment WHERE student_id=%s",
                        (person_id,),
                    )
                    self._write_tenures(cursor, updated)
            self._invalidate()
            return self.refresh()

    def remove_person(self, person_id: str) -> Organization:
        with self._lock:
            with self.connection.transaction() as connection:
                with connection.cursor() as cursor:
                    if not self._exists(cursor, "org_person", "person_id", person_id):
                        raise ValueError(f"人员 {person_id} 不存在")
                    cursor.execute(
                        "DELETE FROM org_backbone_assignment "
                        "WHERE student_id=%s OR backbone_id=%s",
                        (person_id, person_id),
                    )
                    cursor.execute(
                        "DELETE FROM org_membership WHERE person_id=%s", (person_id,)
                    )
                    cursor.execute(
                        "DELETE FROM org_person WHERE person_id=%s", (person_id,)
                    )
            self._invalidate()
            return self.refresh()

    def _write_tenures(self, cursor, person: Person) -> None:
        """任职与骨干带教关系同事务写入，编号在这里分配。"""
        for membership in person.membership_list():
            if membership.role not in MEMBERSHIP_ROLES:
                raise ValueError(
                    f"人员 {person.person_id} 在部门 {membership.department_id} "
                    f"的角色无效：{membership.role}"
                )
            membership_id = self._next_id(cursor, "org_membership", "membership_id", "M")
            cursor.execute(
                "INSERT INTO org_membership (membership_id, person_id, department_id, role) "
                "VALUES (%s, %s, %s, %s)",
                (
                    membership_id,
                    person.person_id,
                    membership.department_id,
                    membership.role,
                ),
            )
            if membership.role == ROLE_BASIC and membership.leader_id:
                assignment_id = self._next_id(
                    cursor, "org_backbone_assignment", "assignment_id", "A"
                )
                cursor.execute(
                    "INSERT INTO org_backbone_assignment "
                    "(assignment_id, department_id, backbone_id, student_id) "
                    "VALUES (%s, %s, %s, %s)",
                    (
                        assignment_id,
                        membership.department_id,
                        membership.leader_id,
                        person.person_id,
                    ),
                )

    @staticmethod
    def _exists(cursor, table: str, column: str, value: str) -> bool:
        cursor.execute(f"SELECT 1 FROM {table} WHERE {column}=%s LIMIT 1", (value,))
        return cursor.fetchone() is not None

    @staticmethod
    def _next_id(cursor, table: str, column: str, prefix: str) -> str:
        cursor.execute(f"SELECT {column} AS value FROM {table}")
        width = 3 if prefix in {"P", "M", "A"} else 2
        highest = 0
        for row in cursor.fetchall():
            value = str(row["value"])
            if value.startswith(prefix) and value[len(prefix):].isdigit():
                highest = max(highest, int(value[len(prefix):]))
        return f"{prefix}{highest + 1:0{width}d}"
