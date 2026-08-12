# Module Vision — défauts de la V1 et correctifs à faire

**Établi le 2026-08-12** au lendemain de la répétition sur 205 rushes.
Suivi général du module : [`TODO_VISION.md`](TODO_VISION.md). Mesures et réglages :
même fichier, section « Résultats mesurés ».

**Objectif** : rendre la V1 **fiable et autonome** avant de la lancer sur les 6 567 rushes,
sans supervision, pendant une semaine.

## Ce que la répétition a produit

| | Résultat |
|---|---|
| Rushes traités par Gemma | **196 sur 205** |
| Échecs Gemma | 2 (ffmpeg) |
| Jobs restés bloqués en `en_cours` | **7** (à l'arrêt du worker) |
| Contre-analyses Gemini | 3 réussies, **6 en échec** |
| Coût mesuré (Gemma) | 3 653 tokens d'entrée + 1 311 de sortie par rush |
| Projection 6 567 rushes | ~24 M tokens d'entrée, ~8,6 M de sortie — **gratuit** |
| Débit observé | **75 à 100 rushes/heure** (relevé par Rémi avant la nuit) |

Sur le fond, **la qualité est jugée bonne** par Rémi sur les rushes qu'il a relus, et Gemini
lit effectivement mieux les numéros que Gemma — cas réel vérifié à l'œil sur
`VID_20260130_110050.mp4`, où Gemini trouve un dossard de plus.

---

## ❶ Gravité haute — bloquants pour une passe autonome

### 1.1 Les deux files sont traitées en séquence, pas en parallèle
`worker.py` parcourt les moteurs dans l'ordre `(gemma, gemini)` et **s'arrête au premier qui a
du travail** (`for moteur in cfg.moteurs: … if job: break`). La file Gemma n'étant jamais vide,
**Gemini n'est atteint qu'à la toute fin**. Sur 205 rushes c'est anecdotique ; sur 6 567, toute
la contre-analyse serait repoussée après plusieurs jours de traitement.

→ **Un fil consommateur par moteur**, chacun avec son propre limiteur de débit. Les quotas sont
indépendants, les appels peuvent se recouvrir.

### 1.2 Le comptage de quota a dépassé la limite Google
Le tableau de bord Google indique **24 appels pour 20 autorisés** le 11 août. Notre compteur
part de la table `vision_quota`, qui ne connaît que **nos** appels — or les essais de la journée
avaient déjà entamé le quota réel. Le compteur redémarre donc à zéro sur une base déjà consommée.

→ Deux pistes à évaluer : interroger périodiquement l'API pour connaître l'état réel (à
vérifier : les en-têtes `x-ratelimit-*` n'étaient **pas** renvoyés sur la requête testée), ou
garder une marge de sécurité et comptabiliser aussi les erreurs 429 comme des appels consommés.
**Ne pas se contenter du compteur local** : il est faux par construction dès qu'un appel a lieu
hors du worker.

### 1.3 Le message d'erreur réel est perdu
Les 6 échecs Gemini n'ont pour trace que « échec après 5 tentatives ». L'enveloppe de reprise
avale l'erreur HTTP d'origine. Sans elle, aucun diagnostic à distance n'est possible — et Rémi
sera absent une semaine.

→ Conserver le **dernier message d'erreur réel** (code HTTP et corps tronqué) dans
`vision_jobs.erreur`, en plus du compte de tentatives.

### 1.4 Les jobs restent bloqués en `en_cours` à l'arrêt
7 jobs sont restés `en_cours` quand le worker s'est arrêté. La reprise ne s'exécute **qu'au
démarrage** et seulement au-delà de 30 minutes.

→ Libérer les jobs en cours à l'arrêt propre (le code d'`arret_propre` existe, il ne couvre pas
ce cas), et laisser le filet des 30 minutes pour les arrêts brutaux.

### 1.5 Les deux échecs Gemma sont reproductibles
`DJI_20260207173431_0026_D_R06.MP4` et `DJI_20260207171156_0014_D_R06.MP4` (OsmoAction, carte
SD_Card_03 d'Étienne) échouent à l'extraction ffmpeg, et **retombent en erreur après relance** —
ce n'est donc pas un incident passager mais un défaut de lecture de ces fichiers.

→ Diagnostiquer le format exact de ces deux fichiers avant la passe complète : s'ils
représentent une famille (même caméra, même carte), ils pourraient être des centaines.

---

## ❷ Gravité moyenne — qualité des données produites

### 2.1 La réponse est moins détaillée que le raisonnement du modèle
Vérifié sur `VID_20260131_220915_10_003.mp4` (archive `6397/gemma-4-31b-it_20260811-232859.json`).
La partie anglaise du JSON est le **raisonnement interne** de Gemma (`thought: true`), pas une
seconde description. Mais elle est **plus fine que la réponse** : elle découpe les trois
premières minutes en cinq intervalles là où la réponse française n'en fait qu'un
(« [00:02] à [03:01] »), et elle justifie ses déductions (« un SSV vu l'arceau de sécurité et la
disposition des sièges » → réduit à « probablement un SSV »).

→ **Ne pas exploiter le raisonnement** : son format n'est garanti par rien et peut disparaître
d'une version à l'autre. **Demander la granularité voulue dans le prompt**, et vérifier sur les
mêmes rushes que la réponse cesse de compresser.

### 2.2 Le résumé global n'est pas systématique et n'est stocké nulle part
Certaines réponses ouvrent par une phrase de synthèse (« La vidéo est filmée depuis l'intérieur
d'un véhicule tout-terrain… ») qui **n'apparaît dans aucun segment** — elle est perdue à
l'affichage. Et le modèle ne la produit pas à chaque fois.

→ **Demander explicitement un résumé global** en tête de réponse, et lui donner sa place :
colonne dédiée sur `vision_analyses`, affichée en tête du dépliage. C'est aussi le texte le plus
utile à indexer pour la recherche.

### 2.3 Les numéros à 3 chiffres ne sont pas des dossards
Découverte de Rémi, impossible à anticiper : les valeurs à 3 chiffres (005, 006) sont des
**plaques d'une autre course**, portées par d'anciennes motos présentes le jour de l'arrivée.
Les dossards du Documentary Project ne font que **deux chiffres, de 01 à 78**.

→ Restreindre la plage de plausibilité à **2 chiffres**. Les valeurs à 3 chiffres ne doivent ni
déclencher de contre-analyse, ni être résolues vers une personne. `int("005") = 5` passe
aujourd'hui la liste blanche et se résout vers le pilote n° 5 — **c'est une fausse
identification en base**, à vérifier et corriger sur les analyses déjà produites.

### 2.4 La détection du doute est peut-être trop étroite
La règle de contre-analyse ne retient que les lectures marquées `incertain`, détectées par une
liste de mots (« incertain », « probable », « peut-être », « semble »…). Si les modèles
expriment le doute autrement, la file Gemini reste vide à tort.

→ Relever dans les 205 réponses réelles **les formulations de doute effectivement employées**
et élargir la liste en conséquence. À mesurer, pas à deviner.

---

## ❸ Gravité faible — confort de lecture

### 3.1 Le nettoyage des timecodes reste incomplet
Le motif de `vision_resultats.html` rate encore des formes réelles : `* **00:02 – 00:05**`
(tiret demi-cadratin, puce en tête), `**[00:00] - [00:07]** :`, `à [00:12]** :`.

→ Élargir le motif en le **calibrant sur les 205 réponses réelles**, pas sur des exemples
inventés — et vérifier en comptant combien de segments contiennent encore un timecode après
nettoyage.

### 3.2 Calibrer la barre de progression sur le débit réel
Le débit observé (75 à 100 rushes/heure) doit servir de repère à l'estimation du temps restant,
en complément de la mesure glissante.

---

## Questions ouvertes, à trancher par l'expérience

**Quelle source vidéo pour Gemini ?** Gemini reçoit un fichier vidéo, pas des images extraites.
**À vérifier dans le code** : lui envoie-t-on le proxy compressé ou l'original ? On a mesuré que
la compression dégrade la lecture des petits détails — si c'est le proxy, Gemini travaille
handicapé sur le seul critère où il est meilleur que Gemma.

**Faut-il donner le même prompt à Gemini ?** Aujourd'hui oui. Hypothèse de Rémi à tester : le
lancer **sans le contexte guidé** produirait une lecture plus indépendante, donc plus
complémentaire — le contexte améliore la description mais peut enfermer dans un biais de
confirmation. Mesuré une fois déjà : le mode guidé a produit le seul dossard inventé du corpus
de test.

---

## Ce qui va bien et n'a pas besoin d'être touché

- La séparation en deux containers : quatre redémarrages de l'application web pendant que le
  worker tournait, sans aucune interruption du traitement.
- L'extraction VAAPI (1,5×) et la bascule de méthode selon la durée.
- L'horodatage des images : les timecodes restent justes à 1 %.
- Le nettoyage des images après analyse (69 Go évités).
- Le coût : la passe complète sur Gemma reste **gratuite**.
- L'interface : les deux pages fonctionnent, les sept défauts d'affichage relevés hier soir sont
  corrigés et vérifiés dans le navigateur.
