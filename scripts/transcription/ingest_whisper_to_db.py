#!/usr/bin/env python3
"""
ingest_whisper_to_db.py — Ingestion des transcriptions Whisper (side-source) en BDD.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/ingest_whisper_to_db.py).
Lit les JSON Whisper produits par mac/whisper_batch.py et les insère en BDD :
  - transcription.whisper_segment (1 ligne par segment Whisper)
  - transcription.comparison_flag (flags automatiques générés par comparaison Gladia/Whisper)

Usage :
    python3 scripts/transcription/ingest_whisper_to_db.py [--host HOST] [--limit N]
    python3 scripts/transcription/ingest_whisper_to_db.py [--host HOST] --reflag-only

Idempotent : skippe les fichiers dont les utterances sont déjà ingérées
(UNIQUE constraint sur (file_id, segment_idx) + ON CONFLICT DO NOTHING).
"""

import argparse
import json
import os
import re
import sys
from collections import Counter

from editmind_client import get_db

# Paths côté container Docker (cf. docker-compose.yaml)
WHISPER_ROOT = "/lrt/TRANSCRIPT_WHISPER"
GLADIA_ROOT = "/lrt/TRANSCRIPT"


# ─── Heuristiques de flags ────────────────────────────────────────
# Patterns connus d'hallucination Whisper en français + anglais
KNOWN_HALLUCINATION_PATTERNS = [
    # YouTube-style hallucinations (en) — découvertes empiriquement sur cas vent/moteur
    "i'm going to go", "i'm sorry", "next video", "next one", "subscribe",
    "thank you for watching", "thanks for watching", "see you next",
    "to the next one", "to the next",
    # Subtitles credits hallucinations FR (très fréquent sur silence)
    "sous-titrage", "sous-titres réalisés", "sous-titres par",
    "sous-titres faits par", "merci d'avoir regardé",
    "amara.org", "st' 501",
    # Music/applause markers
    "applaudissements", "[applause]", "[music]", "♪",
]

# Mots "fillers" (interjections, articles courts qui apparaissent quand Whisper hallucine)
# Si le texte est composé majoritairement de ces mots → hallucination probable
FILLER_WORDS_EN = {"so", "the", "a", "ok", "ah", "oh", "yeah", "uh", "um", "er", "hmm", "well", "you", "i"}
FILLER_WORDS_FR = {"euh", "hum", "ah", "oh", "ok", "bah", "ben", "le", "la", "et", "à"}

# Langues quasi-impossibles dans le projet LRT (Maroc + équipe FR + invités)
# → auto-flag whisper_hallucination si Whisper détecte ces langues
# Validé empiriquement : tous les cas testés étaient des hallucinations
LANGUAGES_AUTO_HALLUC = {"de", "pt", "ru", "ja", "ko", "zh", "pl", "ro", "tr", "nl", "is", "it"}
# Langues conservées comme valides : fr, en, es, ar (passants marocains confirmés)

# Patterns multilingues d'hallucination (signatures sous-titres / YouTube)
MULTILINGUAL_HALLUC_PATTERNS = {
    "ru": [
        "субтитры",                    # "sous-titres"
        "dimatorzok",                  # signature traducteur YouTube russe très commune
        "продолжение следует",         # "à suivre"
        "субтитры сделал",             # "sous-titres faits par"
        "субтитры создавал",           # "sous-titres créés par"
        "что мы не знаем",             # boucle philosophique hallucinée Whisper
        "мы не знаем, мы не знаем",    # variante de la boucle
    ],
    "ja": [
        "次回予告",                    # "à suivre"
        "ご視聴ありがとう",            # "merci d'avoir regardé"
        "おやすみなさい",              # "bonne nuit" (souvent halluciné)
        "字幕",                        # "sous-titres"
    ],
    "ko": [
        "감사합니다",                  # "merci"
        "자막",                        # "sous-titres"
    ],
    "zh": [
        "中文字幕",                    # "sous-titres chinois"
        "字幕",                        # "sous-titres"
        "感谢观看",                    # "merci d'avoir regardé"
    ],
    "pl": [
        "prawa zastrzeżone",           # "tous droits réservés"
        "dziękuje za oglądanie",       # "merci d'avoir regardé"
        "subskrybuj",                  # "abonne-toi"
    ],
    "ro": [
        "mulțumesc pentru vizionare",  # "merci d'avoir regardé"
        "următoarea mea rețetă",       # "ma prochaine recette"
        "abonați-vă",                  # "abonnez-vous"
    ],
    "tr": [
        "altyazı",                     # "sous-titres"
        "i̇zlediğiniz için teşekkür",   # "merci d'avoir regardé"
        "abone ol",                    # "abonne-toi"
    ],
    "nl": [
        "bedankt voor het kijken",     # "merci d'avoir regardé"
        "ondertiteling",               # "sous-titres"
    ],
    "pt": [
        "obrigado por assistir",       # "merci d'avoir regardé"
        "se inscreva",                 # "abonne-toi"
    ],
    "it": [
        "grazie a tutti",              # marqueur YouTube
        "iscriviti al canale",         # "abonne-toi à la chaîne"
        "sottotitoli",                 # "sous-titres"
    ],
    "es": [
        "suscríbete",                  # "abonne-toi"
        "subtítulos",                  # "sous-titres"
        "gracias por ver",             # "merci d'avoir regardé"
    ],
    "ar": [
        "ترجمة",                       # "traduction" (signature sous-titre)
        "اشتركوا في القناة",           # "abonnez-vous à la chaîne"
    ],
    "de": [
        "danke fürs zuschauen",        # "merci d'avoir regardé"
        "abonniere",                   # "abonne-toi"
        "untertitel",                  # "sous-titres"
    ],
}

# Mots-marqueurs très courts qui apparaissent quand silence (à eux-seuls = halluc)
PURE_MARKER_TEXTS = {"...", "..", ".", "merci.", "merci !", "merci", "musique",
                     "applaudissements", "sous-titrage st' 501", "musique."}


def detect_hallucination_advanced(segments, language=None):
    """Détecte les patterns d'hallucination Whisper sophistiqués.
    Retourne (is_halluc: bool, reason: str|None).
    Si language fourni, vérifie aussi les patterns spécifiques à cette langue."""
    if not segments:
        return False, None

    sentences = [s.get("text", "").strip() for s in segments if s.get("text", "").strip()]
    if not sentences:
        return True, "no_text"

    full_text = " ".join(sentences).lower().strip()
    if not full_text:
        return True, "empty"

    # 0a. Langue auto-blacklistée (langue jamais validée comme réelle dans le projet)
    if language and language in LANGUAGES_AUTO_HALLUC:
        return True, f"language_blacklist ({language})"

    # 0b. Patterns multilingues (signatures YouTube/sous-titres dans la langue détectée)
    if language and language in MULTILINGUAL_HALLUC_PATTERNS:
        lang_patterns = MULTILINGUAL_HALLUC_PATTERNS[language]
        # Cherche dans le texte original (pas lower) pour les langues non-latines
        full_text_orig = " ".join(sentences).strip()
        matched_lang = [p for p in lang_patterns
                        if p.lower() in full_text or p in full_text_orig]
        if matched_lang:
            return True, f"multilingual_halluc_{language} ({matched_lang[0]})"

    # 0bis. Détection répétition par caractères pour langues asiatiques (sans espaces)
    # Le tokeniseur \w+ standard ne marche pas pour ja/zh/ko, on tokenise par caractère
    if language in ("ja", "zh", "ko", "th"):
        full_text_orig = " ".join(sentences).strip()
        # Garde uniquement les caractères CJK (pas la ponctuation/espaces)
        chars = [c for c in full_text_orig if not c.isspace() and c.isalnum()]
        if len(chars) >= 20:
            # Diversité de caractères (ratio uniques/total)
            unique_chars = len(set(chars))
            char_diversity = unique_chars / len(chars)
            if char_diversity < 0.15:
                return True, f"asian_low_char_diversity ({char_diversity:.2f}, {len(chars)} chars)"
            # Répétition de 4-grammes (motifs courts répétés type "日本の駅")
            ngrams = [''.join(chars[i:i+4]) for i in range(len(chars) - 4)]
            if ngrams:
                ng_counts = Counter(ngrams)
                most = ng_counts.most_common(1)[0]
                if most[1] > 5:
                    return True, f"asian_ngram_repeat ('{most[0]}' x{most[1]})"

    # 1. Tous les segments sont uniquement des marqueurs/silences
    if all(s.lower().strip() in PURE_MARKER_TEXTS for s in sentences):
        return True, f"only_markers ({len(sentences)} segs)"

    # 2. Phrase entière répétée >3x à l'identique
    sentence_counts = Counter(sentences)
    most_sent = sentence_counts.most_common(1)[0]
    if most_sent[1] > 3:
        return True, f"repeated_sentence ('{most_sent[0][:40]}' x{most_sent[1]})"

    # 3. Mot court (<5 chars) répété >5x
    words = re.findall(r"\w+", full_text)
    if words:
        word_counts = Counter(words)
        most_word = word_counts.most_common(1)[0]
        if most_word[1] > 5 and len(most_word[0]) <= 4:
            return True, f"short_word_repeat ('{most_word[0]}' x{most_word[1]})"
        # Mot quelconque répété >7x
        if most_word[1] > 7:
            return True, f"word_repeat ('{most_word[0]}' x{most_word[1]})"

    # 4. Faible diversité lexicale (ratio mots uniques / total < 0.25 sur >10 mots)
    if len(words) >= 10:
        unique_ratio = len(set(words)) / len(words)
        if unique_ratio < 0.25:
            return True, f"low_diversity ({unique_ratio:.2f})"

    # 4bis. Texte composé majoritairement de fillers (typique hallucination sur vent/moteur)
    if len(words) >= 5:
        if language == "fr":
            fillers = FILLER_WORDS_FR
        elif language == "en":
            fillers = FILLER_WORDS_EN
        else:
            fillers = set()
        if fillers:
            filler_count = sum(1 for w in words if w in fillers)
            filler_ratio = filler_count / len(words)
            # Si >55% fillers ET texte court → halluc probable
            if filler_ratio > 0.55 and len(full_text) < 500:
                return True, f"too_many_fillers ({filler_count}/{len(words)} = {filler_ratio:.0%})"

    # 5. Plusieurs patterns d'hallucination connus présents dans un texte court
    halluc_pattern_count = sum(1 for p in KNOWN_HALLUCINATION_PATTERNS if p in full_text)
    if halluc_pattern_count >= 2 and len(full_text) < 500:
        matched = [p for p in KNOWN_HALLUCINATION_PATTERNS if p in full_text]
        return True, f"halluc_patterns ({', '.join(matched[:3])})"
    # Pattern présent + texte très court
    if halluc_pattern_count >= 1 and len(full_text) < 100:
        matched = [p for p in KNOWN_HALLUCINATION_PATTERNS if p in full_text]
        return True, f"halluc_pattern_short ({matched[0]})"

    # 6. Texte une fois nettoyé des marqueurs/ponctuation = vide
    cleaned = full_text
    for p in PURE_MARKER_TEXTS:
        cleaned = cleaned.replace(p, "")
    for p in KNOWN_HALLUCINATION_PATTERNS:
        cleaned = cleaned.replace(p, "")
    cleaned = re.sub(r"[\s\.\!\?\,\-]+", "", cleaned)
    if not cleaned:
        return True, "only_silence_after_cleaning"

    return False, None


def text_similarity(a, b):
    """Bag-of-words Jaccard simple — entre 0 (rien commun) et 1 (identique)."""
    a_words = set(re.findall(r"\w+", (a or "").lower()))
    b_words = set(re.findall(r"\w+", (b or "").lower()))
    if not a_words and not b_words:
        return 1.0
    if not a_words or not b_words:
        return 0.0
    inter = len(a_words & b_words)
    union = len(a_words | b_words)
    return inter / union if union else 0.0


def compute_flags(file_id, gladia_text, whisper_text, whisper_lang, whisper_segments):
    """Retourne une liste de tuples (flag_type, severity, details_dict).

    Logique : on détecte d'abord si Whisper a halluciné. Si oui, on flag hallucination
    et on traite Whisper comme "vide" pour les autres flags (pas de rescue trompeur).
    """
    flags = []
    g_chars = len((gladia_text or "").strip())
    w_chars = len((whisper_text or "").strip())

    # 0. Détection avancée d'hallucination Whisper (incluant patterns multilingues)
    is_halluc, halluc_reason = detect_hallucination_advanced(whisper_segments or [], language=whisper_lang)
    effective_w_chars = 0 if is_halluc else w_chars  # si halluc, traiter comme vide

    if is_halluc:
        flags.append(("whisper_hallucination", "low",
                      {"reason": halluc_reason,
                       "whisper_chars_raw": w_chars,
                       "whisper_lang": whisper_lang}))

    # 1. whisper_rescue : Gladia vide, Whisper trouve >50 chars NON HALLUCINÉS
    if g_chars == 0 and effective_w_chars > 50:
        flags.append(("whisper_rescue", "high",
                      {"gladia_chars": g_chars, "whisper_chars": effective_w_chars,
                       "whisper_lang": whisper_lang}))
    # 2. gladia_only : Whisper vide ou halluciné, Gladia trouve >50 chars
    elif effective_w_chars == 0 and g_chars > 50:
        flags.append(("gladia_only", "medium",
                      {"gladia_chars": g_chars, "whisper_chars_raw": w_chars,
                       "whisper_hallucinated": is_halluc}))

    # 3. lang_mismatch_whisper_non_fr : Whisper détecte langue ≠ fr (et a trouvé du texte non halluciné)
    if whisper_lang and whisper_lang != "fr" and effective_w_chars > 20:
        flags.append(("lang_mismatch_whisper_non_fr", "high",
                      {"whisper_lang": whisper_lang, "whisper_chars": effective_w_chars}))

    # 4. major_divergence : les deux ont du texte (Whisper non halluciné) mais similarité < 0.5
    if g_chars > 50 and effective_w_chars > 50:
        sim = text_similarity(gladia_text, whisper_text)
        if sim < 0.5:
            flags.append(("major_divergence", "medium",
                          {"jaccard_similarity": round(sim, 3),
                           "gladia_chars": g_chars, "whisper_chars": effective_w_chars}))

    # 5. both_minimal : les 2 ont <20 chars effectifs (Whisper halluciné = vide)
    if g_chars < 20 and effective_w_chars < 20:
        flags.append(("both_minimal", "low",
                      {"gladia_chars": g_chars, "whisper_chars": effective_w_chars,
                       "whisper_hallucinated": is_halluc}))

    return flags


# ─── Match path Whisper → file_id BDD ────────────────────────────
def whisper_path_to_rel(whisper_path):
    """Convertit /lrt/TRANSCRIPT_WHISPER/A/B.json → A/B (rel sans extension)."""
    rel = whisper_path[len(WHISPER_ROOT) + 1:]
    return os.path.splitext(rel)[0]


def whisper_path_to_gladia_path(whisper_path):
    """Trouve le JSON Gladia correspondant."""
    rel = whisper_path_to_rel(whisper_path)
    return os.path.join(GLADIA_ROOT, rel + ".json")


def load_files_index(conn):
    """Charge mapping {rel_no_ext: file_id} depuis la BDD."""
    rows = conn.execute("SELECT id, rel_path FROM files").fetchall()
    idx = {}
    for row in rows:
        rp = row["rel_path"]
        # Normaliser : enlever préfixe RUSHES/, enlever extension
        if rp.startswith("RUSHES/"):
            rp = rp[len("RUSHES/"):]
        rel_no_ext = os.path.splitext(rp)[0]
        idx[rel_no_ext] = row["id"]
    return idx


def parse_gladia_text(gladia_path):
    """Retourne le full_transcript Gladia ou ''."""
    if not os.path.exists(gladia_path):
        return ""
    try:
        with open(gladia_path) as f:
            d = json.load(f)
        return (d.get("result", {}).get("transcription", {}) or {}).get("full_transcript") or ""
    except Exception:
        return ""


def insert_flags(conn, file_id, flags, flag_counts):
    n = 0
    for flag_type, severity, details in flags:
        conn.execute("""
            INSERT INTO transcription.comparison_flag (file_id, flag_type, severity, details_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (file_id, flag_type) DO NOTHING
        """, (file_id, flag_type, severity, json.dumps(details)))
        flag_counts[flag_type] += 1
        n += 1
    return n


# ─── Main ────────────────────────────────────────────────────────
def reflag_only(conn, limit=0):
    """Recalcule uniquement les flags pour les fichiers déjà ingérés (pas de re-parse JSON)."""
    print("[reflag] Mode reflag-only : recalcul flags depuis BDD (pas de re-parse JSON)")

    # Récupère tous les fichiers ayant des utterances Whisper
    file_ids = [r["file_id"] for r in conn.execute(
        "SELECT DISTINCT file_id FROM transcription.whisper_segment ORDER BY file_id"
    ).fetchall()]
    if limit > 0:
        file_ids = file_ids[:limit]
    print(f"[reflag] → {len(file_ids)} fichiers à reflagger")

    # Récupère les rel_path pour Gladia lookup
    file_rel = {}
    if file_ids:
        rows = conn.execute(
            "SELECT id, rel_path FROM files WHERE id = ANY(?)", (file_ids,)
        ).fetchall()
        file_rel = {r["id"]: r["rel_path"] for r in rows}

    n_processed = 0
    n_flags_total = 0
    flag_counts = Counter()

    for i, fid in enumerate(file_ids, 1):
        # Reconstitue les segments depuis BDD
        rows = conn.execute("""
            SELECT segment_idx, start_ms, end_ms, text, language,
                   no_speech_prob, avg_logprob, compression_ratio
            FROM transcription.whisper_segment
            WHERE file_id = ?
            ORDER BY segment_idx
        """, (fid,)).fetchall()
        if not rows:
            continue
        segments = [{
            "start": r["start_ms"] / 1000,
            "end": r["end_ms"] / 1000,
            "text": r["text"],
            "no_speech_prob": r["no_speech_prob"],
            "avg_logprob": r["avg_logprob"],
            "compression_ratio": r["compression_ratio"],
        } for r in rows]
        whisper_lang = rows[0]["language"]
        whisper_text = " ".join(s["text"].strip() for s in segments).strip()

        # Gladia
        rp = file_rel.get(fid, "")
        if rp.startswith("RUSHES/"):
            rp = rp[len("RUSHES/"):]
        gladia_path = os.path.join(GLADIA_ROOT, os.path.splitext(rp)[0] + ".json")
        gladia_text = parse_gladia_text(gladia_path)

        # Calcule nouveaux flags
        flags = compute_flags(fid, gladia_text, whisper_text, whisper_lang, segments)

        # Supprime les anciens flags non résolus
        conn.execute("""
            DELETE FROM transcription.comparison_flag
            WHERE file_id = ? AND resolved_at IS NULL
        """, (fid,))

        # Insère nouveaux flags
        n_flags_total += insert_flags(conn, fid, flags, flag_counts)

        n_processed += 1
        if i % 200 == 0:
            conn.commit()
            print(f"  [{i:>5}/{len(file_ids)}] processed={n_processed} flags={n_flags_total}")

    conn.commit()
    print()
    print("=== REFLAG TERMINÉ ===")
    print(f"Fichiers reflaggés : {n_processed}")
    print(f"Total flags : {n_flags_total}")
    for ft, c in flag_counts.most_common():
        print(f"  {ft:<35}: {c}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--force", action="store_true",
                   help="Re-ingestion même si utterances déjà présentes pour ce file_id")
    p.add_argument("--reflag-only", action="store_true",
                   help="Recalcule uniquement les flags depuis la BDD (pas de re-parse des JSON)")
    args = p.parse_args()

    print(f"[ingest] limit={args.limit} force={args.force} reflag_only={args.reflag_only}")

    with get_db(host=args.host) as conn:
        # Mode --reflag-only : on ne re-parse pas les JSON, on recalcule juste les flags
        if args.reflag_only:
            reflag_only(conn, limit=args.limit)
            return 0

        print("[ingest] Chargement index files...")
        files_idx = load_files_index(conn)
        print(f"[ingest] → {len(files_idx)} files indexés")

        # Liste des file_id déjà ingérés (sauf si --force)
        already_ingested = set()
        if not args.force:
            already_ingested = {r["file_id"] for r in conn.execute(
                "SELECT DISTINCT file_id FROM transcription.whisper_segment"
            ).fetchall()}
            print(f"[ingest] → {len(already_ingested)} file_id déjà ingérés (skip)")

        # Walk Whisper JSONs
        print("[ingest] Scan des JSON Whisper...")
        json_files = []
        for dirpath, _, filenames in os.walk(WHISPER_ROOT):
            for fn in filenames:
                if fn.endswith(".json"):
                    json_files.append(os.path.join(dirpath, fn))
        print(f"[ingest] → {len(json_files)} JSON Whisper trouvés")

        if args.limit > 0:
            json_files = json_files[:args.limit]
            print(f"[ingest] → limité à {len(json_files)} pour test")

        # Stats
        n_inserted = 0
        n_skipped = 0
        n_no_match = 0
        n_flags_total = 0
        flag_counts = Counter()

        for i, jp in enumerate(json_files, 1):
            rel = whisper_path_to_rel(jp)
            file_id = files_idx.get(rel)
            if not file_id:
                n_no_match += 1
                if n_no_match <= 5:
                    print(f"  ⚠️  No match BDD pour {rel}")
                continue
            if file_id in already_ingested:
                n_skipped += 1
                continue

            # Parse Whisper
            try:
                with open(jp) as f:
                    wd = json.load(f)
            except Exception as e:
                print(f"  ❌ JSON invalide {jp}: {e}")
                continue

            whisper_lang = wd.get("language")
            whisper_text = wd.get("text", "")
            segments = wd.get("segments", [])

            # Insert utterances
            for idx, s in enumerate(segments):
                conn.execute("""
                    INSERT INTO transcription.whisper_segment
                      (file_id, segment_idx, start_ms, end_ms, text, language, no_speech_prob, avg_logprob, compression_ratio)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (file_id, segment_idx) DO NOTHING
                """, (
                    file_id, idx,
                    int(round(s["start"] * 1000)),
                    int(round(s["end"] * 1000)),
                    s["text"].strip(),
                    whisper_lang,
                    s.get("no_speech_prob"),
                    s.get("avg_logprob"),
                    s.get("compression_ratio"),
                ))

            # Calcule + insert flags
            gladia_text = parse_gladia_text(whisper_path_to_gladia_path(jp))
            flags = compute_flags(file_id, gladia_text, whisper_text, whisper_lang, segments)
            n_flags_total += insert_flags(conn, file_id, flags, flag_counts)

            n_inserted += 1
            if i % 100 == 0:
                conn.commit()
                print(f"  [{i:>5}/{len(json_files)}] inserted={n_inserted} skipped={n_skipped} no_match={n_no_match} flags={n_flags_total}")

        conn.commit()
        print()
        print("=== INGESTION TERMINÉE ===")
        print(f"Fichiers ingérés    : {n_inserted}")
        print(f"Fichiers skippés    : {n_skipped} (déjà présents)")
        print(f"Fichiers sans match : {n_no_match} (rel_path inconnu en BDD)")
        print(f"Total flags générés : {n_flags_total}")
        for ft, c in flag_counts.most_common():
            print(f"  {ft:<35}: {c}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
