#!/usr/bin/env python3
"""
process_selfie_pyannote.py — Extraction d'empreintes vocales depuis les selfies vidéo
=====================================================================================

Ce script tourne sur le Mac (M5 Max ou M4 Max), PAS sur le NAS.
Il se connecte à la DB PostgreSQL du NAS, récupère les selfies en attente,
télécharge les fichiers audio, extrait l'embedding vocal via Pyannote,
et met à jour la DB avec l'empreinte vocale de la personne.

Usage:
    python3 scripts/voice/process_selfie_pyannote.py --nas 192.168.1.100
    python3 scripts/voice/process_selfie_pyannote.py --nas 192.168.1.100 --person-id 45
    python3 scripts/voice/process_selfie_pyannote.py --nas 192.168.1.100 --dry-run

Prérequis:
    pip install pyannote.audio torch numpy tqdm
    pip install -e editmind_client/   (connexion DB partagée, cf. --nas ci-dessous)
"""

import argparse
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from editmind_client import get_connection


def _resolve_ffmpeg() -> str:
    """Résout le chemin absolu de ffmpeg.

    Passe d'abord par shutil.which (respecte le PATH courant), puis teste les
    emplacements Homebrew classiques sur Apple Silicon et Intel Mac, avant de
    retomber sur le nom nu 'ffmpeg' (qui échouera avec FileNotFoundError si
    l'exécutable n'est vraiment pas trouvable).

    Corrige un bug observé le 2026-04-17 : en SSH non-interactif, le PATH ne
    contient pas /opt/homebrew/bin et le script plantait sur
    [Errno 2] No such file or directory: 'ffmpeg' alors que ffmpeg était bien
    installé via Homebrew sur la machine.
    """
    candidate = shutil.which("ffmpeg")
    if candidate:
        return candidate
    for fallback in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.exists(fallback):
            return fallback
    return "ffmpeg"


FFMPEG_BIN = _resolve_ffmpeg()


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("selfie_pyannote")

# ─────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────
EMBEDDING_MODEL = "pyannote/wespeaker-voxceleb-resnet34-LM"
EMBEDDING_DIM = 256
NAS_SELFIE_ROOT = "/mnt/cache/TEMP/DEMO-SHOOT/SELFIES"


def get_db_connection(nas_host: str):
    """Connexion PostgreSQL vers le NAS via editmind_client.

    Avant correctif : mot de passe et host étaient codés en dur dans ce
    fichier (cf. audit_archive/2_AUDIT.md §C — nettoyage demandé).
    editmind_client résout PG_PASS/PG_PORT/PG_DB/PG_USER depuis l'environnement
    (.env local ou variables exportées) et lève une erreur explicite si
    PG_PASS est absent, au lieu d'un repli silencieux.

    autocommit=True est conservé : ce script tourne potentiellement longtemps
    (téléchargement SCP + inférence Pyannote par selfie) et chaque étape doit
    persister immédiatement — un crash à mi-parcours ne doit pas annuler le
    travail déjà fait sur les selfies précédents.
    """
    conn = get_connection(host=nas_host)._conn
    conn.autocommit = True
    return conn


def get_pending_selfies(conn, person_id: int | None = None, force: bool = False):
    """Fetch selfies that need Pyannote processing.

    Par défaut, ne sélectionne que les statuts 'pending' et 'queued'.
    Avec force=True, inclut aussi 'done' (retraitement) et 'error' (reprise
    après échec). Correspond à l'option CLI --force.
    """
    import psycopg2.extras
    if force:
        statuses = ('pending', 'queued', 'done', 'error')
    else:
        statuses = ('pending', 'queued')
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        if person_id:
            cur.execute("""
                SELECT ps.id, ps.person_id, ps.filename, p.name, p.dossard
                FROM person_selfies ps
                JOIN persons p ON p.id = ps.person_id
                WHERE ps.person_id = %s
                  AND ps.pyannote_status = ANY(%s)
                  AND ps.gladia_status = 'done'
                ORDER BY ps.uploaded_at
            """, (person_id, list(statuses)))
        else:
            cur.execute("""
                SELECT ps.id, ps.person_id, ps.filename, p.name, p.dossard
                FROM person_selfies ps
                JOIN persons p ON p.id = ps.person_id
                WHERE ps.pyannote_status = ANY(%s)
                  AND ps.gladia_status = 'done'
                ORDER BY ps.uploaded_at
            """, (list(statuses),))
        return cur.fetchall()


def download_selfie(nas_host: str, person_id: int, slug: str, filename: str, dest_dir: Path) -> Path:
    """Download a selfie file from the NAS via SCP."""
    remote_path = f"{NAS_SELFIE_ROOT}/{person_id}_{slug}/{filename}"
    local_path = dest_dir / filename

    result = subprocess.run(
        ["scp", "-q", f"root@{nas_host}:{remote_path}", str(local_path)],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"SCP failed: {result.stderr.strip()}")

    return local_path


def extract_audio(video_path: Path, dest_dir: Path) -> Path:
    """Extract audio from video file using FFmpeg."""
    audio_path = dest_dir / (video_path.stem + ".wav")
    result = subprocess.run(
        [
            FFMPEG_BIN, "-y", "-i", str(video_path),
            "-vn", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
            str(audio_path),
        ],
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg failed: {result.stderr.strip()[:300]}")
    return audio_path


def extract_embedding(audio_path: Path, model) -> np.ndarray:
    """Extract speaker embedding from audio using Pyannote wespeaker model.

    For selfie videos where the person speaks directly to camera,
    we compute the mean embedding over the full audio (no diarization needed,
    there's typically only one speaker).
    """
    import torch
    from pyannote.audio import Inference

    # Use the embedding model to get frame-level embeddings
    inference = Inference(model, window="whole")
    embedding = inference({"audio": str(audio_path)})

    # embedding is a numpy array of shape (1, 256) or (256,)
    emb = np.array(embedding).flatten()

    if emb.shape[0] != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM}D embedding, got {emb.shape[0]}D")

    # L2 normalize
    norm = np.linalg.norm(emb)
    if norm > 0:
        emb = emb / norm

    return emb


def update_db(conn, selfie_id: int, person_id: int, embedding: np.ndarray):
    """Update person_selfies status et persons.voice_embedding (référence selfie).

    voice_centroid :
      - Écrit ici seulement si la personne n'a AUCUN speaker validé (fallback)
      - Sinon laissé intact : le medoid des speakers (calculé par recompute-centroid)
        prime sur l'embedding du selfie unique. Un appel automatique à
        /api/persons/{id}/recompute-centroid est fait après par `trigger_recompute_centroid`
        pour garantir la cohérence.
    """
    emb_str = "[" + ",".join(f"{v:.8f}" for v in embedding) + "]"

    with conn.cursor() as cur:
        # 1. Mark selfie as done
        cur.execute("""
            UPDATE person_selfies
            SET pyannote_status = 'done', updated_at = NOW()
            WHERE id = %s
        """, (selfie_id,))

        # 2. Toujours stocker voice_embedding (référence brute du selfie)
        cur.execute("""
            UPDATE persons
            SET voice_embedding = %s::vector,
                voice_model = %s,
                updated_at = NOW()
            WHERE id = %s
        """, (emb_str, EMBEDDING_MODEL, person_id))

        # 3. Update voice_centroid UNIQUEMENT si aucun speaker validé :
        # dans ce cas le selfie est la seule source d'info vocale pour cette personne
        # (fallback initial avant l'identification humaine).
        cur.execute("""
            UPDATE persons p SET
                voice_centroid = %s::vector,
                centroid_method = 'selfie_fallback',
                centroid_n_speakers = 0,
                centroid_threshold_used = NULL,
                centroid_target_reached = FALSE,
                centroid_computed_at = NOW()
            WHERE p.id = %s
              AND NOT EXISTS (
                  SELECT 1 FROM speakers s
                  WHERE s.person_id = p.id
                    AND NOT s.is_noise
                    AND s.acoustic_embedding IS NOT NULL
              )
        """, (emb_str, person_id))


def trigger_recompute_centroid(nas_ip: str, person_id: int, api_port: int = 9010) -> dict:
    """Appelle l'endpoint HTTP de recompute-centroid pour une personne donnée.

    L'endpoint applique la cascade adaptative (70 → 50 → 0) + medoid sur les
    speakers validés. Si la personne n'a pas de speakers validés, il retourne
    'skipped' et le centroïde du selfie (posé par update_db) reste en place.

    api_port : port HTTP de l'API EditMind (les autres instances — bac à sable,
    ancienne version — exposent l'API sur d'autres ports que 9010).
    """
    import urllib.request
    import json as _json
    url = f"http://{nas_ip}:{api_port}/api/persons/{person_id}/recompute-centroid"
    req = urllib.request.Request(url, method="POST", data=b"")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return _json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"status": "error", "error": str(e)}


def slugify(text: str) -> str:
    """Convert a name to a URL-safe slug (same logic as app/routers/voice.py)."""
    import unicodedata
    import re
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[\s_-]+", "-", text)


def main():
    parser = argparse.ArgumentParser(description="Process selfie videos with Pyannote for voice embeddings")
    parser.add_argument("--nas", required=True, help="NAS IP address (e.g. 192.168.1.100) — hôte DB et SCP")
    parser.add_argument("--person-id", type=int, help="Process only this person's selfies")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be processed without doing it")
    parser.add_argument("--force", action="store_true", help="Also reprocess selfies with status=done or status=error (sinon ne traite que pending/queued)")
    parser.add_argument("--api-port", type=int, default=9010,
                        help="Port HTTP de l'API EditMind pour le rappel recompute-centroid "
                             "(défaut: 9010 = production). À adapter si l'instance cible est "
                             "exposée sur un autre port (bac à sable, ancienne version).")
    args = parser.parse_args()

    # Connect to DB
    log.info(f"Connecting to PostgreSQL on {args.nas}...")
    conn = get_db_connection(args.nas)
    log.info("Connected")

    # Get pending selfies
    selfies = get_pending_selfies(conn, args.person_id, force=args.force)
    if not selfies:
        log.info("No selfies pending Pyannote processing")
        if args.person_id:
            log.info(f"(filtered for person_id={args.person_id})")
        return

    log.info(f"Found {len(selfies)} selfie(s) to process")
    for s in selfies:
        log.info(f"  #{s['id']} — {s['name']} (dossard {s['dossard']}) — {s['filename']}")

    if args.dry_run:
        log.info("Dry run — exiting")
        return

    # Load Pyannote model (once)
    log.info(f"Loading model {EMBEDDING_MODEL}...")
    from pyannote.audio import Model
    model = Model.from_pretrained(EMBEDDING_MODEL)

    # Check for MPS (Apple Silicon)
    import torch
    if torch.backends.mps.is_available():
        device = torch.device("mps")
        log.info("Using Apple Silicon MPS acceleration")
    else:
        device = torch.device("cpu")
        log.info("Using CPU (MPS not available)")
    model = model.to(device)

    # Process each selfie
    success = 0
    errors = 0
    with tempfile.TemporaryDirectory(prefix="editmind_selfie_") as tmp:
        tmp_dir = Path(tmp)

        for selfie in selfies:
            sid = selfie["id"]
            pid = selfie["person_id"]
            name = selfie["name"]
            slug = slugify(name)
            fname = selfie["filename"]

            log.info(f"Processing #{sid} — {name} ({fname})...")

            try:
                # Mark as processing
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE person_selfies SET pyannote_status = 'processing', updated_at = NOW() WHERE id = %s",
                        (sid,))

                # Download
                log.info(f"  Downloading from NAS...")
                video_path = download_selfie(args.nas, pid, slug, fname, tmp_dir)
                log.info(f"  Downloaded: {video_path.stat().st_size / 1024 / 1024:.1f} MB")

                # Extract audio
                log.info(f"  Extracting audio (16kHz mono WAV)...")
                audio_path = extract_audio(video_path, tmp_dir)
                log.info(f"  Audio: {audio_path.stat().st_size / 1024 / 1024:.1f} MB")

                # Extract embedding
                log.info(f"  Extracting voice embedding ({EMBEDDING_DIM}D)...")
                embedding = extract_embedding(audio_path, model)
                log.info(f"  Embedding norm: {np.linalg.norm(embedding):.4f}")

                # Update DB (voice_embedding toujours, voice_centroid seulement en fallback)
                log.info(f"  Updating DB (person #{pid})...")
                update_db(conn, sid, pid, embedding)

                # Trigger recompute centroïde adaptatif : si la personne a des speakers
                # validés, le medoid est recalculé et écrase l'embedding du selfie
                # (plus robuste). Sinon le selfie reste la référence (fallback).
                log.info(f"  Triggering adaptive centroid recompute...")
                recomp = trigger_recompute_centroid(args.nas, pid, api_port=args.api_port)
                if recomp.get("status") == "success":
                    log.info(f"    medoid recalculé sur {recomp.get('n_speakers_used')} speakers "
                             f"(seuil {recomp.get('threshold_used')}%, target={recomp.get('target_reached')})")
                elif recomp.get("status") == "skipped":
                    log.info(f"    fallback selfie conservé (aucun speaker validé)")
                else:
                    log.warning(f"    recompute échec : {recomp.get('error', recomp)}")

                log.info(f"  ✅ Done — {name} (dossard {selfie['dossard']})")

                success += 1

                # Clean up temp files for this selfie
                video_path.unlink(missing_ok=True)
                audio_path.unlink(missing_ok=True)

            except Exception as e:
                log.error(f"  ❌ Error for #{sid}: {e}")
                errors += 1
                try:
                    with conn.cursor() as cur:
                        cur.execute(
                            "UPDATE person_selfies SET pyannote_status = 'error', notes = %s, updated_at = NOW() WHERE id = %s",
                            (str(e)[:500], sid))
                except Exception:
                    pass

    conn.close()
    log.info(f"\nTerminé: {success} succès, {errors} erreur(s) sur {len(selfies)} selfies")


if __name__ == "__main__":
    main()
