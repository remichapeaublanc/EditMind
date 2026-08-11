# scripts/analysis — mesures sur les données réelles

Scripts d'**analyse**, pas de production. Tous en **lecture seule** sauf
`detacher_rattachements.py`, qui écrit et demande `--apply`.

Ils ont servi à établir les seuils du module vocal en août 2026. Ils sont conservés
parce que chaque chiffre cité dans `docs/ARCHITECTURE.md` §5 doit pouvoir être
recalculé — c'est la seule protection contre les affirmations qui dérivent.

Lancement (depuis le NAS, le container a numpy et l'accès base) :

```bash
rsync -a scripts/analysis/ root@192.168.1.100:/mnt/system/appdata/EditMind/data/analysis/
ssh root@192.168.1.100 "docker exec editmind python /data/analysis/<script>.py"
```

Les résultats s'écrivent à côté, en JSON ou CSV.

| Script | Question à laquelle il répond |
|---|---|
| `stats_seuils.py` | Distribution des distances entre empreintes, simulation du rattachement au plus proche ancrage |
| `stats_grille.py` | Table de décision seuil × écart, et projection sur les voix inconnues |
| `stats_duree.py` | Fiabilité des empreintes selon la durée de parole |
| `stats_orphelins.py` | **Le test décisif** : que se passe-t-il quand la personne n'a aucune voix de référence (protocole « retirer toute la personne ») |
| `stats_pollution.py` | Les segments courts polluent-ils les voix de référence |
| `calibration_vocale.py` | Courbe de calibration : à quelle ressemblance est-on sûr, à partir de quand ne l'est-on plus |
| `calibration_qualite.py` | Effet d'un filtre de qualité appliqué aussi aux voix de référence |
| `calibration_poids*.py` | Ce que vaut chaque signal du score composite, et les poids appris |
| `analyze_candidate_scores.py` | Matrice complète (voix × personne) des 5 sous-scores |
| `detacher_rattachements.py` | **Écrit en base.** Libère les voix sans identité d'un groupe validé, pour qu'une nouvelle règle puisse les réexaminer |

## Deux pièges à connaître avant de relancer quoi que ce soit

**La fuite statistique.** Quand on compare une voix à la personne à qui elle est déjà
attribuée, il faut recalculer la référence de cette personne **sans cette voix**.
Sinon le score est gonflé. Tous les scripts ici appliquent ce protocole.

**Le signal « même fichier » se trahit lui-même.** Sur la vérité terrain, la personne
testée est forcément « déjà identifiée dans ce fichier » — par la voix qu'on teste.
Mesuré : 2 753 vrais couples sur 2 753 avaient ce signal à 1. Toute mesure qui l'utilise
sans précaution surestime le score composite (94,8 % annoncés contre 89,8 % réels).
En production le problème ne se pose pas : la voix scorée n'a pas encore de nom.
