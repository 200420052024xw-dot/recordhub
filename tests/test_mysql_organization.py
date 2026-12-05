from __future__ import annotations

import unittest
from contextlib import contextmanager

from recordhub.external.persistence.mysql_organization import (
    MySqlOrganizationDirectory,
)
from recordhub.internal.organization import Membership, Person
from recordhub.internal.organization.rules import (
    ROLE_BACKBONE,
    ROLE_BASIC,
    ROLE_LEADER,
    ROLE_MINISTER,
)


class FakeCursor:
    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection
        self._rows: list[dict] = []

    def execute(self, sql: str, params=()) -> None:
        self.connection.executed.append((sql.strip(), tuple(params)))
        if sql.strip().upper().startswith("SELECT"):
            self._rows = self.connection.select(sql)

    def fetchall(self) -> list[dict]:
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc) -> None:
        return None


class FakeDatabase:
    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.connection)


class FakeConnection:
    """Serves the four load queries and records every write statement."""

    def __init__(self, rows: dict[str, list[dict]]) -> None:
        self.rows = rows
        self.executed: list[tuple[str, tuple]] = []

    def select(self, sql: str) -> list[dict]:
        if sql.strip().upper().startswith("SELECT 1 FROM"):
            return []
        if " AS value FROM " in sql:
            column = sql.split("SELECT ", 1)[1].split(" AS", 1)[0].strip()
            rows = self.select("FROM " + sql.split(" FROM ", 1)[1])
            return [{**row, "value": row.get(column)} for row in rows]
        for table, rows in self.rows.items():
            if f"FROM {table}" in sql:
                return rows
        return []

    def query(self, sql: str, params=()) -> list[dict]:
        return self.select(sql)

    def execute(self, sql: str, params=()) -> int:
        self.executed.append((sql.strip(), tuple(params)))
        return 1

    @contextmanager
    def transaction(self):
        yield FakeDatabase(self)


def load_rows() -> dict[str, list[dict]]:
    return {
        "org_department": [
            {"department_id": "D01", "name": "一部", "minister_id": "P002", "active": 1},
        ],
        "org_person": [
            {"person_id": "P001", "name": "基层甲", "org_office": None, "mobile": "1",
             "wecom_account": "default", "wecom_userid": None,
             "home_department_id": "D01", "active": 1},
            {"person_id": "P002", "name": "部长乙", "org_office": None, "mobile": "2",
             "wecom_account": "default", "wecom_userid": "wm",
             "home_department_id": "D01", "active": 1},
            {"person_id": "P003", "name": "骨干丙", "org_office": None, "mobile": "3",
             "wecom_account": "corp-b", "wecom_userid": "wb",
             "home_department_id": "D01", "active": 1},
            {"person_id": "P004", "name": "负责人丁", "org_office": ROLE_LEADER,
             "mobile": "4", "wecom_account": "default", "wecom_userid": "wl",
             "home_department_id": None, "active": 1},
        ],
        "org_membership": [
            {"membership_id": "M001", "person_id": "P001", "department_id": "D01",
             "role": ROLE_BASIC},
            {"membership_id": "M002", "person_id": "P002", "department_id": "D01",
             "role": ROLE_MINISTER},
            {"membership_id": "M003", "person_id": "P003", "department_id": "D01",
             "role": ROLE_BACKBONE},
        ],
        "org_backbone_assignment": [
            {"department_id": "D01", "backbone_id": "P003", "student_id": "P001"},
        ],
    }


class MySqlDirectoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connection = FakeConnection(load_rows())
        self.directory = MySqlOrganizationDirectory(self.connection)

    def test_leader_is_derived_per_role(self):
        people = self.directory.refresh().person_map()
        self.assertEqual("P003", people["P001"].leader_id)   # 基层 → 骨干表
        self.assertEqual("P002", people["P003"].leader_id)   # 骨干 → 部长
        self.assertEqual("P004", people["P002"].leader_id)   # 部长 → 团队负责人
        self.assertIsNone(people["P004"].leader_id)

    def test_person_role_and_office(self):
        organization = self.directory.refresh()
        people = organization.person_map()
        self.assertEqual(ROLE_BASIC, people["P001"].role)
        self.assertEqual(ROLE_LEADER, people["P004"].role)
        self.assertEqual(ROLE_LEADER, people["P004"].org_office)
        self.assertEqual("P004", organization.team_leader_id)

    def test_primary_membership_comes_first(self):
        organization = self.directory.refresh()
        memberships = organization.person_map()["P001"].membership_list()
        self.assertTrue(memberships[0].primary)

    def test_department_minister_is_read_from_the_department(self):
        organization = self.directory.refresh()
        self.assertEqual("P002", organization.department_map()["D01"].minister_id)

    def test_healthy_organization_has_no_anomalies(self):
        self.assertEqual([], self.directory.refresh().anomalies)

    def test_wecom_account_and_userid_are_read_from_the_database(self):
        people = self.directory.refresh().person_map()
        self.assertEqual(("default", "wm"), people["P002"].notify_target())
        self.assertEqual("corp-b", people["P003"].wecom_account)
        self.assertIsNone(people["P001"].notify_target())

    def test_added_person_stores_the_wecom_account_and_userid(self):
        person = Person(
            person_id="P009",
            name="新同学",
            role=ROLE_BASIC,
            department_id="D01",
            leader_id="P003",
            wecom_account="corp-b",
            wecom_userid="wu",
            memberships=[
                Membership(department_id="D01", role=ROLE_BASIC,
                           leader_id="P003", primary=True),
            ],
        )
        self.directory.add_person(person)
        insert = next(
            params for sql, params in self.connection.executed
            if sql.startswith("INSERT INTO org_person")
        )
        self.assertEqual(("corp-b", "wu"), insert[4:6])

    def test_update_persists_the_wecom_account_and_userid(self):
        self.directory.update_person("P002", {"wecom_account": "corp-b", "wecom_userid": "zhangsan"})
        update = next(
            params for sql, params in self.connection.executed
            if sql.startswith("UPDATE org_person")
        )
        self.assertEqual(("corp-b", "zhangsan"), update[3:5])

    def test_person_statements_no_longer_touch_the_feishu_open_id(self):
        directory = MySqlOrganizationDirectory(self.connection)
        directory.refresh()
        directory.update_person("P002", {"wecom_userid": "zhangsan"})
        self.assertEqual([], [
            sql for sql, _ in self.connection.executed if "open_id" in sql
        ])


if __name__ == "__main__":
    unittest.main()
