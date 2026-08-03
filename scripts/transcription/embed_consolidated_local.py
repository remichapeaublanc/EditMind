#!/usr/bin/env python3
"""embed_consolidated_local.py — Embeddings sémantiques des segments consolidés.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/embed_consolidated_local.py).
Génère les embeddings vectoriels (1024D) des textes consolidés via
`multilingual-e5-large` en local (Mac, MPS/Apple Silicon). Stockés dans
`transcription.consolidated_segment.embedding` (pgvector).

Avantages :
- Gratuit (pas d'API)
- Rapide (~500-1000 segments/s sur Apple Silicon via MPS)
- Multilingue (FR + EN + ES + AR + autres)
- Offline

Pré-requis :
    pip3 install sentence-transformers
    # Premier import télécharge le modèle (~2 GB)

Usage :
    python3 scripts/transcription/embed_consolidated_local.py [--host HOST] [--limit N] [--batch-size 64]
"""

import argparse
import sys
import time

from editmind_client import get_db

DEFAULT_MODEL = "intfloat/multilingual-e5-large"  # 1024D, multilingue, top-tier
# Alternatives :
#   "intfloat/multilingual-e5-base" (768D, plus léger, ~400 MB)
#   "BAAI/bge-m3" (1024D, multilingue, top-tier alternatif)


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--batch-size", type=int, default=64,
                   help="Taille de batch d'embedding (défaut 64)")
    p.add_argument("--limit", type=int, default=0,
                   help="Limiter au N premiers segments (debug)")
    p.add_argument("--commit-every", type=int, default=500,
                   help="COMMIT BDD toutes les N rows (défaut 500)")
    p.add_argument("--device", default="mps",
                   help="Device : mps (Apple Silicon), cuda, cpu")
    return p.parse_args()


def main():
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        print("❌ sentence-transformers non installé.")
        print("   Installer : pip3 install sentence-transformers")
        return 1

    args = parse_args()

    print(f"[embed] Chargement modèle {args.model} sur {args.device}...")
    t0 = time.time()
    model = SentenceTransformer(args.model, device=args.device)
    print(f"[embed] Modèle chargé en {time.time()-t0:.1f}s")
    print(f"[embed] Dimension embedding : {model.get_sentence_embedding_dimension()}")

    with get_db(host=args.host) as conn:
        # Récup les segments à embedder (text non vide, embedding null)
        n_total = conn.execute("""
            SELECT COUNT(*) AS n FROM transcription.consolidated_segment
            WHERE text IS NOT NULL AND length(text) > 5 AND embedding IS NULL
        """).fetchone()["n"]
        print(f"[embed] {n_total} segments à embedder")

        sql = """
            SELECT id, text FROM transcription.consolidated_segment
            WHERE text IS NOT NULL AND length(text) > 5 AND embedding IS NULL
            ORDER BY id
        """
        if args.limit > 0:
            sql += f" LIMIT {args.limit}"
        rows = conn.execute(sql).fetchall()

        n_done = 0
        t0 = time.time()
        batch = []

        def flush_batch(batch):
            ids = [b[0] for b in batch]
            texts = [b[1] for b in batch]
            embeddings = model.encode(texts, normalize_embeddings=True,
                                       show_progress_bar=False)
            for sid, emb in zip(ids, embeddings):
                conn.execute(
                    "UPDATE transcription.consolidated_segment SET embedding = ? WHERE id = ?",
                    (emb.tolist(), sid)
                )

        for row in rows:
            # Pour multilingual-e5, préfixer "passage: " améliore la qualité
            prefixed = "passage: " + row["text"]
            batch.append((row["id"], prefixed))
            if len(batch) >= args.batch_size:
                flush_batch(batch)
                n_done += len(batch)
                batch = []
                if n_done % args.commit_every < args.batch_size:
                    conn.commit()
                    elapsed = time.time() - t0
                    rate = n_done / max(0.1, elapsed)
                    eta_s = (n_total - n_done) / max(1.0, rate)
                    print(f"  [embed] {n_done}/{n_total} ({rate:.1f}/s, ETA {eta_s/60:.1f} min)")

        # Dernier batch
        if batch:
            flush_batch(batch)
            n_done += len(batch)

        conn.commit()
        elapsed = time.time() - t0
        print()
        print("=== EMBEDDINGS TERMINÉS ===")
        print(f"Embedded : {n_done} segments en {elapsed:.1f}s ({elapsed/60:.1f} min)")
        print(f"Vitesse  : {n_done/max(0.1,elapsed):.1f} segments/seconde")

    return 0


if __name__ == "__main__":
    sys.exit(main())
