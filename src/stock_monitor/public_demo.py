"""Stock Monitor web application on Render."""
from contextlib import asynccontextmanager
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from stock_monitor.io import DataContractError
from stock_monitor.workbench.http import parse_scope
from stock_monitor.workbench.smooth import SmoothWorkbench
from stock_monitor import hosted_market
from stock_monitor.live.api.supabase_google import SupabaseGoogle

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "web/research-workbench-replay/public"
ASSETS = {
    "style.css": "text/css",
    "ui-copy.js": "text/javascript",
    "app.js": "text/javascript",
    "monitor.js": "text/javascript",
    "workspace-profile.js": "text/javascript",
    "supabase.js": "text/javascript",
    "lightweight-charts.standalone.production.js": "text/javascript",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    workbench = SmoothWorkbench(ROOT)
    synthetic = workbench.catalog()["sources"]["synthetic"]
    if not synthetic["available"]:
        raise RuntimeError("Synthetic replay fixtures did not pass verification")
    app.state.workbench = workbench
    app.state.catalog = workbench.catalog()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(hosted_market.router)


@app.get("/")
def home():
    return RedirectResponse("/account")


@app.get("/monitor")
@app.get("/overview")
def monitor():
    return FileResponse(PUBLIC / "monitor.html")


@app.get("/account")
@app.get("/api/account/google/callback")
def account():
    return FileResponse(PUBLIC / "account.html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@app.get("/api/auth/config")
def auth_config():
    config = SupabaseGoogle.load(ROOT / ".local/supabase-auth.json")
    if not config:
        return JSONResponse({"detail": "Chưa cấu hình Supabase trên máy chủ."}, status_code=503)
    return {"url": config.origin, "publishable_key": config.publishable_key}


@app.get("/replay")
def replay():
    return FileResponse(PUBLIC / "index.html")


@app.get("/news")
def news():
    return FileResponse(PUBLIC / "news.html")


@app.get("/health")
def health():
    return {"status": "ok", "app": "stock-monitor"}


@app.get("/api/catalog")
def catalog(request: Request):
    base = request.app.state.catalog
    return {**base, "sources": {**base["sources"], "market": hosted_market.market_catalog()}}


@app.get("/api/replay-tape")
@app.get("/api/snapshot")
@app.get("/api/export")
def replay_data(request: Request):
    try:
        query = parse_qs(request.url.query, keep_blank_values=True, max_num_fields=8)
        scope = parse_scope(query)
        if scope["source"] == "market" and request.url.path == "/api/replay-tape":
            return hosted_market.market_tape(scope["symbol"], scope["session"], scope["model"])
        sources = request.app.state.catalog["sources"]
        if not sources.get(scope["source"], {}).get("available"):
            raise DataContractError("Nguồn dữ liệu chưa sẵn sàng.")
        service = request.app.state.workbench
        if request.url.path == "/api/replay-tape":
            if set(query) - {"source", "symbol", "session", "model"}:
                raise DataContractError("Unexpected replay parameters")
            return service.tape(scope["source"], scope["symbol"], scope["session"], scope["model"])
        if request.url.path == "/api/snapshot":
            return service.snapshot(**scope)
        kind = query.get("kind", ["bars"])[0]
        if kind not in ("bars", "events"):
            raise DataContractError("Unknown export type")
        filename = f'{scope["symbol"]}_{scope["session"]}_{kind}.csv'
        return Response(
            service.export(scope, kind),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except (DataContractError, ValueError, KeyError, TypeError):
        return JSONResponse({"error": "Yêu cầu Replay không hợp lệ."}, status_code=400)
    except (OSError, sqlite3.Error):
        return JSONResponse({"error": "Dữ liệu Replay tạm thời không khả dụng."}, status_code=503)


@app.get("/{asset}")
def asset(asset: str):
    media_type = ASSETS.get(asset)
    if media_type is None:
        return Response(status_code=404)
    return FileResponse(PUBLIC / asset, media_type=media_type)


app.mount("/logos", StaticFiles(directory=PUBLIC / "logos"), name="logos")
