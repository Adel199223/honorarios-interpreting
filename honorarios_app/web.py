from __future__ import annotations

import argparse
import ipaddress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from scripts.generate_pdf import ROOT as PROJECT_ROOT

from .bootstrap_service import runtime_health_attestation
from .build_identity import compute_static_asset_version
from .camera_folder import (
    camera_folder_status,
    list_camera_files,
    read_camera_file,
    read_camera_thumbnail,
)
from .router import build_honorarios_api_router, redacted_public_gate
from .runtime import create_synthetic_runtime, runtime_path_overrides
from .services import (
    AppPaths,
    gmail_api_oauth_callback,
    google_photos_oauth_callback,
    recover_source_upload,
)


PACKAGE_DIR = Path(__file__).resolve().parent


def _browser_origin(value: str) -> tuple[str, str, int] | None:
    """Parse only an HTTP origin, never credentials, paths or header lists."""
    if (not value or any(delimiter in value for delimiter in ("?", "#", ","))
            or any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in value)):
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or parsed.netloc.endswith(":") or "\\" in parsed.netloc):
            return None
        host = parsed.hostname.lower()
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            pass
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        return (parsed.scheme, host, port) if port > 0 else None
    except ValueError:
        return None


def build_paths(**overrides: Any) -> AppPaths:
    values = {key: Path(value) for key, value in overrides.items() if value is not None}
    return AppPaths(**values)


def static_asset_version() -> str:
    return compute_static_asset_version(PACKAGE_DIR / "static")


def _oauth_result_html(*, title: str, heading: str, message: str) -> HTMLResponse:
    body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Honorários</title>
<style>body{{font:18px/1.6 system-ui,sans-serif;color:#19302d;background:#f4f6f3;margin:0;padding:8vh 24px}}
main{{max-width:620px;margin:auto;background:white;padding:36px;border-radius:18px;border:1px solid #d8e2db}}
h1{{font-size:28px;line-height:1.2}}a{{display:inline-block;margin-top:16px;padding:12px 20px;border-radius:8px;background:#18584c;color:white;text-decoration:none}}
p{{margin:20px 0}}</style></head><body><main><h1>{heading}</h1><p>{message}</p>
<a href="/">Return to Honorários</a><p>You may close this tab after returning to the app.</p></main></body></html>"""
    return HTMLResponse(body, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    })


def create_app(**path_overrides: Any) -> FastAPI:
    paths = build_paths(**path_overrides)
    app = FastAPI(
        title="Honorários Interpreting",
        version="0.1.0",
        description="Local-first app for interpretation honorários PDFs and Gmail draft payloads.",
    )
    app.state.paths = paths

    @app.middleware("http")
    async def require_local_browser_origin(request: Request, call_next):
        hosts = request.headers.getlist("host")
        target = _browser_origin(f"{request.scope.get('scheme', 'http')}://{hosts[0]}") if len(hosts) == 1 else None
        if target is None or target[1] not in {"localhost", "127.0.0.1", "::1"}:
            return JSONResponse(status_code=400, content={"detail": "This app accepts only a local loopback Host."})
        if request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path == "/api/camera/thumbnail":
            origins = request.headers.getlist("origin")
            if origins:
                if len(origins) != 1 or _browser_origin(origins[0]) != target:
                    return JSONResponse(status_code=403, content={"detail": "Open this action from the same local app address."})
            elif request.headers.get("sec-fetch-site", "").lower() == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "Cross-site requests cannot change local app data."})
        return await call_next(request)

    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    app.mount("/static", StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "index.html", {"asset_version": static_asset_version()})

    @app.get("/google-photos/connected", response_class=HTMLResponse)
    @app.get("/google-photos/connection-error", response_class=HTMLResponse)
    async def google_photos_connection_result(request: Request) -> HTMLResponse:
        connected = request.url.path == "/google-photos/connected"
        heading = "Google Photos connected" if connected else "Google Photos connection needs another try"
        message = (
            "Your Google Photos authorization is saved. Return to Honorários and choose a photo with Google Photos."
            if connected else
            "The connection could not be completed. Return to Honorários and select Connect Google Photos again. You can also upload an original photo from your computer."
        )
        return _oauth_result_html(title=heading, heading=heading, message=message)

    @app.get("/gmail/connected", response_class=HTMLResponse)
    @app.get("/gmail/connection-error", response_class=HTMLResponse)
    async def gmail_connection_result(request: Request) -> HTMLResponse:
        connected = request.url.path == "/gmail/connected"
        heading = "Gmail connected" if connected else "Gmail connection needs another try"
        message = (
            "Your draft-only Gmail authorization is saved. Return to Honorários to verify connection status or create reviewed drafts."
            if connected else
            "The Gmail connection could not be completed. Your existing connection and reviewed PDFs are unchanged. Return to Honorários and retry, or use Manual Draft Handoff."
        )
        return _oauth_result_html(title=heading, heading=heading, message=message)

    app.include_router(
        build_honorarios_api_router(
            paths,
            project_root=PROJECT_ROOT,
            static_dir=PACKAGE_DIR / "static",
        )
    )
    return app


app = create_app()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the local Honorários browser app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reload", action="store_true")
    parser.add_argument("--runtime-root", type=Path, help="Use config/data/output paths under this disposable runtime root.")
    parser.add_argument("--init-synthetic-runtime", action="store_true", help="Create synthetic local runtime files under --runtime-root before starting.")
    parser.add_argument("--seed-active-draft", action="store_true", help="With --init-synthetic-runtime, seed one synthetic active draft for replacement smoke.")
    args = parser.parse_args(argv)

    if args.runtime_root:
        if args.init_synthetic_runtime:
            create_synthetic_runtime(args.runtime_root, seed_active_draft=args.seed_active_draft)
        runtime_app = create_app(**runtime_path_overrides(args.runtime_root))
        uvicorn.run(runtime_app, host=args.host, port=args.port, reload=False)
    else:
        uvicorn.run("honorarios_app.web:app", host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
