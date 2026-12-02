"""Read-only, synthetic Stock Monitor demo for public hosting."""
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

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "web/research-workbench-replay/public"
ASSETS = {
    "style.css": "text/css",
    "ui-copy.js": "text/javascript",
    "app.js": "text/javascript",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    workbench = SmoothWorkbench(ROOT)
    synthetic = workbench.catalog()["sources"]["synthetic"]
    if not synthetic["available"]:
        raise RuntimeError("Synthetic replay fixtures did not pass verification")
    app.state.workbench = workbench
    app.state.catalog = {"sources": {"synthetic": synthetic}, "live": False}
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/")
def home():
    return RedirectResponse("/replay")


@app.get("/replay")
def replay():
    return FileResponse(PUBLIC / "index.html")


@app.get("/news")
def news():
    return FileResponse(PUBLIC / "news.html")


@app.get("/health")
def health():
    return {"status": "ok", "source": "synthetic"}


@app.get("/api/catalog")
def catalog(request: Request):
    return request.app.state.catalog


@app.get("/api/replay-tape")
@app.get("/api/snapshot")
@app.get("/api/export")
def replay_data(request: Request):
    try:
        query = parse_qs(request.url.query, keep_blank_values=True, max_num_fields=8)
        scope = parse_scope(query)
        if scope["source"] != "synthetic":
            raise DataContractError("Only the synthetic source is public")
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
