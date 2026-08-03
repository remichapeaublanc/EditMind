"""
aggregate_claims.py
─────────────────────────────────────────────────────────────
Recalcule aggregated_confidence pour tous les claims actifs.

Sémantique de l'exception à la règle claims (2_AUDIT.md §D, violation ②) :
la règle du projet est « jamais modifier un claim existant — seulement rejeter ou
remplacer ». Ce script fait pourtant un UPDATE en place sur `aggregated_confidence`
à chaque exécution. C'est assumé : `aggregated_confidence` n'est PAS la valeur
métier du claim (celle-ci reste `value_text`/`value_int`/`value_float`/`value_json`,
jamais touchée ici). C'est un CHAMP DÉRIVÉ — un résumé recalculable à tout moment à
partir des claims frères actifs du même groupe (entity_type, entity_id, claim_type,
value_text), à la manière d'une colonne matérialisée. L'écraser sans créer de
nouveau claim ni de `superseded` est donc sans perte d'information : la même entrée
(source, confidence, status) redonnera toujours le même agrégat. Avant ce portage,
cette exception existait dans les faits (api.py:109 de l'ancien projet) mais n'était
documentée nulle part — c'est cet écart que corrige cet en-tête.

Formule d'agrégation :
- Exclure les claims avec status = 'rejected' ou 'superseded'
- Si au moins un claim a status = 'confirmed' (humain) :
    aggregated_confidence = 1.0 (la validation humaine prime)
- Sinon :
    aggregated_confidence = moyenne pondérée par source_type

Poids par source :
  human            : 1.0
  acoustic         : 0.9
  face_recognition : 0.85
  ocr              : 0.80
  llm_vision       : 0.75
  llm_text         : 0.70
  metadata         : 1.0  (fait brut)

Usage :
  python scripts/claims/aggregate_claims.py
  python scripts/claims/aggregate_claims.py --entity-type file --entity-id 42
  python scripts/claims/aggregate_claims.py --host 192.168.1.100
"""

import argparse

from editmind_client import get_db

# Poids par source_type
SOURCE_WEIGHTS = {
    'human': 1.0,
    'metadata': 1.0,
    'acoustic': 0.9,
    'face_recognition': 0.85,
    'ocr': 0.80,
    'llm_vision': 0.75,
    'llm_text': 0.70,
}
DEFAULT_WEIGHT = 0.5


def aggregate(entity_type=None, entity_id=None, host=None):
    """Recalcule aggregated_confidence sur les claims."""

    with get_db(host=host) as conn:
        # Récupérer les groupes de claims à agréger
        where = "WHERE c.status NOT IN ('rejected', 'superseded')"
        params = []

        if entity_type:
            where += " AND c.entity_type = ?"
            params.append(entity_type)
        if entity_id:
            where += " AND c.entity_id = ?"
            params.append(entity_id)

        groups = conn.execute(f"""
            SELECT entity_type, entity_id, claim_type, value_text
            FROM claims c
            {where}
            GROUP BY entity_type, entity_id, claim_type, value_text
        """, params).fetchall()

        updated = 0

        for g in groups:
            et = g['entity_type']
            eid = g['entity_id']
            ct = g['claim_type']
            vt = g['value_text']

            # Récupérer tous les claims de ce groupe
            claims = conn.execute("""
                SELECT id, confidence, source_type, status
                FROM claims
                WHERE entity_type = ? AND entity_id = ?
                  AND claim_type = ?
                  AND (value_text = ? OR (value_text IS NULL AND ? IS NULL))
                  AND status NOT IN ('rejected', 'superseded')
            """, (et, eid, ct, vt, vt)).fetchall()

            if not claims:
                continue

            # Si au moins un claim est confirmé par un humain → 1.0
            has_confirmed = any(c['status'] == 'confirmed' for c in claims)

            if has_confirmed:
                agg = 1.0
            else:
                # Moyenne pondérée
                total_weight = 0.0
                weighted_sum = 0.0
                for c in claims:
                    w = SOURCE_WEIGHTS.get(c['source_type'], DEFAULT_WEIGHT)
                    weighted_sum += c['confidence'] * w
                    total_weight += w
                agg = round(weighted_sum / total_weight, 4) if total_weight > 0 else 0.0

            # Mettre à jour tous les claims du groupe
            ids = [c['id'] for c in claims]
            for claim_id in ids:
                conn.execute(
                    "UPDATE claims SET aggregated_confidence = ? WHERE id = ?",
                    (agg, claim_id)
                )
                updated += 1

    # Rapport
    print("=" * 50)
    print("Agrégation des claims terminée")
    if entity_type:
        print(f"  Filtre entity_type : {entity_type}")
    if entity_id:
        print(f"  Filtre entity_id   : {entity_id}")
    print(f"  Groupes traités    : {len(groups)}")
    print(f"  Claims mis à jour  : {updated}")
    print("=" * 50)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Recalcule aggregated_confidence des claims')
    parser.add_argument('--entity-type', default=None,
                        help='Filtrer par entity_type (ex: file)')
    parser.add_argument('--entity-id', type=int, default=None,
                        help='Filtrer par entity_id (ex: 42)')
    parser.add_argument('--host', default=None,
                        help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
    args = parser.parse_args()

    aggregate(entity_type=args.entity_type, entity_id=args.entity_id, host=args.host)
