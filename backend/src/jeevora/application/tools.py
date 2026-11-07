"""Allow-listed, read-only tools for an external agent (plan Phase 8; exposed over MCP by `api/mcp.py`).

The seam keeps three guarantees whatever tools are added: every call is authorised against the caller's own role (the
agent has no identity of its own), arguments are validated against a schema, and every call is audited. Tools only read
and return system-generated fields, never free text a person typed, so a tool result cannot carry instructions into a
model. A tool that changes state cannot be registered.
"""

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from jeevora.application.queries import CaseFilters
from jeevora.application.services import Services
from jeevora.camel import CamelModel
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CaseStatus
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission

_NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")


class _Args(CamelModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=False)


class ListCasesArgs(_Args):
    queue: str = "OPEN"
    status: CaseStatus | None = None
    text: str | None = Field(default=None, max_length=60)
    limit: int = Field(default=10, ge=1, le=25)


class CaseIdArgs(_Args):
    case_id: uuid.UUID


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    permission: Permission
    args: type[_Args]
    run: Callable[[Services, Actor, Any], Any]
    read_only: bool = True

    def input_schema(self) -> dict[str, Any]:
        return self.args.model_json_schema(by_alias=True)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if not tool.read_only:
            raise ValueError(f"tool {tool.name} changes state; only read-only tools may be exposed")
        if not _NAME.fullmatch(tool.name) or tool.name in self._tools:
            raise ValueError(f"tool name {tool.name!r} is invalid or already registered")
        self._tools[tool.name] = tool

    def visible_to(self, actor: Actor) -> list[Tool]:
        """Only tools the caller could call: an agent is never told about what its user may not do."""
        return [t for t in self._tools.values() if actor.can(t.permission)]

    def call(self, svc: Services, actor: Actor, name: str, arguments: dict[str, Any]) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise ApiError.not_found("Tool")
        actor.authorize(tool.permission)
        try:
            args = tool.args.model_validate(arguments)
        except ValidationError as e:
            fields = ", ".join(".".join(str(p) for p in err["loc"]) for err in e.errors())
            raise ApiError.bad_request("VALIDATION_FAILED", f"Invalid arguments: {fields}") from None
        case_id = getattr(args, "case_id", None)
        svc.audit.record(case_id, actor, "TOOL_CALLED", None, {"tool": name}, None)
        result = tool.run(svc, actor, args)
        return (
            result.model_dump(mode="json", by_alias=True, exclude_none=True)
            if isinstance(result, BaseModel)
            else result
        )


def _list_cases(svc: Services, actor: Actor, a: ListCasesArgs) -> Any:
    page = svc.queries.search(a.queue, a.status, None, 0, a.limit, actor, CaseFilters(text=a.text))
    return page


def _get_case(svc: Services, actor: Actor, a: CaseIdArgs) -> Any:
    return svc.queries.detail(a.case_id, actor).case_view


def _closure_check(svc: Services, actor: Actor, a: CaseIdArgs) -> Any:
    return svc.closure.check(a.case_id, actor)


def default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        Tool("list_cases", "List cases in a work queue (read-only)", Permission.READ_CASES, ListCasesArgs, _list_cases)
    )
    registry.register(
        Tool(
            "get_case",
            "Get one case's state, owner and due date (read-only)",
            Permission.READ_CASES,
            CaseIdArgs,
            _get_case,
        )
    )
    registry.register(
        Tool(
            "check_closure",
            "Report what evidence a case still needs before it can close (read-only)",
            Permission.CHECK_CLOSURE,
            CaseIdArgs,
            _closure_check,
        )
    )
    return registry
