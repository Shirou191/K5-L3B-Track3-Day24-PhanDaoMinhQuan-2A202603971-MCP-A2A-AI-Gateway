"""Minimal MCP Apps *host* for demoing the case-review UI in a browser.

It plays the role a chat app or IDE plays: it connects to the case-review MCP server (in-process
``mcp.Client``), renders the tool's ``ui://`` resource in a sandboxed iframe and answers the
view's JSON-RPC (``ui/initialize``, ``tools/call``, ``ui/notifications/size-changed``) over
``postMessage``. The browser page talks to this process through ``POST /rpc``.

Run:  python -m advanced.case_review.dev_host [--root .] [--port 8003]  →  http://127.0.0.1:8003/
"""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from .server import build_server

HOST_HTML = Path(__file__).with_name("host.html")
# The host decides what each side may call: the page (model side) never calls flag_case
# directly, only the view inside the iframe may (visibility=["app"]).
ALLOWED = {"tools/list", "tools/call", "resources/read"}


def _dump(model: Any) -> Any:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


def build_app(root: Path) -> Starlette:
    state: dict[str, Any] = {}

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with Client(build_server(root)) as client:
            state["client"] = client
            yield

    async def index(_: Request) -> FileResponse:
        return FileResponse(HOST_HTML, media_type="text/html")

    async def rpc(request: Request) -> JSONResponse:
        body = await request.json()
        method, params = body.get("method"), body.get("params") or {}
        if method not in ALLOWED:
            return JSONResponse({"error": {"code": -32601, "message": f"{method} not allowed"}})
        client: Client = state["client"]
        if method == "tools/list":
            result = await client.list_tools()
        elif method == "resources/read":
            result = await client.read_resource(params["uri"])
        else:
            result = await client.call_tool(params["name"], params.get("arguments") or {})
        return JSONResponse({"result": _dump(result)})

    return Starlette(routes=[Route("/", index), Route("/rpc", rpc, methods=["POST"])],
                     lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(description="MCP Apps dev host for case-review")
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8003)
    args = parser.parse_args()
    import uvicorn

    print(f"case-review dev host: http://{args.host}:{args.port}/")
    uvicorn.run(build_app(Path(args.root)), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
