from __future__ import annotations

from pydantic import Field

from recordhub.internal.kernel import StrictModel


class Membership(StrictModel):
    department_id: str
    role: str
    leader_id: str | None = None
    primary: bool = False


class Person(StrictModel):
    person_id: str
    name: str
    role: str
    department_id: str | None = None
    leader_id: str | None = None
    memberships: list[Membership] = Field(default_factory=list)
    # 企业微信成员账号。通知按主体 + userid 投递。
    wecom_account: str = "default"
    wecom_userid: str | None = None
    mobile: str | None = None
    # 组织级职务（团队负责人 / 管理员）。与部门内任职角色无关。
    org_office: str | None = None
    source_record_id: str | None = None
    active: bool = True

    def membership_list(self) -> list[Membership]:
        if self.memberships:
            return self.memberships
        if not self.department_id:
            return []
        return [
            Membership(
                department_id=self.department_id,
                role=self.role,
                leader_id=self.leader_id,
                primary=True,
            )
        ]

    def notify_target(self) -> tuple[str, str] | None:
        """通知收件人：(企业微信主体, userid)。未绑定时返回 None。"""
        userid = (self.wecom_userid or "").strip()
        if not userid:
            return None
        return (self.wecom_account or "default", userid)


class Department(StrictModel):
    department_id: str
    name: str
    minister_id: str | None = None
    source_record_id: str | None = None
    active: bool = True


class Organization(StrictModel):
    persons: list[Person]
    departments: list[Department]
    team_leader_id: str | None = None
    anomalies: list[str] = Field(default_factory=list)

    def person_map(self) -> dict[str, Person]:
        return {person.person_id: person for person in self.persons}

    def department_map(self) -> dict[str, Department]:
        return {department.department_id: department for department in self.departments}

    def memberships_of(self, person_id: str) -> list[Membership]:
        person = self.person_map().get(person_id)
        return person.membership_list() if person else []

    def membership(self, person_id: str, department_id: str) -> Membership | None:
        for item in self.memberships_of(person_id):
            if item.department_id == department_id:
                return item
        return None

    def person_in_department(self, person_id: str, department_id: str) -> Person | None:
        person = self.person_map().get(person_id)
        return person if person and self.membership(person_id, department_id) else None

    def departments_of(self, person_id: str) -> list[str]:
        return [item.department_id for item in self.memberships_of(person_id)]

    def evaluator_for(self, person_id: str, department_id: str) -> str | None:
        item = self.membership(person_id, department_id)
        return item.leader_id if item else None

    def members_in_department(
        self,
        department_id: str,
        roles: set[str] | None = None,
    ) -> list[tuple[Person, Membership]]:
        result: list[tuple[Person, Membership]] = []
        for person in self.persons:
            if not person.active:
                continue
            for item in person.membership_list():
                if item.department_id != department_id:
                    continue
                if roles is not None and item.role not in roles:
                    continue
                result.append((person, item))
        result.sort(key=lambda pair: pair[0].person_id)
        return result

    def reports_of(
        self,
        evaluator_id: str,
        department_id: str | None = None,
    ) -> list[tuple[Person, Membership]]:
        result: list[tuple[Person, Membership]] = []
        for person in self.persons:
            for item in person.membership_list():
                if item.leader_id != evaluator_id:
                    continue
                if department_id is not None and item.department_id != department_id:
                    continue
                result.append((person, item))
        result.sort(key=lambda pair: pair[0].person_id)
        return result

    def subordinates(self) -> dict[str, list[Person]]:
        grouped: dict[str, list[Person]] = {}
        for person in self.persons:
            for item in person.membership_list():
                if item.leader_id:
                    grouped.setdefault(item.leader_id, []).append(person)
        result: dict[str, list[Person]] = {}
        for leader_id, people in grouped.items():
            seen: set[str] = set()
            unique: list[Person] = []
            for person in people:
                if person.person_id in seen:
                    continue
                seen.add(person.person_id)
                unique.append(person)
            unique.sort(key=lambda item: item.person_id)
            result[leader_id] = unique
        return result

    def persons_named(self, name: str) -> list[Person]:
        target = name.strip()
        if not target:
            return []
        return [
            person
            for person in self.persons
            if person.active and person.name.strip() == target
        ]