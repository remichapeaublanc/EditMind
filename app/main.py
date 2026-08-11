"""EditMind — moteur de recherche montage pour rushes documentaire."""

import importlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core import config, db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("editmind")

# Domaines portés depuis le monolithe routes/api.py de l'ancien projet (Jalon 2).
ROUTERS = [
    "files",
    "pages",
    "persons",
    "voice",
    "gps",
    "transcription",
    "narrative",
    "search",
    "vision",
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = config.load()
    log.info("EditMind starting up")
    log.info(f"LRT root: {cfg['paths']['lrt_root']}")
    db.init_db()
    log.info("Database initialized")
    yield


app = FastAPI(title="EditMind", version="1.0.0", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    """Sonde utilisée par le healthcheck Docker (docker-compose.yaml)."""
    return {"status": "ok"}


# Fichiers statiques du front-end (tokens.css, primitives.css, shell.js...)
static_dir = Path("/app/static")
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# Miniatures générées par le pipeline d'indexation
thumbnails_dir = Path("/data/thumbnails")
if thumbnails_dir.exists():
    app.mount("/data/thumbnails", StaticFiles(directory=str(thumbnails_dir)), name="thumbnails")

# Audio extrait par le pipeline (lecture dans l'interface de transcription)
cfg_startup = config.load()
extract_dir = Path(cfg_startup["paths"]["lrt_root"]) / cfg_startup["paths"]["extract_dir"]
if extract_dir.exists():
    app.mount("/audio", StaticFiles(directory=str(extract_dir)), name="audio")

# Routers par domaine (fini le monolithe routes/api.py de 6285 lignes)
for _name in ROUTERS:
    _module = importlib.import_module(f"routers.{_name}")
    app.include_router(_module.router)


if __name__ == "__main__":
    cfg = config.load()
    web = cfg.get("web", {})
    uvicorn.run(
        "main:app",
        host=web.get("host", "0.0.0.0"),
        port=web.get("port", 9010),
        reload=False,
    )
