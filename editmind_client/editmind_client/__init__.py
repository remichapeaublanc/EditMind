"""editmind_client — accès PostgreSQL partagé EditMind.

Règle absolue du projet : AUCUN script ni module ne se connecte à la base
autrement que par ce package. Il fonctionne dans les trois contextes
d'exécution (container Docker, Mac, hôte NAS) — c'est précisément son rôle :
l'ancien projet avait 25 réimplémentations divergentes faute d'un module
importable partout.

Usage :
    from editmind_client import get_db
    with get_db() as conn:
        row = conn.execute("SELECT ... WHERE id = ?", (x,)).fetchone()

Hors container (Mac / hôte NAS), définir PG_HOST dans l'environnement ou un
fichier .env, ou passer host="..." explicitement. Aucune valeur d'hôte n'est
codée en dur : l'absence de PG_HOST lève une erreur claire au lieu de viser
silencieusement une mauvaise machine.
"""

from .db import (
    ConfigurationError,
    PgConnectionWrapper,
    PgCursorWrapper,
    get_connection,
    get_db,
)

__all__ = [
    "ConfigurationError",
    "PgConnectionWrapper",
    "PgCursorWrapper",
    "get_connection",
    "get_db",
]
