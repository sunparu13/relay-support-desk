import base64
import os
import secrets

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse



# Only these immutable replay files are public. No desk API or live model access.
REPLAY = {"/demo": "repair.html", "/demo/repair.css": "repair.css", "/demo/repair.js": "repair.js",
          "/demo/repair.json": "repair.json", "/demo/compare": "index.html", "/demo/style.css": "style.css",
          "/demo/app.js": "app.js", "/demo/runs.json": "runs.json"}


class DemoAccess(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.method == "GET" and request.scope["path"] in REPLAY:
            return await call_next(request)
        password = os.getenv("DESK_PASSWORD")
        if not password or not os.getenv("DATABASE_URL", "").startswith(("postgres://", "postgresql://")):
            return JSONResponse({"error": "Hosted desk is not configured"}, status_code=503)
        token = base64.b64encode(f"reviewer:{password}".encode()).decode()
        if not secrets.compare_digest(request.headers.get("authorization", "").encode(), f"Basic {token}".encode()):
            return JSONResponse({"error": "Sign in to the demo"}, status_code=401,
                                headers={"WWW-Authenticate": 'Basic realm="Relay"'})
        if request.method == "POST" and request.headers.get("sec-fetch-site") == "cross-site":
            return JSONResponse({"error": "Cross-site write blocked"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        return response
