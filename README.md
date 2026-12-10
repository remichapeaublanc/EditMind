# EditMind *(Prototype / Proof of Concept)*

> [!WARNING]
> **Statut : Prototype / Proof of Concept (POC)**
>
> Ce dépôt présente un **prototype fonctionnel** développé pour explorer le catalogage, la transcription multi-sources, l'identification vocale et visuelle et la recherche sémantique sur de gros volumes de rushes documentaires.
>
> **Ce projet n'est pas un produit final prêt à l'emploi** : il sera **entièrement redéveloppé de zéro en v2** ultérieurement sur la base des enseignements tirés de ce prototype.

> [!NOTE]
> **Nettoyage avant publication** : toutes les bases de données, listes de personnes, vocabulaires métier de tournage, données GPS, secrets, clés API et informations personnelles ont été supprimés du dépôt et de son historique Git.

---

## Objectif du prototype

Retrouver rapidement un plan précis dans un gros corpus de rushes vidéo (plus de 100 heures de tournage multi-caméras) à partir d'une question en langage naturel : *qui parle, quand, où et de quoi*.

Pipeline exploré dans ce prototype :

```text
Rushes vidéo (montés en lecture seule)
  → Indexation technique (ffprobe, vignettes, proxies)
  → Analyse audio & extraction FLAC
  → Transcription cloud (Gladia) + locale (MLX Whisper)
  → Diarisation & clustering vocal (PyAnnote + centroïdes médoides)
  → Consolidation LLM tri-source + embeddings sémantiques (pgvector)
  → Analyse visuelle (extraction d'images + VLM) & corrélation GPS
  → Module narratif & échange XML (XMEML) avec Premiere Pro
```

## Architecture

- **`app/`** — Backend **FastAPI** découpé par domaine (`files`, `persons`, `voice`, `gps`, `transcription`, `search`, `vision`, `narrative`, `pages`), templates Jinja2 et interface web v2.
- **`editmind_client/`** — Package Python installable servant de point d'accès unique à PostgreSQL (container, poste local ou NAS).
- **PostgreSQL 16 + `pgvector`** — Base relationnelle et vectorielle organisée en 3 schémas (`public`, `narrative`, `transcription`) avec système de `claims` immuables pour la traçabilité des déductions.
- **`migrations/`** — Migrations SQL incrémentales et runner dédié (`migrations/migrate.py`).
- **`scripts/`** — Pipelines batch et scripts d'expérimentation (voix, transcription, vision, GPS, analyse et calibration).

## Configuration (exemple)

```bash
cp .env.example .env                             # Renseigner les variables PostgreSQL / API
cp config/config.yaml.example config/config.yaml # Adapter les chemins et clés
docker compose up -d --build
curl http://localhost:9010/healthz
```

## Documentation interne du prototype

| Document | Contenu |
|---|---|
| [docs/GUIDE_SIMPLE.md](docs/GUIDE_SIMPLE.md) | Présentation vulgarisée de l'organisation du projet. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Détail technique : schémas PostgreSQL, routers, pipelines et règles anti-régression. |
| [docs/HISTORIQUE.md](docs/HISTORIQUE.md) | Retour d'expérience sur les pistes explorées et abandonnées (ex. OTIO). |
| [docs/DECISIONS/](docs/DECISIONS/) | Journal des décisions d'architecture (ADR). |
| [docs/TODO.md](docs/TODO.md) | État d'avancement des chantiers du prototype. |

## Auteur

Développé par **Rémi Chapeaublanc**.
