"""A minimal Model Context Protocol endpoint (JSON-RPC 2.0 over HTTP) for the read-only tool registry.

Off unless JEEVORA_MCP_ENABLED is set. Callers authenticate like any other API client, act with their own role, and
draw on the stricter AI request budget.
"""

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse

from jeevora.api.deps import Svc, _require, _spend, get_runtime
from jeevora.application.tools import default_registry
from jeevora.domain.actor import Actor
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.runtime import Runtime

router = APIRouter(tags=["mcp"])
REGISTRY = default_registry()

PROTOCOL_VERSION = "2025-06-18"
_McpCaller = Annotated[Actor, Depends(_require(Permission.READ_CASES), scope="function")]


def _result(request_id: Any, result: dict[str, Any]) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


def _error(request_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


@router.post("/mcp", include_in_schema=False)
async def mcp(request: Request, svc: Svc, actor: _McpCaller, rt: Annotated[Runtime, Depends(get_runtime)]) -> Response:
    if not rt.settings.mcp_enabled:
        raise ApiError.not_found("Endpoint")
    try:
        message = await request.json()
    except ValueError:
        return _error(None, -32700, "Parse error")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(None, -32600, "Invalid request")
    request_id, method = message.get("id"), message["method"]
    params: dict[str, Any] = message["params"] if isinstance(message.get("params"), dict) else {}

    if request_id is None:  # a notification such as notifications/initialized: no reply
        return Response(status_code=202)
    if method == "initialize":
        return _result(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "jeevora", "version": "0.2.0"},
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        tools = [
            {"name": t.name, "description": t.description, "inputSchema": t.input_schema()}
            for t in REGISTRY.visible_to(actor)
        ]
        return _result(request_id, {"tools": tools})
    if method == "tools/call":
        _spend(rt, "ai", f"{actor.org_id}:{actor.id}")
        name, arguments = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _error(request_id, -32602, "name and arguments are required")
        try:
            output = REGISTRY.call(svc, actor, name, arguments)
        except ApiError as e:
            if e.status == 403:
                svc.audit.record_standalone(None, actor.id, "TOOL_DENIED", name)
            return _result(
                request_id, {"isError": True, "content": [{"type": "text", "text": f"{e.code}: {e.message}"}]}
            )
        return _result(request_id, {"content": [{"type": "text", "text": json.dumps(output)}], "isError": False})
    return _error(request_id, -32601, "Method not found")
