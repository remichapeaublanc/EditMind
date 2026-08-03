#!/usr/bin/env python3
"""Applicateur de migrations SQL EditMind.

Découvre les fichiers `NNN_*.sql` de ce dossier, compare avec la table
`public.schema_migrations`, applique les migrations manquantes dans l'ordre
(chaque fichier dans sa propre transaction), et enregistre la version après
succès.

N'utilise que `editmind_client.get_db` pour toute connexion — pas de
psycopg2 direct, pas de dépendance externe hors editmind_client.

Usage :
    python3 migrate.py [--host HOST]              applique les migrations manquantes
    python3 migrate.py [--host HOST] --dry-run     liste sans rien exécuter
    python3 migrate.py [--host HOST] --mark-applied 001   enregistre 001 comme
                                                    appliqué SANS l'exécuter
                                                    (cas de la baseline sur une
                                                    base déjà existante)
"""

import argparse
import re
import sys
from pathlib import Path

from editmind_client import get_db

MIGRATIONS_DIR = Path(__file__).resolve().parent
FILENAME_RE = re.compile(r"^(\d{3})_.+\.sql$")

BOOTSTRAP_SQL = (
    "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
    "version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());"
)


def discover_migrations():
    """Liste (version, path) triée par version. version = préfixe NNN."""
    found = [
        (m.group(1), path)
        for path in MIGRATIONS_DIR.glob("*.sql")
        for m in [FILENAME_RE.match(path.name)]
        if m
    ]
    return sorted(found, key=lambda t: t[0])


def applied_versions(host):
    with get_db(host=host) as conn:
        conn.execute(BOOTSTRAP_SQL)
        rows = conn.execute("SELECT version FROM public.schema_migrations").fetchall()
    return {row["version"] for row in rows}


def apply_migration(version, path, host):
    sql = path.read_text()
    with get_db(host=host) as conn:
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO public.schema_migrations (version) VALUES (?)", (version,)
        )
    print(f"applied {version} ({path.name})")


def mark_applied(version, migrations, host):
    matches = [path for v, path in migrations if v == version]
    if not matches:
        sys.exit(f"erreur : aucun fichier {version}_*.sql trouvé dans {MIGRATIONS_DIR}")
    with get_db(host=host) as conn:
        conn.execute(BOOTSTRAP_SQL)
        conn.execute(
            "INSERT INTO public.schema_migrations (version) VALUES (?) "
            "ON CONFLICT (version) DO NOTHING",
            (version,),
        )
    print(f"marked {version} ({matches[0].name}) as applied — non exécuté")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    parser.add_argument("--dry-run", action="store_true", help="liste les migrations manquantes sans les appliquer")
    parser.add_argument("--mark-applied", metavar="NNN", help="enregistre NNN comme appliqué sans l'exécuter")
    args = parser.parse_args()

    migrations = discover_migrations()
    if not migrations:
        print(f"aucune migration NNN_*.sql trouvée dans {MIGRATIONS_DIR}")
        return

    if args.mark_applied:
        mark_applied(args.mark_applied.zfill(3), migrations, args.host)
        return

    pending = [(v, p) for v, p in migrations if v not in applied_versions(args.host)]
    if not pending:
        print("rien à appliquer, base à jour")
        return

    for version, path in pending:
        if args.dry_run:
            print(f"[dry-run] {version} ({path.name}) serait appliqué")
        else:
            apply_migration(version, path, args.host)


if __name__ == "__main__":
    main()
