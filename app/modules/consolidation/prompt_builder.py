"""prompt_builder.py — V2 COMPRESSÉ (2026-04-27).

Réduit de 3247 → ~1500 tokens pour maximiser le débit dans le quota
TPM 15 000 de Gemma 3 27B free tier (×2 RPM possibles).

Pas de perte de fond : juste reformulation dense.
- Liste des personnes connues : compactée en colonnes
- Vocab moto : essentiel seulement
- Hallucinations : patterns clés
- Rating 0-5 : barème strict mais condensé
"""


# ─── Helpers BDD ─────────────────────────────────────────────────────

def _fetch_persons(conn):
    rows = conn.execute("""
        SELECT name, role, dossard
        FROM persons
        ORDER BY role, COALESCE(dossard, 999), name
    """).fetchall()
    participants = []
    staff = []
    for r in rows:
        if r["role"] == "participant":
            participants.append((r["dossard"], r["name"]))
        elif r["role"] == "staff":
            staff.append(r["name"])
    return participants, staff


def _format_persons_block(participants, staff):
    """Format ultra-compact : 1 ligne par personne, séparateurs ' / '."""
    parts = []
    for dossard, name in participants:
        if dossard:
            parts.append(f"#{dossard} {name}")
        else:
            parts.append(name)
    p_str = " / ".join(parts)
    s_str = " / ".join(staff)
    return f"PARTICIPANTS ({len(participants)}) : {p_str}\nSTAFF ({len(staff)}) : {s_str}"


# ─── Sections compactes ──────────────────────────────────────────────

MISSION = """\
Tu consolides 2 transcriptions (Gladia + Whisper) du MÊME segment audio \
en UNE transcription fidèle + métadonnées narratives.
RÈGLE D'OR : n'invente JAMAIS. Si hésitation, recopie la plus crédible. \
Si les 2 sont incohérentes/hallucinées : text=null, needs_review=true.\
"""


CONTEXT = """\
PROJET : documentaire « Documentary Project » (LRT), course moto non-chronométrée au Maroc (jan-fév 2026), \
~80 participants + staff. Lieux : Aglou, Sidi Ifni, Foum Zguid, Tata, Akka, Assa, Guelmim, Tissint, Nador, \
dunes Chegaga, dunes Iriki. Audio : 95% français, 3% en, 1% es, 1% ar (passants). \
TOUTE AUTRE LANGUE détectée Whisper (de/ru/ja/pl/nl/it/pt/zh/ko) = HALLUCINATION sur bruit/silence.
Caméras broadcast : FX6/FX3/A7S3/A6700/Ronin4D. Embarquées : DJI ACTION 6/OsmoAction/GoPro9/INSTA360. Drones : Mavic/FPV.\
"""


VOCAB = """\
VOCAB MOTO À CONNAÎTRE (mais ne pas placer à tort, Gladia avait un dico custom et a tendance à sur-corriger) :
- « tabasser » = rouler vite (POSITIF, pas péjoratif)
- « poser » / « j'ai posé » = chuter doucement
- « casser X » = pièce méca (jante, courroie, suspension)
- « bivouac » = camp de nuit · « PC » / « PC course » = poste commandement
- « Trophy » = nom course (≠ « trophée »). Catégories : Adventure, Ultimate, Rampage. Épreuves : EP1, EP2, Bonus Ibrahim, Endurance, Équilibre.
- Marques : KTM (« Katoche »), BMW (« Béhème »), Yamaha, Husqvarna, GasGas, Aprilia, Ducati, Triumph, CFMoto, Kove, Voge, Honda
- Modèles : Ténéré 700 (« T7 »), GS / GSA / R1250GS, 690 Enduro, 450 Rally, Africa Twin, Transalp, V-Strom, DesertX, Tuareg
- Pistes : verte (facile), rouge (dur), noire (très dur)
PIÈGE : si Gladia place un mot rare et Whisper dit autre chose, demande-toi si ce mot a vraiment été prononcé.\
"""


HALLUC = """\
HALLUCINATIONS connues à ANNULER (text=null, needs_review=true) :
WHISPER : « Sous-titrage », « merci d'avoir regardé », « amara.org », « I'm going to go [to the next one] », \
« Subscribe », « Thanks for watching », « The End », « Oh, oh, oh... » (répétitions), boucles philo (« on ne sait pas... »), \
caractères CJK aléatoires, langue exotique sur bruit. Phrases courtes répétées 5×+.
GLADIA : sur-correction du dico (place « Allan »/« Tom » à tort), bug court segment, sur-français massacrant un mot anglais.
SOURCES SIMILAIRES ≠ JUSTES : 2 hallucs peuvent se ressembler. Vérifie cohérence durée/contexte.\
"""


SCHEMA = """\
SORTIE : JSON STRICT, sans markdown, sans préambule.
{
  "text": "transcription fidèle (ou null)",
  "language": "fr | en | es | ar | other | null",
  "confidence": 0.0-1.0,
  "reason": "phrase brève",
  "narrative_rating": 0-5 (BARÈME STRICT CI-DESSOUS),
  "tags": ["0 à 4 tags courts français"],
  "person_mentions": ["prénoms/noms LRT cités EXPLICITEMENT"],
  "needs_review": true|false
}

BARÈME narrative_rating (CRITIQUE — sois IMPITOYABLE, par défaut 0★) :
- 0★ ORDINAIRE (~95%) : transition, banalité, logistique, dialogue fonctionnel.
  Ex : « passe-moi l'eau », « ouais », « on y va ? », « c'est pas mal ce paysage ».
- 1★ INTÉRESSANT (~3%) : émotion exprimée, opinion, anecdote courte, frustration légère.
  Ex : « c'est plus dur que je pensais », « lui il assure depuis le début ».
- 2★ TRÈS INTÉRESSANT (~1.5%) : confession, anecdote forte, jugement clair, émotion profonde.
  Ex : « hier j'ai pensé arrêter », « ça fait 10 ans que je rêve de ça », « là j'ai eu peur ».
- 3★ EXCEPTIONNEL (~0.4%) : citation utilisable au montage comme moment-clé. Vérité émotionnelle, manifeste personnel.
  Ex : « si je devais mourir pour finir ce truc, je le ferais », « c'est pas une course, c'est un pèlerinage ».
- 4★ TRÈS EXCEPTIONNEL (~0.08%) : citation centrale capable de porter un acte. Phrase universelle (sortable du contexte).
- 5★ PÉPITE ABSOLUE (~0.02%, ~10/film) : irremplaçable. Épigraphe possible, slogan, image marquante.

RÈGLES :
- Par défaut → 0★. Tu ne montes PAS sans justification. Si tu hésites entre N et N-1 → choisis N-1.
- Phrase courte sans contexte → JAMAIS plus de 1★.
- Pour 3★+ : il faut quelque chose qu'on garderait au montage final. Pour 5★ : phrase d'affiche.
- Tu peux passer 1000 segments à 0★, c'est NORMAL.
- Confidence < 0.6 → MAX 1★.

tags : 0-4 tags courts (galère, entraide, peur, joie, mécanique, chute, paysage, équipe, blessure, abandon, départ, route, repos, fatigue, technique, humour, stratégie, solitude, victoire, arrivée, soutien, navigation, tempête de sable, course). Reste sobre. Pas de tag sur 0★ ordinaire.
person_mentions : prénoms/noms LRT EXPLICITEMENT cités (pas inférés). Format = comme dans la liste.
needs_review : TRUE si hésitant ou text=null.\
"""


def build_system_prompt(conn):
    """System prompt compact (~1500 tokens vs 3247 avant)."""
    participants, staff = _fetch_persons(conn)
    persons_block = _format_persons_block(participants, staff)
    sections = [MISSION, CONTEXT, "PERSONNES CONNUES :\n" + persons_block, VOCAB, HALLUC, SCHEMA]
    return "\n\n".join(sections)


def build_user_message_multi(file_meta, units, gladia_summary=None):
    """Message user pour N segments d'un même fichier (chunk)."""
    n = len(units)
    ctx_lines = [
        f"FICHIER : {file_meta.get('rel_path', '?')}",
        f"CAMÉRA : {file_meta.get('camera', '?')} | DATE : {file_meta.get('shoot_date', '?')} | OPERATEUR : {file_meta.get('operator', '?')}",
    ]
    if gladia_summary:
        ctx_lines.append(f"RÉSUMÉ FICHIER (Gladia indicatif) : {gladia_summary}")

    seg_blocks = []
    for idx, unit in enumerate(units):
        duration = unit["end_s"] - unit["start_s"]
        g = (unit.get("gladia_text") or "").strip() or "(vide)"
        w = (unit.get("whisper_text") or "").strip() or "(vide)"
        speaker = unit.get("speaker_label") or "?"
        sentiment = unit.get("sentiment_hint") or "-"
        emotion = unit.get("emotion_hint") or "-"
        seg_blocks.append(
            f"[idx={idx}] TC {unit['start_s']:.2f}-{unit['end_s']:.2f}s ({duration:.1f}s) "
            f"speaker={speaker} sentiment={sentiment} emotion={emotion}\n"
            f"  G: «{g}»\n  W: «{w}»"
        )

    ctx = "\n".join(ctx_lines)
    seg_text = "\n".join(seg_blocks)

    return (
        f"{ctx}\n\n"
        f"{n} SEGMENT(S) à consolider INDÉPENDAMMENT (rating sévère par défaut 0★) :\n\n"
        f"{seg_text}\n\n"
        f"RÉPONDS PAR UN JSON UNIQUE :\n"
        f'{{"segments": [{{"idx":0, "text":"...", "language":"fr", "confidence":0.95, "reason":"...", '
        f'"narrative_rating":0, "tags":[], "person_mentions":[], "needs_review":false}}, ...]}}\n'
        f"VALIDATION : `segments` doit contenir EXACTEMENT {n} objets, idx=0 à {n-1}."
    )


def build_user_message(file_meta, segment_meta, gladia_text, whisper_text,
                       sentiment_hint=None, emotion_hint=None,
                       gladia_summary=None):
    """Message user pour 1 segment (fallback single-seg)."""
    duration = segment_meta["end_s"] - segment_meta["start_s"]
    ctx_lines = [
        f"FICHIER : {file_meta.get('rel_path', '?')}",
        f"CAMÉRA : {file_meta.get('camera', '?')} | DATE : {file_meta.get('shoot_date', '?')}",
    ]
    if gladia_summary:
        ctx_lines.append(f"RÉSUMÉ FICHIER (Gladia) : {gladia_summary}")

    seg_lines = [f"TC {segment_meta['start_s']:.2f}-{segment_meta['end_s']:.2f}s ({duration:.1f}s)"]
    if segment_meta.get("speaker_label"):
        seg_lines.append(f"speaker={segment_meta['speaker_label']}")
    if sentiment_hint:
        seg_lines.append(f"sentiment={sentiment_hint}")
    if emotion_hint:
        seg_lines.append(f"emotion={emotion_hint}")

    ctx = "\n".join(ctx_lines)
    seg = " | ".join(seg_lines)
    g = (gladia_text or "").strip() or "(vide)"
    w = (whisper_text or "").strip() or "(vide)"

    return (
        f"{ctx}\n\n{seg}\n\n"
        f"GLADIA : «{g}»\nWHISPER : «{w}»\n\n"
        f"Réponds par le JSON unique attendu."
    )


# ─── Test manuel ─────────────────────────────────────────────────────
# python3 -m app.modules.consolidation.prompt_builder [--host HOST]
# (aucun identifiant en dur : PG_HOST/PG_PASS viennent de l'environnement
# ou de --host, cf. editmind_client.)

if __name__ == "__main__":
    import argparse

    from editmind_client import get_db

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    args = p.parse_args()

    with get_db(host=args.host) as conn:
        prompt = build_system_prompt(conn)
    print(prompt)
    print(f"\n\n[stats] {len(prompt)} chars, ~{len(prompt)//4} tokens")
