"""Authenticate and role-check the mounted MCP transport with bounded bodies."""
import json

from fastapi import FastAPI, HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

MAX_MCP_BODY_BYTES = 1_048_576
MAX_MCP_BODY_EVENTS = 1024


def _request_key(scope) -> str | None:
    headers = {name.lower(): value for name, value in scope.get("headers", [])}
    key = headers.get(b"x-api-key", b"").decode("latin-1").strip()
    if key:
        return key
    scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _mcp_call_role(message, tool_roles):
    """Return read/write, or None for a call whose tool is not approved."""
    if isinstance(message, list):
        roles = [_mcp_call_role(item, tool_roles) for item in message]
        if not roles:
            return "read"
        if any(role is None for role in roles):
            return None
        return roles[0] if len(set(roles)) == 1 else None
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return "read"
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if tool_roles is None:
        return None
    role = tool_roles.get(name)
    return role if role in {"read", "write"} else None


def _denial(status_code: int, detail: str):
    return JSONResponse({"detail": detail}, status_code=status_code)


def protect_mcp(app: FastAPI, verify_api_key, verify_write_api_key=None, tool_roles=None) -> None:
    """Protect mounted MCP routes; auth precedes bounded body inspection.

    Existing `API_KEY`/`API_KEYS` callers remain compatible at the receiver.
    Role aliases are additive: read keys can call only classified read tools,
    while write keys can call classified read and write tools.
    """
    class MCPAuthASGIMiddleware:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            path = scope.get("path", "")
            if scope.get("type") != "http" or not (path == "/mcp" or path.startswith("/mcp/")):
                await self.inner(scope, receive, send)
                return

            key = _request_key(scope)
            request = Request(scope)
            try:
                # This accepts any active read-capable key, including write and
                # legacy aliases, before a single request-body byte is consumed.
                verify_api_key(request, key)
            except HTTPException as exc:
                await _denial(exc.status_code, str(exc.detail))(scope, receive, send)
                return

            if scope.get("method", "").upper() != "POST":
                await self.inner(scope, receive, send)
                return

            body_buffer = bytearray()
            byte_count = 0
            event_count = 0
            while True:
                message = await receive()
                if message.get("type") == "http.disconnect":
                    return
                event_count += 1
                if event_count > MAX_MCP_BODY_EVENTS:
                    await _denial(413, "MCP request body has too many chunks")(scope, receive, send)
                    return
                if message.get("type") != "http.request":
                    continue
                chunk = message.get("body", b"")
                byte_count += len(chunk)
                if byte_count > MAX_MCP_BODY_BYTES:
                    await _denial(413, "MCP request body too large")(scope, receive, send)
                    return
                body_buffer.extend(chunk)
                if not message.get("more_body", False):
                    break

            try:
                parsed = json.loads(body_buffer) if byte_count else {}
            except (ValueError, UnicodeDecodeError):
                parsed = {}
            role = _mcp_call_role(parsed, tool_roles)
            if role is None:
                await _denial(403, "Unclassified MCP tool")(scope, receive, send)
                return
            if role == "write":
                if verify_write_api_key is None:
                    await _denial(401, "Write credentials are not configured")(scope, receive, send)
                    return
                try:
                    verify_write_api_key(request, key)
                except HTTPException as exc:
                    await _denial(exc.status_code, str(exc.detail))(scope, receive, send)
                    return

            # Replay the already bounded body as one ASGI event. No private
            # Request receive hook or unbounded collection of tiny chunks.
            replayed = False
            replay_body = bytes(body_buffer)
            async def replay_receive():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": replay_body, "more_body": False}
                return await receive()

            await self.inner(scope, replay_receive, send)

    app.add_middleware(MCPAuthASGIMiddleware)
