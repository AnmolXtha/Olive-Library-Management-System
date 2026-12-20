import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from api.library_api import router as library_router
from database import get_connection, initialize_database
from email_service import dispatch_email_outbox, generate_due_notifications

logger = logging.getLogger(__name__)

initialize_database()

if os.getenv("APP_ENV", "development").strip().lower() == "production":
    if os.getenv("COOKIE_SECURE", "true").strip().lower() != "true":
        raise RuntimeError("COOKIE_SECURE=true is required in production")
    public_url = os.getenv("APP_BASE_URL", "").strip()
    if not public_url.startswith("https://"):
        raise RuntimeError("APP_BASE_URL must be an HTTPS URL in production")
    with get_connection() as connection:
        bootstrap = connection.execute(
            "SELECT value FROM security_settings WHERE name='admin_bootstrap_completed'"
        ).fetchone()
    if not bootstrap:
        raise RuntimeError(
            "Configure LIBRARY_ADMIN_PASSWORD and restart to provision the administrator account"
        )


async def notification_worker():
    while True:
        try:
            await asyncio.to_thread(generate_due_notifications)
            await asyncio.to_thread(dispatch_email_outbox)
        except Exception:
            logger.exception("Notification worker cycle failed")
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app):
    task = asyncio.create_task(notification_worker())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(
    title="Library API",
    version="1.0.0",
    description="API for managing books and checkouts",
    lifespan=lifespan,
    docs_url=None,
)

app.include_router(library_router)

WEB_DIR = Path(__file__).parent / "web"
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if (
        request.method == "POST"
        and request.url.path.startswith("/api/books/")
        and request.url.path.endswith("/cover")
    ):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                body_size = int(content_length)
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "Invalid content length"})
            if body_size > 5 * 1024 * 1024 + 64 * 1024:
                return JSONResponse(status_code=413, content={"detail": "Cover upload is too large"})

    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if origin:
            configured_origin = os.getenv("APP_BASE_URL", "").strip()
            expected = urlsplit(configured_origin or str(request.base_url))
            actual = urlsplit(origin)
            if (actual.scheme, actual.netloc.lower()) != (
                expected.scheme, expected.netloc.lower()
            ):
                return JSONResponse(
                    status_code=403, content={"detail": "Cross-origin request rejected"}
                )
            cookie_token = request.cookies.get("library_csrf", "")
            header_token = request.headers.get("x-csrf-token", "")
            if (
                not cookie_token
                or not header_token
                or not secrets.compare_digest(cookie_token, header_token)
            ):
                return JSONResponse(
                    status_code=403, content={"detail": "CSRF token is missing or invalid"}
                )
        elif fetch_site and fetch_site not in {"same-origin", "none"}:
            return JSONResponse(
                status_code=403, content={"detail": "Cross-origin request rejected"}
            )
        elif (
            os.getenv("APP_ENV", "development").strip().lower() != "test"
            and request.cookies.get("library_session")
        ):
            cookie_token = request.cookies.get("library_csrf", "")
            header_token = request.headers.get("x-csrf-token", "")
            if (
                not cookie_token
                or not header_token
                or not secrets.compare_digest(cookie_token, header_token)
            ):
                return JSONResponse(
                    status_code=403, content={"detail": "CSRF token is missing or invalid"}
                )

    response = await call_next(request)
    if request.method in {"GET", "HEAD"} and not request.cookies.get("library_csrf"):
        secure = os.getenv("COOKIE_SECURE", "true").strip().lower() == "true"
        response.set_cookie(
            "library_csrf",
            secrets.token_urlsafe(32),
            httponly=False,
            secure=secure,
            samesite="strict",
            path="/",
            max_age=60 * 60 * 24,
        )
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    script_policy = "'self' https://cdn.jsdelivr.net https://unpkg.com"
    if request.url.path in {"/docs", "/redoc"}:
        script_policy += " 'unsafe-inline'"
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        f"script-src {script_policy}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: https:; "
        "connect-src 'self'; media-src 'self' blob:; worker-src 'self' blob:; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    if os.getenv("COOKIE_SECURE", "true").strip().lower() == "true":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


@app.get("/", include_in_schema=False)
def library_web_app():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/docs", include_in_schema=False)
def swagger_docs():
    response = get_swagger_ui_html(openapi_url=app.openapi_url, title=f"{app.title} - Swagger UI")
    html = response.body.decode("utf-8")
    interceptor = """requestInterceptor: (request) => {
      const entry = document.cookie.split('; ').find(item => item.startsWith('library_csrf='));
      const token = entry ? decodeURIComponent(entry.slice('library_csrf='.length)) : '';
      request.headers = request.headers || {};
      if (token && request.method && !['GET', 'HEAD', 'OPTIONS'].includes(request.method.toUpperCase())) {
        request.headers['X-CSRF-Token'] = token;
      }
      request.credentials = 'same-origin';
      return request;
    },"""
    marker = "const ui = SwaggerUIBundle({"
    if marker not in html:
        raise RuntimeError("Unable to configure CSRF support for Swagger UI")
    return HTMLResponse(html.replace(marker, f"{marker}{interceptor}", 1))


@app.get("/redoc", include_in_schema=False)
def redoc_docs():
    return get_redoc_html(openapi_url=app.openapi_url, title=f"{app.title} - ReDoc")
