"""Accès BDD côté application — simple façade sur editmind_client.

Tout le code de l'app importe d'ici (`from core import db`), et editmind_client
reste l'unique implémentation de la connexion. Ce module ajoute seulement les
utilitaires propres à l'app (vérification au démarrage, stats).
"""

from editmind_client import (  # noqa: F401  (ré-exportés pour l'app)
    ConfigurationError,
    PgConnectionWrapper,
    PgCursorWrapper,
    get_connection,
    get_db,
)


def init_db():
    """Vérifie au démarrage que la base répond et contient bien le schéma."""
    with get_db() as conn:
        result = conn.execute(
            "SELECT COUNT(*) as c FROM information_schema.tables "
            "WHERE table_schema IN ('public', 'narrative', 'transcription')"
        ).fetchone()
        table_count = result["c"] if result else 0
        if table_count == 0:
            raise RuntimeError(
                "La base PostgreSQL ne contient aucune table. "
                "Appliquer les migrations d'abord (voir migrations/migrate.py)."
            )


def print_stats():
    """Statistiques rapides (utilisé par `docker exec ... python -c`)."""
    with get_db() as conn:
        total = conn.execute("SELECT COUNT(*) as c FROM files").fetchone()["c"]
        indexed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_index='done'").fetchone()["c"]
        analyzed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_analyze='done'").fetchone()["c"]
        extracted = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_extract='done'").fetchone()["c"]
        transcribed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_transcribe='done'").fetchone()["c"]
        print(f"Total files: {total}")
        print(f"Indexed:     {indexed}")
        print(f"Analyzed:    {analyzed}")
        print(f"Extracted:   {extracted}")
        print(f"Transcribed: {transcribed}")
