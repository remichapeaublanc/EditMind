"""Couche d'accès PostgreSQL EditMind (reprise du wrapper éprouvé d'EditMind_v0).

Compatibilité sqlite3 conservée : conn.execute("... ? ...", params).fetchone(),
conversion automatique ? → %s et datetime('now') → NOW(), lignes accessibles
par nom de colonne (RealDictCursor).

Différences volontaires avec l'ancien app/db.py :
  - PG_HOST n'a PLUS de valeur par défaut : hôte absent = erreur explicite
    (l'ancien fallback silencieux sur une IP en dur a causé un bug réel où
    deux scripts lisaient la mauvaise variable et visaient toujours l'IP).
  - get_db()/get_connection() acceptent des overrides explicites (host=...)
    pour les scripts lancés depuis le Mac ou l'hôte NAS.
"""

import os
import re
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv()


class ConfigurationError(RuntimeError):
    """Configuration de connexion absente ou incomplète."""


def _convert_sql(sql: str) -> str:
    """Convertit le SQL saveur SQLite en PostgreSQL (placeholders + datetime)."""
    result = []
    in_string = False
    for char in sql:
        if char == "'" and not in_string:
            in_string = True
            result.append(char)
        elif char == "'" and in_string:
            in_string = False
            result.append(char)
        elif char == "?" and not in_string:
            result.append("%s")
        else:
            result.append(char)
    sql = "".join(result)
    sql = re.sub(r"datetime\s*\(\s*'now'\s*\)", "NOW()", sql, flags=re.IGNORECASE)
    return sql


class PgCursorWrapper:
    """Curseur psycopg2 avec l'interface sqlite3 attendue par le code existant."""

    def __init__(self, cursor):
        self._cursor = cursor

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def fetchmany(self, size=None):
        return self._cursor.fetchmany(size)

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        # PostgreSQL n'a pas de lastrowid — utiliser RETURNING dans la requête.
        return None

    def __iter__(self):
        return iter(self._cursor)


class PgConnectionWrapper:
    """Connexion psycopg2 avec l'interface sqlite3 : conn.execute(...).fetchone()."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=None):
        sql = _convert_sql(sql)
        cursor = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        cursor.execute(sql, params)
        return PgCursorWrapper(cursor)

    def executescript(self, sql):
        sql = _convert_sql(sql)
        cursor = self._conn.cursor()
        cursor.execute(sql)
        return PgCursorWrapper(cursor)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


def _resolve_params(host=None, port=None, dbname=None, user=None, password=None):
    host = host or os.getenv("PG_HOST")
    if not host:
        raise ConfigurationError(
            "PG_HOST n'est pas défini. Trois façons de le fournir :\n"
            "  - dans le container : via .env (env_file du docker-compose)\n"
            "  - sur Mac / hôte NAS : export PG_HOST=... ou fichier .env local\n"
            "  - en code : get_db(host='...')\n"
            "Aucune valeur par défaut n'existe, c'est volontaire."
        )
    password = password if password is not None else os.getenv("PG_PASS")
    if password is None:
        raise ConfigurationError("PG_PASS n'est pas défini (mêmes options que PG_HOST).")
    return {
        "host": host,
        "port": int(port or os.getenv("PG_PORT", "5432")),
        "database": dbname or os.getenv("PG_DB", "editmind_legacy"),
        "user": user or os.getenv("PG_USER", "editmind_user"),
        "password": password,
    }


def get_connection(host=None, port=None, dbname=None, user=None, password=None):
    """Connexion enveloppée, paramètres depuis l'environnement sauf override explicite."""
    params = _resolve_params(host, port, dbname, user, password)
    conn = psycopg2.connect(
        host=params["host"],
        port=params["port"],
        database=params["database"],
        user=params["user"],
        password=params["password"],
        connect_timeout=10,
    )
    return PgConnectionWrapper(conn)


@contextmanager
def get_db(host=None, port=None, dbname=None, user=None, password=None):
    """Context manager : commit en sortie normale, rollback sur exception, close toujours."""
    conn = get_connection(host, port, dbname, user, password)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
