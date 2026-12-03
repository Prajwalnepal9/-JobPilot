import logging, threading
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse
from . import worker
from .config import settings
from .db import engine, init_db
from .plans import QuotaError
from .routers import account, api, auth, billing, dashboard, public
from .web import LoginRequired, flash, redirect, render

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.validate()
    init_db()
    stop = threading.Event()
    if settings.EMBEDDED_WORKER:
        threading.Thread(target=worker.loop, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan, docs_url=None if settings.production else "/api/docs",
              redoc_url=None, openapi_url=None if settings.production else "/api/openapi.json")


@app.middleware("http")
async def guard(request: Request, call_next):
    length = request.headers.get("content-length", "0")
    if length.isdigit() and int(length) > settings.MAX_UPLOAD_BYTES + 200_000:
        return JSONResponse({"detail": "Request too large"}, status_code=413)
    response = await call_next(request)
    h = response.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if not request.url.path.startswith("/api/docs"):
        paddle = " https://*.paddle.com" if request.url.path == "/billing" else ""
        h["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'{paddle}; style-src 'self' 'unsafe-inline'{paddle}; "
            f"img-src 'self' data:{paddle}; connect-src 'self'{paddle}; frame-src 'self'{paddle}; "
            "base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
    if settings.production:
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not request.url.path.startswith("/static"):
        h["Cache-Control"] = "no-store"
    return response


app.add_middleware(SessionMiddleware, secret_key=settings.SECRET_KEY, session_cookie="jp_session",
                   same_site="lax", https_only=settings.production, max_age=60 * 60 * 24 * 14)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
for module in (public, auth, dashboard, account, billing, api):
    app.include_router(module.router)


@app.get("/health")
def health():
    with engine.connect() as c:
        c.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.exception_handler(LoginRequired)
async def needs_login(request: Request, _):
    return redirect("/login")


@app.exception_handler(QuotaError)
async def over_quota(request: Request, exc: QuotaError):
    flash(request, str(exc), "error")
    return redirect("/billing")


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith(("/api/", "/webhooks/")):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return render(request, "error.html", http_status=exc.status_code, code=exc.status_code, message=exc.detail)
