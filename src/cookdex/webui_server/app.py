from __future__ import annotations

import asyncio
import os
import hashlib
import logging
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware

logger = logging.getLogger(__name__)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from .. import mealie_slots
from ..config import REPO_ROOT
from . import responsible_use
from .automations import migrate as migrate_automations
from .deps import Services, build_runtime_env, require_services
from .routers import auth, automations, deleted, discover, library, meta, organize, provider, runs, schedules, settings_api, users
from .runner import RunQueueManager
from .scheduler import SchedulerService
from .security import SecretCipher, hash_password
from .setup_code import SetupCode
from .settings import WebUISettings, load_webui_settings
from .settings_migration import import_environment_settings, import_retired_mealie_env, retired_mealie_hint
from .state import StateStore
from .tasks import RETIRED_TASKS, TaskRegistry


_CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class CSRFMiddleware(BaseHTTPMiddleware):
    """Require X-Requested-With header on state-changing API requests."""

    async def dispatch(self, request: Request, call_next):
        if request.method not in _CSRF_SAFE_METHODS and "/api/" in request.url.path:
            if request.headers.get("x-requested-with") != "XMLHttpRequest":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF validation failed"},
                )
        return await call_next(request)


# The largest body an API request may send. The biggest real one is a
# taxonomy import: names only, so even a 10,000-tag library is well under 1 MB.
MAX_API_BODY_BYTES = 2 * 1024 * 1024


class BodySizeLimitMiddleware:
    """Answer 413 to an API request whose body is over MAX_API_BODY_BYTES,
    whether it says so in Content-Length or only streams that much."""

    def __init__(self, app, max_bytes: int = MAX_API_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    @staticmethod
    async def _reject(scope, receive, send) -> None:
        await JSONResponse(status_code=413, content={"detail": "Request body too large."})(scope, receive, send)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or "/api/" not in scope.get("path", ""):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length", b"")
        # Content-Length is trusted only on its own: with Transfer-Encoding
        # as well, the server delivers the chunked body, whatever it says.
        if declared.isdigit() and b"transfer-encoding" not in headers:
            if int(declared) > self.max_bytes:
                await self._reject(scope, receive, send)
            else:
                # The server delivers no more than Content-Length says.
                await self.app(scope, receive, send)
            return

        received = 0
        rejected = False
        started = False

        async def limited_receive():
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes and not started:
                    rejected = True
                    await self._reject(scope, receive, send)
                    # The app sees the client leave and stops reading.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal started
            if rejected:
                return  # 413 already sent
            started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not rejected:
                raise


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses."""

    def __init__(self, app, *, hsts: bool = False) -> None:
        super().__init__(app)
        self.hsts = hsts

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        if self.hsts:
            # Only over TLS: telling a plain-http install to insist on https
            # would lock people out of it.
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'"
        )
        return response


class ETagMiddleware(BaseHTTPMiddleware):
    """Add ETag headers to GET JSON API responses; return 304 when unchanged."""

    async def dispatch(self, request: Request, call_next):
        if request.method != "GET" or "/api/" not in request.url.path:
            return await call_next(request)

        response = await call_next(request)
        if response.status_code != 200:
            return response

        content_type = response.headers.get("content-type", "")
        if "application/json" not in content_type:
            return response

        # Read streamed body
        body_chunks: list[bytes] = []
        async for chunk in response.body_iterator:
            body_chunks.append(chunk if isinstance(chunk, bytes) else chunk.encode("utf-8"))
        body = b"".join(body_chunks)

        # Content addressing only — not a security digest.
        etag = '"' + hashlib.md5(body, usedforsecurity=False).hexdigest() + '"'
        # API responses are per-session; keep them out of shared caches.
        cache_control = "private, no-cache"
        if_none_match = request.headers.get("if-none-match", "")
        if if_none_match == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})

        return Response(
            content=body,
            status_code=response.status_code,
            headers={**dict(response.headers), "ETag": etag, "Cache-Control": cache_control},
            media_type=response.media_type,
        )


def _select_ui_root(settings: WebUISettings) -> Path:
    if (settings.web_dist_dir / "index.html").exists():
        return settings.web_dist_dir
    return settings.static_dir


def _resolve_ui_file(ui_root: Path, relative: str) -> Path | None:
    target = (ui_root / relative).resolve()
    try:
        target.relative_to(ui_root.resolve())
    except ValueError:
        return None
    if target.is_file():
        return target
    return None


def _asset_file_response(resolved: Path, relative: str) -> FileResponse:
    """Serve a UI file, marking content-hashed bundles as immutable.

    Vite emits build assets with a content hash in the filename, so a given
    URL's bytes never change and the browser can skip revalidating it.
    Everything else (index.html, favicon) must stay revalidated.
    """
    headers = None
    if relative.startswith("assets/"):
        headers = {"Cache-Control": "public, max-age=31536000, immutable"}
    return FileResponse(resolved, headers=headers)


def _render_index(ui_root: Path, base_path: str) -> str:
    index_path = ui_root / "index.html"
    if not index_path.exists():
        return "<html><body><h1>Organizer UI build missing.</h1></body></html>"
    html = index_path.read_text(encoding="utf-8")
    if "__BASE_PATH__" in html:
        return html.replace("__BASE_PATH__", base_path)
    if "<base " not in html and "<head>" in html:
        html = html.replace("<head>", f"<head>\n    <base href=\"{base_path}/\" />", 1)
    return html


def _request_limit_setting(state: StateStore, ttl_seconds: float = 15.0):
    """The saved "Requests to Mealie at once" setting, read at most every *ttl_seconds*."""
    cached: dict = {"at": None, "value": ""}

    def read() -> str:
        now = time.monotonic()
        # monotonic() counts from boot, so "never read" can't be 0.0: on a host
        # up for less than ttl_seconds the first read would be skipped.
        if cached["at"] is None or now - cached["at"] >= ttl_seconds:
            try:
                value = state.list_settings().get(mealie_slots.LIMIT_ENV)
            except Exception:
                value = None
            cached["value"] = str(value if value not in (None, "") else os.environ.get(mealie_slots.LIMIT_ENV, ""))
            cached["at"] = now
        return cached["value"]

    return read


def create_app() -> FastAPI:
    settings = load_webui_settings()
    state = StateStore(settings.state_db_path)
    registry = TaskRegistry()
    state.initialize(registry.task_ids)
    state.recover_interrupted_runs()

    # Organize replaced the Taxonomy Editor and its managed copy. Keep what
    # the copy held as an importable file, then stop the tasks that used it.
    exported = state.retire_managed_taxonomy(REPO_ROOT / "reports")
    if exported:
        print(f"[webui] retired the managed taxonomy copy; saved it to {exported}", flush=True)
    turned_off = state.retire_schedules(RETIRED_TASKS)
    if turned_off:
        print(f"[webui] turned off {turned_off} schedule(s) for retired tasks", flush=True)

    cipher = SecretCipher(settings.fernet_key)
    # Signs Discover's terms acceptance, so an edited record doesn't count.
    responsible_use.configure(settings.fernet_key)

    moved = import_environment_settings(state, cipher, can_store_secrets=not settings.weak_master_key)
    if moved and (moved["imported"] or moved["folded_db"]):
        print(
            f"[webui] moved {len(moved['imported'])} setting(s) from the container environment into Settings"
            + ("; combined the database fields into one connection string" if moved["folded_db"] else ""),
            flush=True,
        )
    renamed = import_retired_mealie_env(state, cipher, can_store_secrets=not settings.weak_master_key)
    if renamed and renamed["imported"]:
        print(f"[webui] saved {' and '.join(renamed['imported'])} in Settings from the old variable names", flush=True)

    if not state.has_users():
        if settings.bootstrap_password:
            state.upsert_user(settings.bootstrap_user, hash_password(settings.bootstrap_password), role="owner")
            print(f"[webui] bootstrapped login user '{settings.bootstrap_user}'", flush=True)

    setup_code: SetupCode | None = None
    if not state.has_users():
        setup_code = SetupCode()
        setup_code.announce(force=True)

    runner = RunQueueManager(
        state=state,
        registry=registry,
        environment_provider=lambda: build_runtime_env(state, cipher),
        logs_dir=settings.logs_dir,
        max_log_files=settings.max_log_files,
    )
    # The web UI's own Mealie reads share the jobs' cap (see mealie_slots).
    mealie_slots.use_for_web_ui(runner.slots_dir, _request_limit_setting(state))
    scheduler = SchedulerService(
        state=state,
        runner=runner,
        registry=registry,
        sqlite_path=str(settings.state_db_path),
    )
    moved_schedules = migrate_automations(state, scheduler, registry)
    if moved_schedules and moved_schedules["converted"]:
        print(f"[webui] turned {moved_schedules['converted']} schedule(s) into automations", flush=True)
    ui_root = _select_ui_root(settings)

    from .update_check import UpdateChecker

    def updates_enabled():
        stored = state.list_settings().get("UPDATE_CHECK_ENABLED")
        value = stored if stored is not None else os.environ.get("UPDATE_CHECK_ENABLED", "true")
        return str(value).strip().lower() in {"true", "1", "yes", "on"}

    update_checker = UpdateChecker(updates_enabled)
    services = Services(
        settings=settings,
        state=state,
        registry=registry,
        runner=runner,
        scheduler=scheduler,
        cipher=cipher,
        ui_root=ui_root,
        update_checker=update_checker,
        setup_code=setup_code,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Suppress ConnectionResetError spam on Windows. The ProactorEventLoop
        # tries socket.shutdown() on already-closed connections, flooding the
        # terminal and sometimes locking it up.
        if sys.platform == "win32":
            loop = asyncio.get_running_loop()
            _default = loop.default_exception_handler

            def _handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
                if isinstance(context.get("exception"), ConnectionResetError):
                    return
                _default(context)

            loop.set_exception_handler(_handler)

        app.state.services = services
        update_task = asyncio.create_task(update_checker.run())
        services.runner.start()
        services.scheduler.start()
        scheme = "https" if settings.ssl_enabled else "http"
        addr = f"{scheme}://{settings.bind_host}:{settings.bind_port}{settings.base_path}"
        print(f"[start] webui-server listening on {addr}", flush=True)
        logger.info("webui-server started — %s", addr)
        retired = retired_mealie_hint(state)
        if retired:
            # Like the banner above: the console gets the print, server.log the record.
            print(f"[warn] {retired}", flush=True)
            logger.info(retired)
        try:
            yield
        finally:
            logger.info("webui-server shutting down")
            update_task.cancel()
            try:
                await update_task
            except asyncio.CancelledError:
                pass
            services.scheduler.shutdown()
            services.runner.stop()
            services.state.close()

    app = FastAPI(title="CookDex Web UI", version="1.0", lifespan=lifespan)
    # Starlette applies middleware outermost-last, so the request order is
    # BodySizeLimit -> GZip -> CSRF -> SecurityHeaders -> ETag -> route. GZip
    # has to stay outside ETag so ETag still hashes the uncompressed body.
    app.add_middleware(ETagMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.ssl_enabled)
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(BodySizeLimitMiddleware)
    api_prefix = f"{settings.base_path}/api/v1"

    # --- Include routers ---
    app.include_router(auth.router, prefix=api_prefix)
    app.include_router(users.router, prefix=api_prefix)
    app.include_router(runs.router, prefix=api_prefix)
    app.include_router(schedules.router, prefix=api_prefix)
    app.include_router(settings_api.router, prefix=api_prefix)
    app.include_router(meta.router, prefix=api_prefix)
    app.include_router(library.router, prefix=api_prefix)
    app.include_router(deleted.router, prefix=api_prefix)
    app.include_router(organize.router, prefix=api_prefix)
    app.include_router(discover.router, prefix=api_prefix)
    app.include_router(automations.router, prefix=api_prefix)
    app.include_router(provider.router, prefix=api_prefix)

    # --- Static / UI routes (not under api_prefix) ---

    @app.get("/")
    async def root_redirect() -> Response:
        return RedirectResponse(url=settings.base_path, status_code=307)

    @app.get("/favicon.ico")
    async def root_favicon(svc: Services = Depends(require_services)) -> Response:
        resolved = _resolve_ui_file(svc.ui_root, "favicon.ico")
        if resolved is None:
            raise HTTPException(status_code=404, detail="Favicon not found.")
        return FileResponse(resolved)

    @app.get(settings.base_path)
    async def organizer_shell() -> HTMLResponse:
        return HTMLResponse(_render_index(services.ui_root, settings.base_path))

    @app.get(f"{settings.base_path}/login")
    async def organizer_login_shell() -> HTMLResponse:
        return HTMLResponse(_render_index(services.ui_root, settings.base_path))

    @app.get(f"{settings.base_path}/{{rest:path}}")
    async def organizer_assets(rest: str) -> Response:
        if rest.startswith("api/"):
            raise HTTPException(status_code=404, detail="Unknown API route.")
        if rest:
            resolved = _resolve_ui_file(services.ui_root, rest)
            if resolved is not None:
                return _asset_file_response(resolved, rest)
        return HTMLResponse(_render_index(services.ui_root, settings.base_path))

    @app.exception_handler(RequestValidationError)
    async def invalid_request_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's own answer repeats what was sent, which can be a password.
        detail = [{key: error[key] for key in ("type", "loc", "msg")} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        # Anything a route didn't handle: log it in full, answer without
        # internals (no stack traces or paths in the response).
        logger.exception("Unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "Something went wrong on the server. The server log has the details."},
        )

    return app
