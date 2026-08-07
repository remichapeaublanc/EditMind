"""Pages HTML (Jinja2 v2) — routeur générique + registre des pages cibles.

Inspiré du mécanisme de l'ancien EditMind_v0 `app/routes/pages.py`
(dict V2_PAGE_TITLES + `_v2_render()`), avec une correction : un slug
inconnu passé à `/v2/{slug}` renvoie une 404 propre au lieu d'être
réécrit silencieusement vers "dashboard" (voir
audit_archive/2_AUDIT.md §F).

PAGES couvre les ~20 pages cibles du nouveau projet. Tant que le
template d'une page n'a pas été porté, la route sert `v2/placeholder.html`
avec le bon titre — c'est le mécanisme normal pendant le Jalon 2.
"""

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

router = APIRouter(tags=["pages"])

# slug -> (template, titre, module)
PAGES: dict[str, tuple[str, str, str]] = {
    "dashboard":         ("v2/dashboard.html", "Accueil", "dashboard"),
    "styleguide":        ("v2/styleguide.html", "Styleguide", "styleguide"),
    "narratif":          ("v2/narrative.html", "Narratif", "narration"),
    "voice-persons":     ("v2/voice_persons.html", "Personnes à compléter", "voice"),
    "voice-identify":    ("v2/voice_identify.html", "Identification", "voice"),
    "voice-candidates":  ("v2/voice_candidates.html", "Candidats multiples", "voice"),
    "voice-discovery":   ("v2/voice_discovery.html", "Découverte", "voice"),
    "voice-clusters":    ("v2/voice_clusters.html", "Clusters", "voice"),
    "voice-errors":      ("v2/voice_errors.html", "Erreurs", "voice"),
    "voice-review":      ("v2/voice_review.html", "Révision des erreurs", "voice"),
    "stats":             ("v2/stats.html", "Statistiques", "stats"),
    "indexer":           ("v2/indexer.html", "Indexation", "pipeline"),
    "validate":          ("v2/validate.html", "Validation", "pipeline"),
    "preparation":       ("v2/preparation.html", "Préparation", "pipeline"),
    "extract":           ("v2/extract.html", "Extraction", "pipeline"),
    "analyze":           ("v2/analyze.html", "Analyse", "pipeline"),
    "corpus":            ("v2/corpus.html", "Corpus", "pipeline"),
    "export":            ("v2/export.html", "Export", "export"),
    "transcribe-search": ("v2/transcribe_search.html", "Recherche", "text"),
    "transcribe":        ("v2/transcribe.html", "Transcription", "text"),
    "timeline":          ("v2/timeline.html", "Timeline", "time"),
    "gps":               ("v2/gps.html", "GPS / GPX", "position"),
    "gps-map":           ("v2/gps_map.html", "Carte", "position"),
    "gps-proximity":     ("v2/gps_proximity.html", "Proximité", "position"),
    "gps-trackers":      ("v2/gps_trackers.html", "Trackers", "position"),
    "persons":           ("v2/persons.html", "Personnes", "people"),
}


def _render(request: Request, slug: str) -> HTMLResponse:
    """Rend le template de la page si le fichier existe déjà sur disque,
    sinon retombe sur v2/placeholder.html avec le titre correct."""
    template_name, title, module = PAGES[slug]
    context = {
        "request": request,
        "current_page": slug,
        "page_title": title,
        "module_label": module.upper(),
    }
    if not (TEMPLATES_DIR / template_name).exists():
        template_name = "v2/placeholder.html"
    return templates.TemplateResponse(template_name, context)


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return _render(request, "dashboard")


@router.get("/styleguide", response_class=HTMLResponse)
async def styleguide(request: Request):
    return _render(request, "styleguide")


@router.get("/v2/{slug}", response_class=HTMLResponse)
async def v2_page(request: Request, slug: str):
    if slug not in PAGES:
        raise HTTPException(status_code=404, detail=f"Page v2 inconnue : {slug!r}")
    return _render(request, slug)
