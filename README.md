# EditMind

Moteur de recherche montage pour rushes documentaire — cataloguer, transcrire, identifier les
personnes et les lieux, puis retrouver le bon plan à partir d'une recherche en langage naturel.

## Architecture

- **app/** — FastAPI (routers par domaine, templates Jinja2, front-end v2).
- **editmind_client/** — package pip installable, unique point d'accès à la base PostgreSQL,
  utilisable depuis le container, le Mac ou l'hôte NAS.
- **PostgreSQL 16 + pgvector** (`EditMind_v0_DB`, template Unraid) — base partagée, 3 schémas
  (`public`, `narrative`, `transcription`).
- Rushes en lecture seule (`/lrt/RUSHES`, `/lrt/SOUNDS`) ; données dérivées en écriture
  (`EXTRACT`, `TRANSCRIPT`, `SELFIES`).
- Scripts batch et outillage ML hors container (voir `requirements-ml.txt`).

## Démarrage

```bash
cp .env.example .env   # renseigner les vraies valeurs
docker compose up -d --build
curl http://localhost:9010/healthz
```

## Documentation

| Document | À lire quand… |
|---|---|
| [docs/GUIDE_SIMPLE.md](docs/GUIDE_SIMPLE.md) | Vous cherchez où se trouve quoi, en français courant, sans prérequis technique. **Commencez ici.** |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Vous voulez le détail technique : schémas de données, routers, pipelines, points de vigilance. |
| [docs/TODO.md](docs/TODO.md) | Vous voulez savoir où en est le projet et ce qu'il reste à faire. |
| [docs/HISTORIQUE.md](docs/HISTORIQUE.md) | Vous vous demandez pourquoi le projet est comme il est — et quelles pistes ont déjà été abandonnées (à lire avant de proposer une refonte). |
| [docs/DECISIONS/](docs/DECISIONS/) | Vous cherchez la raison d'un choix précis, daté et argumenté. |
