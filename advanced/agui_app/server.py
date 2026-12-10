"""AG-UI web app: POST /agent (RunAgentInput → SSE), GET / (two-pane UI), GET /api/cases.

Needs `day24 mock-server` running (same .env as `day24 run`).
Run:  python -m advanced.agui_app.server [--root .] [--port 8010]  →  http://127.0.0.1:8010/
"""

from __future__ import annotations

import argparse
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .runner import AgentService

INDEX = Path(__file__).with_name("static") / "index.html"
DEMO_TRACE = Path("traces") / "agui-trace.jsonl"  # never mixed into traces/trace.jsonl


def build_app(service: AgentService, case_ids: list[str]) -> Starlette:
    async def index(_: Request) -> FileResponse:
        return FileResponse(INDEX, media_type="text/html")

    async def cases(_: Request) -> JSONResponse:
        return JSONResponse({"cases": case_ids})

    async def agent(request: Request) -> StreamingResponse:
        run_input = RunAgentInput.model_validate(await request.json())
        encoder = EventEncoder(accept=request.headers.get("accept"))

        async def stream() -> AsyncIterator[str]:
            async for event in service.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/api/cases", cases),
                             Route("/agent", agent, methods=["POST"])])


def build_default(root: Path) -> Starlette:
    root = root.resolve()
    settings = Settings.load(root)
    contracts = Contracts(root / "contracts" / "schemas")
    case_set = load_case_set(root)

    @contextlib.asynccontextmanager
    async def source() -> AsyncIterator[object]:
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as gateway:
            yield gateway

    service = AgentService(load_case=case_set.cases.get, source_factory=source,  # type: ignore[arg-type]
                           trace_writer=TraceWriter(root / DEMO_TRACE, contracts),
                           solver=solve_case)
    return build_app(service, list(case_set.case_ids))


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI investigation timeline + chat")
    parser.add_argument("--root", default=".")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    import uvicorn

    print(f"AG-UI app: http://{args.host}:{args.port}/")
    uvicorn.run(build_default(Path(args.root)), host=args.host, port=args.port,
                log_level="warning")


if __name__ == "__main__":
    main()
