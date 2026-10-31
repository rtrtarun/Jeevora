import uuid
from dataclasses import dataclass

from jeevora.domain.enums import Role
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import MATRIX, Permission
from jeevora.domain.tenancy import DEFAULT_ORG_ID

SYSTEM_ID = "system"


@dataclass(frozen=True)
class Actor:
    """The authenticated principal as seen by the domain layer."""

    id: str
    roles: frozenset[Role]
    org_id: uuid.UUID = DEFAULT_ORG_ID

    @classmethod
    def system(cls, org_id: uuid.UUID = DEFAULT_ORG_ID) -> "Actor":
        return cls(SYSTEM_ID, frozenset(Role), org_id)

    @classmethod
    def of(cls, actor_id: str, *roles: Role, org_id: uuid.UUID = DEFAULT_ORG_ID) -> "Actor":
        return cls(actor_id, frozenset(roles), org_id)

    @property
    def is_integration(self) -> bool:
        """A machine identity that only holds the integration role (the system actor holds every role)."""
        return self.roles == frozenset({Role.INTEGRATION})

    def has_any(self, *wanted: Role) -> bool:
        return any(r in self.roles for r in wanted)

    def can(self, permission: Permission) -> bool:
        return self.has_any(*MATRIX[permission])

    def authorize(self, permission: Permission) -> None:
        """Raises 403 unless one of the actor's roles holds the permission in the matrix."""
        if not self.can(permission):
            raise ApiError.forbidden(f"Role not permitted to {permission.value.lower().replace('_', ' ')}")
