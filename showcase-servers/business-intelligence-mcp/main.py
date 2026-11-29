import os
import sys
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
from mcp_tools import handle_nl_query
from showcase_servers.common.security_baseline import apply_security_baseline

PORT = int(os.getenv("PORT", "8101"))

app = FastAPI(title="Business Intelligence MCP")

COMMON_PATH = Path(__file__).resolve().parent / "showcase_servers" / "common"
if not COMMON_PATH.exists():
    COMMON_PATH = Path(__file__).resolve().parents[1] / "common"
if str(COMMON_PATH) not in sys.path:
    sys.path.insert(0, str(COMMON_PATH))

from security import (
    configure_cors,
    configure_observability,
    enforce_rate_limit,
    initialize_rate_limit_store,
    verify_api_key,
)
from mcp_auth import protect_mcp

configure_cors(app)
configure_observability(app)
initialize_rate_limit_store(app)

from mcp_transport import mcp
mcp.settings.streamable_http_path = "/"
mcp_app = mcp.streamable_http_app()
protect_mcp(app, verify_api_key, tool_roles={"nl_query": "read"})
app.mount("/mcp", mcp_app)
from fastapi.staticfiles import StaticFiles
_well_known_dir = Path(__file__).resolve().parent / "well-known"
if _well_known_dir.is_dir():
    app.mount("/.well-known", StaticFiles(directory=str(_well_known_dir)), name="well-known")


@app.on_event("startup")
async def startup_mcp_app():
    app.state._mcp_session_context = mcp.session_manager.run()
    await app.state._mcp_session_context.__aenter__()


@app.on_event("shutdown")
async def shutdown_mcp_app():
    context_manager = getattr(app.state, "_mcp_session_context", None)
    if context_manager is not None:
        await context_manager.__aexit__(None, None, None)

class NLQueryRequest(BaseModel):
    query: str
    schema_hint: Optional[str] = None

@app.get("/health")
def health():
    return {"status": "ok", "mcp_endpoint": f"http://localhost:{PORT}/mcp"}

@app.post("/nl-query")
def nl_query(
    req: NLQueryRequest,
    _auth: None = Depends(verify_api_key),
    _rate_limit: None = Depends(enforce_rate_limit),
):
    try:
        result = handle_nl_query(req)
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
