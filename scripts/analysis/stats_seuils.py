#!/usr/bin/env python3
"""
Analyse statistique complete des seuils vocaux d'EditMind.

Aucune ecriture en base. Lecture seule. Sortie : JSON + texte sur stdout.

Verite terrain = les voix portant un person_id (decisions humaines passees).
Ces etiquettes peuvent contenir des erreurs : tous les chiffres produits ici
sont conditionnels a leur exactitude. C'est dit dans le rapport.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import psycopg2

DSN = dict(
    host=os.environ.get("PG_HOST", "EditMind_DB"),
    port=int(os.environ.get("PG_PORT", "5432")),
    dbname=os.environ.get("PG_DB", "editmind"),
    user=os.environ.get("PG_USER", "editmind_user"),
    password=os.environ["PG_PASS"],
)

OUT = "/data/analysis/stats_seuils.json"


def parse_vec(txt):
    return np.fromstring(txt.strip()[1:-1], sep=",", dtype=np.float64)


def l2(X):
    n = np.linalg.norm(X, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return X / n


def pct(a, qs=(0, 1, 5, 10, 25, 50, 75, 90, 95, 99, 100)):
    if len(a) == 0:
        return {}
    return {f"p{q}": round(float(np.percentile(a, q)), 4) for q in qs}


def main():
    conn = psycopg2.connect(**DSN)
    cur = conn.cursor()

    # ---------- controle prealable : un seul modele d'empreinte ? ----------
    cur.execute("""
        SELECT COALESCE(embedding_model, 'NULL'), COUNT(*)
        FROM speakers WHERE acoustic_embedding IS NOT NULL
        GROUP BY 1 ORDER BY 2 DESC
    """)
    models = cur.fetchall()

    # ---------- chargement ----------
    cur.execute("""
        SELECT id, person_id, file_id, acoustic_embedding::text
        FROM speakers
        WHERE person_id IS NOT NULL AND NOT is_noise AND acoustic_embedding IS NOT NULL
        ORDER BY id
    """)
    rows = cur.fetchall()
    ids = np.array([r[0] for r in rows])
    pers = np.array([r[1] for r in rows])
    files = np.array([r[2] if r[2] is not None else -1 for r in rows])
    X = l2(np.vstack([parse_vec(r[3]) for r in rows]))

    cur.execute("""
        SELECT s.id, s.file_id, s.acoustic_embedding::text
        FROM speakers s
        WHERE s.person_id IS NULL AND NOT s.is_noise AND s.acoustic_embedding IS NOT NULL
        ORDER BY s.id
    """)
    urows = cur.fetchall()
    U = l2(np.vstack([parse_vec(r[2]) for r in urows]))

    # appartenance a un cluster valide, pour la simulation "grain cluster"
    cur.execute("""
        SELECT m.speaker_id, m.cluster_id
        FROM speaker_cluster_members m
        JOIN speaker_clusters sc ON sc.id = m.cluster_id
        WHERE sc.status = 'validated' AND sc.person_id IS NOT NULL
    """)
    spk2cl = dict(cur.fetchall())
    conn.close()

    report = {
        "verite_terrain": {
            "voix_etiquetees": int(len(ids)),
            "personnes": int(len(set(pers.tolist()))),
            "dimension_empreinte": int(X.shape[1]),
            "modeles_empreinte": [[m, int(n)] for m, n in models],
            "voix_inconnues_avec_empreinte": int(len(U)),
        }
    }

    # =====================================================================
    # A. Distribution des distances par paires (intra-personne / inter-personnes)
    # =====================================================================
    D = 1.0 - (X @ X.T)
    iu = np.triu_indices(len(ids), k=1)
    d_all = D[iu]
    same_p = pers[iu[0]] == pers[iu[1]]
    same_f = files[iu[0]] == files[iu[1]]

    intra_all = d_all[same_p]
    intra_xf = d_all[same_p & ~same_f]   # meme personne, fichiers differents (cas reel)
    inter = d_all[~same_p]

    report["A_distances"] = {
        "n_paires_total": int(len(d_all)),
        "n_intra_personne": int(len(intra_all)),
        "n_intra_personne_fichiers_differents": int(len(intra_xf)),
        "n_inter_personnes": int(len(inter)),
        "percentiles_intra_toutes": pct(intra_all),
        "percentiles_intra_fichiers_differents": pct(intra_xf),
        "percentiles_inter": pct(inter),
    }

    # balayage de seuils : precision d'un critere purement par paires
    sweep = []
    for t in np.arange(0.10, 0.66, 0.01):
        tp = int((intra_xf <= t).sum())
        fp = int((inter <= t).sum())
        sweep.append({
            "seuil": round(float(t), 2),
            "paires_meme_personne_capturees": tp,
            "rappel_pct": round(100.0 * tp / max(len(intra_xf), 1), 2),
            "paires_personnes_differentes_capturees": fp,
            "taux_faux_positifs_pct": round(100.0 * fp / max(len(inter), 1), 4),
            "precision_pct": round(100.0 * tp / max(tp + fp, 1), 2),
        })
    report["A_balayage_paires"] = sweep

    # =====================================================================
    # B. Simulation de la regle operationnelle (ancrage le plus proche)
    #    Protocole "leave-one-file-out" : l'ancre de la personne est calculee
    #    SANS aucune voix du fichier de la voix testee. Sinon le score est
    #    artificiellement gonfle (la meme prise de son des deux cotes).
    # =====================================================================
    uniq_p = sorted(set(pers.tolist()))
    p_idx = {p: np.where(pers == p)[0] for p in uniq_p}

    def _mean(idx):
        c = X[idx].mean(axis=0)
        n = np.linalg.norm(c)
        return c / n if n else None

    def _medoid(idx):
        sub = X[idx]
        dd = 1.0 - (sub @ sub.T)
        return sub[int(np.argmin(dd.mean(axis=1)))]

    def _decide(d_vec, owners, true_p):
        """Meilleur ancrage + marge avec le meilleur ancrage d'une AUTRE personne."""
        j = int(np.argmin(d_vec))
        best_d, best_p = float(d_vec[j]), int(owners[j])
        other = d_vec[owners != best_p]
        gap = (float(other.min()) - best_d) if len(other) else 2.0
        return best_d, best_p == true_p, gap

    def sim_person_anchor(mode):
        """Ancre = une empreinte de reference par personne. mode: 'mean' ou 'medoid'."""
        build = _mean if mode == "mean" else _medoid
        base = {p: build(p_idx[p]) for p in uniq_p}
        owners = np.array(uniq_p)
        A = np.vstack([base[p] for p in uniq_p])
        col = {p: k for k, p in enumerate(uniq_p)}
        cache = {}
        res = []
        for i in range(len(ids)):
            p, fi = int(pers[i]), files[i]
            key = (p, int(fi))
            if key not in cache:
                idx = p_idx[p][files[p_idx[p]] != fi]
                cache[key] = build(idx) if len(idx) else None
            a = cache[key]
            d = 1.0 - (A @ X[i])
            if a is None:
                d[col[p]] = 2.0          # personne sans ancre hors de ce fichier
            else:
                d[col[p]] = 1.0 - float(a @ X[i])
            res.append(_decide(d, owners, p))
        return res

    def sim_cluster_anchor():
        """Ancres = centroides des clusters valides (le grain reel de la Phase A)."""
        cl_members = defaultdict(list)
        for i in range(len(ids)):
            c = spk2cl.get(int(ids[i]))
            if c is not None:
                cl_members[c].append(i)
        cl_ids = sorted(cl_members)
        owners = np.array([int(pers[cl_members[c][0]]) for c in cl_ids])
        A = np.vstack([_mean(cl_members[c]) for c in cl_ids])
        col = {c: k for k, c in enumerate(cl_ids)}
        by_file = defaultdict(set)          # fichier -> clusters a recalculer
        for c, mem in cl_members.items():
            for j in mem:
                by_file[int(files[j])].add(c)
        cache = {}
        res = []
        for i in range(len(ids)):
            if int(ids[i]) not in spk2cl:
                continue                     # voix hors cluster valide : pas de cas a simuler
            fi, p = int(files[i]), int(pers[i])
            d = 1.0 - (A @ X[i])
            for c in by_file.get(fi, ()):
                key = (c, fi)
                if key not in cache:
                    mem2 = [j for j in cl_members[c] if files[j] != fi]
                    cache[key] = _mean(mem2) if mem2 else None
                a = cache[key]
                d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
            res.append(_decide(d, owners, p))
        return res

    def summarize(res, label):
        d = np.array([r[0] for r in res])
        ok = np.array([bool(r[1]) for r in res])
        gap = np.array([r[2] for r in res])
        cum, bins = [], []
        for t in np.arange(0.20, 0.66, 0.02):
            m = d <= t
            n = int(m.sum())
            cum.append({
                "seuil": round(float(t), 2),
                "voix_rattachees": n,
                "couverture_pct": round(100.0 * n / len(d), 2),
                "correctes": int(ok[m].sum()),
                "precision_pct": round(100.0 * ok[m].sum() / max(n, 1), 2),
            })
        edges = [0.0, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.42, 0.45, 0.50, 0.60, 2.0]
        for a, b in zip(edges[:-1], edges[1:]):
            m = (d >= a) & (d < b)
            n = int(m.sum())
            bins.append({
                "tranche": f"[{a:.2f}, {b:.2f})",
                "voix": n,
                "correctes": int(ok[m].sum()),
                "precision_pct": round(100.0 * ok[m].sum() / max(n, 1), 2) if n else None,
            })
        # effet de la marge avec le 2e meilleur ancrage
        marges = []
        for g in (0.0, 0.02, 0.05, 0.08, 0.10):
            m = (d <= 0.42) & (gap >= g)
            n = int(m.sum())
            marges.append({
                "marge_min": g, "voix": n,
                "precision_pct": round(100.0 * ok[m].sum() / max(n, 1), 2) if n else None,
            })
        return {
            "label": label,
            "n_voix_testees": int(len(d)),
            "percentiles_distance_au_meilleur_ancrage": pct(d),
            "cumulatif_par_seuil": cum,
            "par_tranche_de_distance": bins,
            "effet_de_la_marge_au_seuil_042": marges,
        }

    report["B1_ancre_personne_moyenne"] = summarize(sim_person_anchor("mean"), "ancre = centroide moyen de la personne")
    report["B2_ancre_personne_medoide"] = summarize(sim_person_anchor("medoid"), "ancre = medoide de la personne")
    report["B3_ancre_cluster"] = summarize(sim_cluster_anchor(), "ancre = centroide de cluster valide (grain reel Phase A)")

    # =====================================================================
    # C. Projection sur les voix inconnues
    # =====================================================================
    C = []
    for p in uniq_p:
        sub = X[p_idx[p]]
        c = sub.mean(axis=0)
        n = np.linalg.norm(c)
        C.append(c / n if n else c)
    C = np.vstack(C)
    DU = 1.0 - (U @ C.T)
    du = DU.min(axis=1)
    proj = []
    prec_map = {r["seuil"]: r["precision_pct"] for r in report["B1_ancre_personne_moyenne"]["cumulatif_par_seuil"]}
    for t in np.arange(0.20, 0.66, 0.02):
        t = round(float(t), 2)
        n = int((du <= t).sum())
        pr = prec_map.get(t)
        proj.append({
            "seuil": t,
            "voix_inconnues_rattachees": n,
            "pct_du_stock_inconnu": round(100.0 * n / len(du), 2),
            "precision_attendue_pct": pr,
            "erreurs_attendues": round(n * (100 - pr) / 100.0, 1) if pr is not None else None,
        })
    report["C_projection_voix_inconnues"] = {
        "stock_inconnu": int(len(du)),
        "percentiles_distance_au_plus_proche": pct(du),
        "par_seuil": proj,
    }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    json.dump(report, sys.stdout, indent=1, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
