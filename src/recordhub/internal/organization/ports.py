from __future__ import annotations

from typing import Protocol

from recordhub.internal.organization.models import Organization, Person


class OrganizationDirectory(Protocol):
    def get(self) -> Organization: ...

    def refresh(self) -> Organization: ...

    def add_person(self, person: Person) -> Organization: ...

    def update_person(self, person_id: str, changes: dict[str, object]) -> Organization: ...

    def remove_person(self, person_id: str) -> Organization: ...
