"""Apply the REST API-key policy to mounted MCP transports.

FastAPI dependencies on parent routes do not protect a mounted ASGI app.
"""

import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse


def _mcp_call_role(message, tool_roles):
    """Return read/write, or None for a call whose tool is not approved."""
    if isinstance(message, list):
        roles = [_mcp_call_role(item, tool_roles) for item in message]
        if any(role is None for role in roles):
            return None
        return "write" if "write" in roles else "read"
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return "read"
    params = message.get("params")
    name = params.get("name") if isinstance(params, dict) else None
    if tool_roles is not None:
        role = tool_roles.get(name)
        return role if role in {"read", "write"} else None
    return "write"


def protect_mcp(app: FastAPI, verify_api_key, verify_write_api_key=None, tool_roles=None) -> None:
    @app.middleware("http")
    async def authenticate_mcp(request: Request, call_next):
        if request.url.path == "/mcp" or request.url.path.startswith("/mcp/"):
            key = request.headers.get("X-API-Key")
            if not key:
                scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
                if scheme.lower() == "bearer":
                    key = bearer.strip()
            verifier = verify_api_key
            if request.method == "POST":
                body = await request.body()
                try:
                    message = json.loads(body) if body else {}
                except (ValueError, UnicodeDecodeError):
                    message = {}
                role = _mcp_call_role(message, tool_roles)
                if role is None:
                    return JSONResponse({"detail": "Unclassified MCP tool"}, status_code=403)
                if role == "write":
                    if verify_write_api_key is None:
                        return JSONResponse({"detail": "Write credentials are not configured"}, status_code=401)
                    verifier = verify_write_api_key

                sent = False
                async def receive():
                    nonlocal sent
                    if sent:
                        return {"type": "http.disconnect"}
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                request._receive = receive
            try:
                verifier(request, key)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return await call_next(request)
