"""Local support console. Run with uvicorn app:app --host 127.0.0.1."""
import os
from threading import Lock
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from demo_access import DemoAccess, REPLAY
from monitoring import prometheus, snapshot
from support_tools import SERVICES
from ticket_data import QUEUES
from ticket_service import Conflict, Preview, Review, TicketInput, load_service

WEB = Path(__file__).parent / "web"


async def replay(request: Request):
    path = Path(__file__).parent / "showcase" / REPLAY[request.scope["path"]]
    return FileResponse(path, headers={"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
                                       "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


async def repair_page(request: Request):
    return FileResponse(WEB.parent / "showcase" / "repair.html",
                        headers={"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"})


async def repair(request: Request):
    from chat_model import ChatModel, gemini_settings
    from export_repair import resolve

    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "Use JSON"}, status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 400000:
            return JSONResponse({"error": "Use a smaller CSV."}, status_code=413)
        body.extend(chunk)
    try:
        import json
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError()
        text, task = data["csv"], data["request"]
        if not isinstance(text, str) or not isinstance(task, str) or not text.strip() or not 1 <= len(task.strip()) <= 2000:
            raise ValueError()
        if "\ufffd" in text or "\n" not in text or len(text.partition("\n")[0]) > 2600:
            raise ValueError()
    except (ValueError, KeyError, RecursionError):
        return JSONResponse({"error": "Provide a UTF-8 CSV with headers and a short request."}, status_code=422)
    try:
        model = ChatModel(gemini=gemini_settings(request.app.state.hosted))
    except ValueError:
        return JSONResponse({"error": "Configure a server-side chat model for live repair."}, status_code=503)
    try:
        result = await run_in_threadpool(resolve, text, task, model)
    except Exception:
        return JSONResponse({"error": "Could not verify a workbook. Check the file or retry."}, status_code=502)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


async def index(request: Request):
    return FileResponse(WEB / "index.html")


async def tickets(request: Request):
    service = await run_in_threadpool(request.app.state.get_service)
    items = await run_in_threadpool(service.store.list_tickets)
    mode = "TF-IDF baseline" if service.agent.classifier else "Rule baseline"
    return JSONResponse({"tickets": items, "queues": QUEUES, "services": SERVICES, "mode": mode,
                         "agent_available": service.planner_agent is not None,
                         "grafana_configured": bool(service.agent.grafana)},
                        headers={"Cache-Control": "no-store"})


async def metrics(request: Request):
    service = await run_in_threadpool(request.app.state.get_service)
    data = await run_in_threadpool(snapshot, service.store)
    return Response(prometheus(data), media_type="text/plain; version=0.0.4; charset=utf-8",
                    headers={"Cache-Control": "no-store"})


async def check_grafana(request: Request):
    service = await run_in_threadpool(request.app.state.get_service)
    name = request.query_params.get("service")
    if name not in SERVICES:
        return JSONResponse({"error": "Select a service"}, status_code=422)
    if not service.agent.grafana:
        return JSONResponse({"error": "Grafana MCP is not configured"}, status_code=503)
    result = await run_in_threadpool(service.agent.grafana.backlog, name)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def monitor(request: Request):
    service = await run_in_threadpool(request.app.state.get_service)
    data = await run_in_threadpool(snapshot, service.store)
    data["grafana_configured"] = bool(service.agent.grafana)
    data["services"] = SERVICES
    data["dashboard"] = os.getenv("GRAFANA_DASHBOARD_URL", "")
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def write(request: Request):
    service = await run_in_threadpool(request.app.state.get_service)
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        return JSONResponse({"error": "Use application/json"}, status_code=415)
    try:
        data = await request.json()
        if request.url.path.endswith("/preview"):
            preview = Preview.model_validate(data)
            result = await run_in_threadpool(service.preview, request.path_params["ticket_id"], preview)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        if "ticket_id" in request.path_params:
            review = Review.model_validate(data)
            ticket = await run_in_threadpool(service.review, request.path_params["ticket_id"], review)
        else:
            key = request.headers.get("Idempotency-Key")
            ticket_id = UUID(key).hex if key else None
            ticket = await run_in_threadpool(service.create, TicketInput.model_validate(data), ticket_id)
        return JSONResponse(ticket)
    except Conflict as error:
        return JSONResponse({"error": str(error)}, status_code=409)
    except KeyError:
        return JSONResponse({"error": "Ticket not found"}, status_code=404)
    except ValidationError as error:
        return JSONResponse({"error": error.errors()[0]["msg"]}, status_code=422)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=422)


def create_app(service=None, hosted=False):
    # Some ASGI hosts don't run lifespan hooks. Initialize once on the first API call.
    lock = Lock()

    def get_service():
        nonlocal service
        with lock:
            if service is None:
                service = load_service(hosted=hosted)
        return service

    routes = [
        Route("/", index),
        Route("/api/tickets", tickets),
        Route("/metrics", metrics),
        Route("/api/monitor", monitor),
        Route("/api/monitor/grafana", check_grafana),
        Route("/api/tickets", write, methods=["POST"]),
        Route("/api/tickets/{ticket_id}/preview", write, methods=["POST"]),
        Route("/api/tickets/{ticket_id}/review", write, methods=["POST"]),
        Mount("/assets", app=StaticFiles(directory=WEB)),
    ]
    try:
        from fastapi import FastAPI
    except ModuleNotFoundError as error:
        if error.name != "fastapi":
            raise
        app = Starlette(routes=routes)
    else:
        app = FastAPI(title="Relay Support")
        app.add_api_route("/", index, include_in_schema=False)
        app.add_api_route("/api/tickets", tickets, methods=["GET"])
        app.add_api_route("/metrics", metrics, methods=["GET"])
        app.add_api_route("/api/monitor", monitor, methods=["GET"])
        app.add_api_route("/api/monitor/grafana", check_grafana, methods=["GET"])
        app.add_api_route("/api/tickets", write, methods=["POST"], name="create_ticket")
        app.add_api_route("/api/tickets/{ticket_id}/preview", write, methods=["POST"], name="preview_ticket")
        app.add_api_route("/api/tickets/{ticket_id}/review", write, methods=["POST"], name="review_ticket")
        app.mount("/assets", StaticFiles(directory=WEB))
    app.state.hosted = hosted
    app.add_route("/repair", repair_page, methods=["GET"])
    app.add_route("/api/repair", repair, methods=["POST"])
    for path in REPLAY:
        app.add_route(path, replay, methods=["GET"])
    app.state.get_service = get_service
    if hosted:
        app.add_middleware(DemoAccess)
    return app


app = create_app(hosted=os.getenv("VERCEL") == "1")
