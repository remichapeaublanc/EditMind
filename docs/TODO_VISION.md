# TODO — Module Vision

**Dernière mise à jour** : 2026-08-11 (ouverture du chantier)

Ce fichier suit le module vision uniquement. Le suivi général du projet reste dans
[`TODO.md`](TODO.md).

---

## Pourquoi ce chantier

**EditMind est aveugle.** Il sait qui parle, quand, et parfois où — mais rien de ce qui se passe
à l'image. Conséquence mesurée en base le 2026-08-11 :

| Mesure | Valeur |
|---|---|
| Rushes vidéo indexés | **6 567** (113,9 h, 7,36 To) |
| Rushes **sans aucune voix identifiée** | **4 814 (73 %)** |
| Rushes sans même de parole détectée | 1 377 (21 %) |
| Durée médiane d'un rush | 22 s (moyenne 62 s) |
| Lignes dans `video_frames` | **0** |

Ces 4 814 rushes ne peuvent aujourd'hui être ni retrouvés, ni proposés au montage. C'est la
justification chiffrée du module.

## Les trois fonctions, par ordre de priorité de Rémi

1. **Description visuelle des rushes** — « que se passe-t-il à l'image ». **La priorité.**
   Sans elle, un rush sans parole exploitable est inutilisable.
2. **Lecture des numéros de course et des plaques** — savoir quelles motos et quels véhicules
   sont à l'écran.
3. **Reconnaissance des visages** — indicateur *supplémentaire* pour l'identification des
   personnes. Jamais un appariement automatique : une caméra filme un visage qui ne parle pas, et
   capte des voix hors champ.

---

## Chiffres de référence — à ne pas re-deviner

Établis le 2026-08-11, à réutiliser tels quels dans tout calcul de coût ou de durée.

- **Règle d'échantillonnage retenue** (décision de Rémi) : 1 image par seconde pour les rushes de
  moins de 64 s ; au-delà, **64 images réparties à intervalles égaux** sur toute la durée.
- **Budget total : 196 400 images pour 6 567 appels** — 118 768 images pour les 5 354 rushes
  courts, 77 632 pour les 1 213 rushes longs.
- **Le volume en téraoctets est un leurre** : le coût dépend du nombre d'images envoyées et du
  nombre d'appels, pas des 7,36 To de rushes.
- Les proxies existants (H.264, 720p, 8 bits) suffisent pour la description. Les numéros de
  dossard, eux, avaient besoin de la 4K (voir Phase C).
- **22 familles de caméra** dans le corpus, qui se regroupent en quatre comportements très
  différents à l'image : caméras d'épaule (FX6/FX3/A7S3, ~30 s), embarquées moto (GoPro, DJI
  Action, Insta360, ~3 min), drones, et Ronin stabilisé.

## Ce que la base offre déjà

- Table **`video_frames`** créée mais vide, avec `description`, `detected_objects`, `ocr_texts`,
  `detected_faces`, `visual_embedding` (768 dimensions), `model_used`. **Attention** : elle est
  structurée *par image* (`timestamp_ms`), alors que la fonction 1 produit *une description par
  rush* — voir décision V4.
- `files.vision_status` = `pending` sur les 6 567 rushes.
- **78 personnes ont leur `bib_number`** (dossards 01→78) et **77 leur `license_plate`** : la
  liste blanche et la cible de recoupement de la Phase C existent déjà.
- `persons.reference_face_path` : **0 renseigné** — la Phase D part de zéro.
- `pgvector` est déjà installé et éprouvé (module vocal) : réutilisable tel quel.
- **Le système de claims attend déjà la vision** : `scripts/claims/aggregate_claims.py` déclare
  des poids de confiance pour `face_recognition` (0,85), `ocr` (0,80) et `llm_vision` (0,75), aux
  côtés de `acoustic` (0,9) et `human` (1,0). Un résultat visuel a donc sa place naturelle comme
  *claim* parmi d'autres sources, exactement dans l'esprit « la vision est une aide, pas une
  vérité ». En production seuls `metadata` et `model` existent aujourd'hui.

---

## PHASE 0 — Récupérer l'existant ✅ CLÔTURÉE (2026-08-11)

Le travail vision de l'hiver 2026 a été mené **hors dépôt, sur des Mac**. Le Mac qui portait le
code (M4 Max prêté à Étienne) **a été vendu** : le code est perdu. Décision de Rémi : ne pas s'appuyer
sur ces résultats, repartir sur une base saine.

Ce qui a été tenté, pour mémoire (ne pas refaire à l'identique) :
- **Description** : Qwen2.5-VL-7B 4 bits, Gemma 4 26B, Qwen3-Omni-30B, tous en MLX local.
  Échecs documentés : 32 000 tokens de « !!!!! » sur un modèle 4 bits saturé par 110 k tokens de
  contexte ; kernel panic du M5 Max sur Qwen3-Omni. Abandon le 2026-04-17.
- **Dossards** : YOLOv8 en 4K + OCR Apple Vision + filtres (ratio, liste blanche 01-78,
  multi-rotation pour le 6/9). **10 lectures correctes sur 20 vignettes** — mais portant sur
  seulement **3 dossards distincts issus de 2 rushes**. Jugé trop mince pour servir de base.
  PaddleOCR et EasyOCR avaient été écartés (fragiles sur Apple Silicon).
- **Visages** : jamais commencé.
- Une estimation historique de **~50 000 $** avait fait écarter les API. Elle repose sur des
  hypothèses différentes des nôtres et **doit être refaite** (voir Phase A).

**Fouille exhaustive de l'archive faite le 2026-08-11** (`EditMind_v0_2026-08-01/`, y compris
tout l'historique Git et les archives de sauvegarde) : **aucun poids de modèle, aucun notebook,
aucune image découpée, aucune annotation d'images, aucune donnée faciale**. Trois fichiers seulement
ont survécu, dans `/mnt/system/appdata/EditMind_v0/shared/validation_20260418/` :
`ocr_multi_rotation.csv` (20 détections brutes), `validation_4K_annotated.csv` (20
annotations humaines : dossards réels 51/62/66…) et `validation_4K_final.html` (rapport visuel).
Valeur réelle : quelques minutes de travail humain, utiles éventuellement en Phase C comme point de
comparaison — **rien qui justifie de fonder une architecture dessus**. Chapitre fermé.

---

## ⚠️ ÉTAT AU 2026-08-12 — la V1 tourne mais n'est PAS fiable

La répétition sur 205 rushes a eu lieu dans la nuit du 11 au 12 août. **196 rushes décrits, de
bonne qualité**, mais huit défauts bloquants ou moyens ont été relevés — dont deux files
traitées en séquence au lieu d'être parallèles, un comptage de quota faux par construction, et
des messages d'erreur perdus qui interdiraient tout diagnostic à distance.

**Ne pas lancer la passe complète avant de les avoir traités.** La liste, avec les mesures qui
la fondent, est dans [`TODO_VISION_V1_CORRECTIFS.md`](TODO_VISION_V1_CORRECTIFS.md).

---

## PHASE A — Trancher où tourne le calcul ⭐ **EN COURS — priorité immédiate**

**Objectif** : décider, sur preuves et non sur intuition, laquelle des trois hypothèses permet de
décrire correctement un rush. C'est ce qui manquait la dernière fois : il n'existait aucune façon
de mesurer, donc aucune façon de comparer ni de savoir si on progressait.

**Périmètre volontairement réduit** : 5 rushes, fonction 1 uniquement.

### A.1 — Constituer le jeu de test
- [ ] Rémi choisit **4 à 5 rushes qu'il reconnaît immédiatement**, couvrant les familles de
      caméra (épaule, embarquée moto, drone, Ronin) et incluant au moins un rush **sans parole**
- [ ] Pour chacun, Rémi écrit en 2-3 lignes **ce qu'il attendrait comme description** — c'est la
      référence contre laquelle les trois modèles seront jugés

### A.2 — Outillage commun (indépendant du modèle retenu)
- [ ] `scripts/vision/extract_frames.py` — applique la règle d'échantillonnage, depuis les
      proxies, via ffmpeg. Brique commune aux trois fonctions
- [ ] `scripts/vision/describe.py --backend {fireworks,google,local}` — **même prompt, mêmes
      images** pour les trois. Journalise le temps, le nombre de tokens et le coût de chaque appel
- [ ] Sortie comparative lisible côte à côte (les 3 descriptions d'un même rush l'une sous l'autre)

### A.3 — Les trois candidats
- [ ] **Local via oMLX** — modèle de vision récent, pas le Qwen2.5-VL 4 bits de l'an dernier.
      Contrainte connue : rester sous ~78 k tokens de contexte (au-delà, effondrement mesuré)
- [ ] **Google via le forfait de Rémi** — ⚠️ **il faut d'abord établir quels modèles de vision
      sont réellement accessibles et à quelles limites de débit** (Rémi doit vérifier son compte)
- [ ] **Fireworks** — sert d'**étalon de qualité** : même s'il est trop cher pour traiter les
      6 567 rushes, il indique ce qu'on perd en choisissant moins cher. Coût du test sur 5 rushes :
      quelques dizaines de centimes

### A.4 — Critères de décision, fixés AVANT de regarder les résultats
Pour chaque rush et chaque modèle :
1. **Exactitude** — la description dit-elle vrai ? Compter les affirmations fausses
2. **Utilité** — permettrait-elle de retrouver ce plan dans six mois ?
3. **Coût et durée extrapolés** aux 6 567 rushes, à partir des mesures réelles

Règle d'arrêt : un modèle qui produit **une seule hallucination sur 5 rushes** est écarté pour la
production (c'est précisément ce qui a fait échouer la tentative précédente). Entre deux modèles
sans hallucination, on prend le moins cher.

### A.5 — Livrable
- [x] Tableau comparatif chiffré (voir résultats ci-dessous)
- [ ] **Décision V1 à trancher par Rémi**

### Résultats mesurés (2026-08-11, 35 appels, 7 rushes, banc `scripts/vision/bench_description.py`)

**Manche à l'aveugle** (prompt nu : « Décris ce que tu vois dans cette vidéo. »)

| Modèle | Longueur moy. | Temps moy. | Timecodes |
|---|---|---|---|
| Gemma 4 31B | 1 219 car. | 32 s | non |
| Gemini 3.6 Flash | 958 car. | 52 s | **oui, spontanément** |
| Gemini 3.5 Flash Lite | 363 car. | 39 s | non |

→ **Flash Lite éliminé** : une seule phrase sur certains rushes, inexploitable pour indexer.

**Manche guidée** (contexte du tournage + métadonnées vérifiées)

| Modèle | Longueur moy. | Temps moy. | Timecodes |
|---|---|---|---|
| Gemini 3.6 Flash | 2 040 car. | 49 s | 10 à 50 par rush |
| Gemma 4 31B | 1 539 car. | 57 s | **6 à 26 par rush** |

**Les trois corrections visées ont toutes porté** :
1. **Gemma produit des timecodes dès qu'on les demande** — sa seule faiblesse disparaît.
2. **Confusion caméra corrigée** : les deux rushes au Ronin 4D, décrits comme des vues de drone
   à l'aveugle, ne le sont plus par aucun des deux modèles.
3. **Heure de la journée corrigée** : le rush de 18:57 devient « soir »/« crépuscule », celui de
   08:26 devient « matin » (Gemini affirmait « fin de journée » à l'aveugle).

### Découverte majeure — la lecture des dossards est quasi résolue au passage

Sur `A003C0002` (Ronin 4D, plage brumeuse), **Gemini 3.6 Flash lit 5 numéros avec leur timecode**,
sans qu'on lui ait donné la moindre liste. Vérification croisée par trois sources indépendantes :

| Dossard lu | Vérification | Verdict |
|---|---|---|
| **62**, **66** | annotations manuelles d'Étienne (avril 2026) sur ce même rush | ✅ exacts |
| **08** | décrit « Suzuki jaune/grise » — la base dit `8 = SUZUKI 800 DE` | ✅ corroboré |
| **26** | décrit « Ducati DesertX » — la base dit `26 = DUCATI Desert X Rally`, **seule Ducati des 78 pilotes**, et Ducati **ne figurait pas** dans la liste de marques du prompt | ✅ corroboré, non devinable |
| **53** | `53 = YAMAHA XTZ 690` existe ; le modèle a lui-même signalé « lecture incertaine » | ✅ prudence correcte |

Conséquence : **la Phase C pourrait être absorbée par la Phase A**. La chaîne à deux étages
(détection YOLO puis OCR) qui avait échoué tout l'hiver n'est peut-être pas nécessaire. À
confirmer sur un échantillon plus large avant d'y renoncer.

### Le coût réel, enfin chiffré

Mesuré : 4 062 tokens d'entrée et 1 682 de sortie (raisonnement compris) par rush.
Projeté sur les 6 567 rushes → 15,9 M tokens d'entrée, 11,0 M de sortie.

| Option | Coût | Durée | Qualité |
|---|---|---|---|
| **Gemma 4 31B** (API gratuite) | **0 €** | ~36 h | bonne |
| **Gemini 3.6 Flash**, tarif différé (batch) | **~53 $** | différé | **la meilleure** |
| Gemini 3.6 Flash, tarif standard | ~107 $ | 328 jours en gratuit | la meilleure |

**L'estimation historique de ~50 000 $ qui avait fait écarter les API était fausse d'un facteur
mille.** Elle reposait sur d'autres hypothèses (pas d'échantillonnage à 64 images, pas de
résolution basse, tarifs d'une autre époque).

### Le son n'apporte rien à la description — mesuré, pas supposé

Deux manches supplémentaires : Gemini avec la bande son, et Gemma avec la transcription EditMind
injectée dans le prompt (Gemma, via l'API, ne peut rien entendre).

**Étalon de bruit d'abord** : un rush avait perdu sa piste audio au réencodage. Sa manche « avec
son » a donc rejoué **exactement la même entrée muette** — et a produit une réponse **15 % plus
courte**. Tout écart de longueur inférieur à ~15 % est donc du bruit, pas un effet.

| Variante | Coût en tokens | Effet sur la longueur | Dossards lus |
|---|---|---|---|
| Gemini + bande son | **×2 à ×4** | −15 à −35 % (une hausse à +21 %) | **identiques** |
| Gemma + transcription | +15 à +150 % | dans le bruit, sauf un cas à +87 % | **identiques** |

**Aucun des deux ne change la lecture des dossards** — mêmes numéros, y compris le même faux 53.
Et à la lecture, aucun des deux n'apporte d'information visuelle nouvelle : la substance est la
même. **Aucun modèle n'a confondu « entendu » et « vu »** : le garde-fou explicite du prompt a
tenu.

**Conclusion d'architecture** : garder la description visuelle et la transcription **séparées**,
et les croiser au moment de la recherche. EditMind possède déjà la parole, dûment consolidée et
attribuée ; la réinjecter dans le prompt de vision est un coût pur. Répond aussi à la question
« Gemma pourrait-il être le modèle à tout faire ? » — lui donner la transcription ne comble pas
son écart avec Gemini, car cet écart est dans la **lecture de l'image**, que le texte ne corrige
pas.

### La qualité du proxy ne change pas la description, mais change la lecture du texte

Même modèle (Gemma), même prompt, mêmes 7 rushes, deux jeux de proxies : HEVC 720p à
**17,5 Mbit/s** contre H.264 720p à **3,6 Mbit/s**.

- **Longueur** : −6 % en moyenne, écarts individuels de −38 % à +20 % **sans direction
  cohérente** → dans le bruit (±15 %), donc aucun effet.
- **Timecodes** : présents dans les deux, en nombre comparable.
- **Lecture des petits détails** : **là, l'écart est net.** Sur `A003C0002` (le seul rush avec
  vérité terrain), le proxy compressé fait lire **68 « lecture incertaine, pourrait être 88 »** à
  la place du **66**, ajoute un faux **00**, et perd le mot « Demo Event » sur le maillot ainsi
  que l'identification « Suzuki ». Le proxy de qualité lit **08, 62, 66** sans hésitation.

**Conséquence pour l'architecture** : deux besoins distincts, deux traitements.
1. **Description générale** → un proxy léger suffit (2-3 Mbit/s), ce qui allège massivement
   l'envoi.
2. **Lecture des dossards** → demande de la définition, pas seulement du débit : même à
   17,5 Mbit/s en 720p, personne n'a lu le 16 ni le 75. Ce sera une passe ciblée en haute
   définition, sur une sélection de rushes.

*Réserve : un seul rush dispose d'une vérité terrain. Le signal est cohérent mais repose sur une
observation.*

### Envoyer du 4K à Gemma n'apporte rien — testé, pas supposé

Puisqu'on envoie des **images** à Gemma, on contrôle leur définition : on peut donc les extraire
des originaux 4K plutôt que des proxies. Deux manches, une seule variable changée (le témoin est
indispensable : sans lui, un gain viendrait peut-être du budget de tokens, pas de la source).

| Manche | Source | Images | Tokens/image | Dossards lus sur `A003C0002` |
|---|---|---|---|---|
| référence | proxy 720p | 64 | 66 | **08, 62, 66** |
| témoin | proxy 720p | 32 | 280 | **08, 62, 66** + « Demo Event » |
| essai | **original 4K** | 32 | 280 | **08, 62, 66** |

**Aucun gain, ni par la source ni par le budget de tokens.** Les trois configurations lisent
exactement les mêmes numéros, et la manche 4K perd même le texte « Demo Event » que le témoin
720p avait su lire. Vérifié que les images envoyées faisaient bien 3840×2160 (0,19 Mo pièce) :
le résultat nul n'est pas un défaut de montage.

**Ce que ça veut dire** : le plafond de Gemma sur les petits textes est **dans le modèle, pas
dans les pixels qu'on lui donne**. Sa tour visuelle ramène l'image à une représentation interne
fixe ; la nourrir mieux ne l'aide pas.

**Il y a donc un plancher mais pas de plafond utile.** En dessous d'un certain débit (le proxy
H.264 à 3,6 Mbit/s), la lecture se dégrade — 66 devient 68. Au-dessus d'un bon 720p, plus rien
ne s'améliore. **Un proxy 720p correct est exactement le bon réglage**, et les 17,5 Mbit/s
actuels sont du gaspillage.

Contraintes rencontrées, à retenir : 64 images 4K pèsent 20 Mo, soit pile la limite d'envoi en
ligne ; et à 280 tokens par image, 64 images dépassent le plafond de 16 000 tokens/minute. D'où
les 32 images de ce test.

### ⭐ Horodater chaque image corrige les timecodes des rushes longs

**Le problème.** Gemma reçoit des images sans aucune information de temps (l'API n'envoie que
des octets, jamais un nom de fichier). Il en déduit donc un espacement — juste quand les images
sont rapprochées, très faux quand elles sont espacées. Sur un rush de 10 min 44, il a décrit
l'intégralité du contenu en l'étiquetant **00:00, 00:01, 00:02**, en précisant même croire
n'avoir reçu « qu'un court segment du rush ».

**Le correctif.** Insérer un texte `[MM:SS]` **avant chaque image** dans la requête, et le
déclarer dans la consigne (« ces instants sont mesurés, pas approximatifs »).

**Mesure** — 3 rushes longs × 2 conditions × **3 tirages** (la répétition est indispensable : une
même configuration donnait 4,8 s puis 2,2 s d'espacement déduit) :

| Rush | Durée | Sans horodatage | **Avec horodatage** |
|---|---|---|---|
| `20260205_A7siii9323` | 644 s | −100 %, −88 %, −94 % | **+1 %, +1 %, +1 %** |
| `A003C0002` | 307 s | −39 %, −71 %, −39 % | **−1 %, −1 %, −3 %** |
| `DJI_20260206135722` | 374 s | −39 %, −39 %, −39 % | **−1 %, −1 %, −1 %** |

**Aucun recouvrement entre les deux distributions**, sur 18 appels. Le nombre de repères
temporels augmente aussi fortement : de 8-11 à **32-47** sur `A003C0002`, soit quatre fois plus
de granularité.

Vérifié en lisant les textes : le modèle **ancre** ses observations sur les instants fournis
(« À [00:07], on distingue le numéro 66 »), avec des valeurs qui tombent sur les multiples réels
de l'échantillonnage. Il ne recopie pas les étiquettes.

**Portée** : ne concerne que les **1 213 rushes de plus de 64 s**. Les 5 354 rushes courts sont
échantillonnés à 1 image/seconde et leurs timecodes étaient déjà justes — vérifié sur 4 rushes.

### Ce que la grille de réglages a vraiment établi

Grille à budget de tokens constant sur `A003C0002`, de 12 à 192 images, aux deux poids par image.

- **Gemma n'expose que deux poids par image**, pas cinq : `LOW` = 66 tokens, tout le reste
  (`MEDIUM`, `HIGH`, défaut) = **258**, `ULTRA_HIGH` refusé. Les cinq paliers documentés
  (70/140/280/560/1120) ne sont pas accessibles par cette API.
- **Aucun réglage ne se détache sur les dossards** : 7 configurations sur 8 lisent les mêmes
  trois numéros. Multiplier les images par seize ne change rien. **Zéro dossard affirmé à tort**
  sur les 8 configurations — la prudence du modèle est fiable.
- **Toutes les configurations décrivent l'intégralité du rush**, y compris celle à 12 images.
  Douze images suffisent à couvrir le contenu d'un rush de 5 minutes.
- Le nombre d'images (pas le poids par image) influençait la justesse du temps — mais ce point
  devient sans objet une fois les images horodatées.

### Erreurs de méthode commises et corrigées (à ne pas refaire)

Quatre conclusions ont été annoncées puis démenties, toutes par la même cause : **une mesure par
expression régulière, sans lecture du texte**.

1. « 10 % de couverture » — c'était l'échelle de temps, pas la couverture ; le contenu était complet.
2. « Les deux manches à 64 images divergent » — l'extraction ignorait le mot « Fin » écrit en clair.
3. « Le poids par image fausse le temps » — c'était le nombre d'images, les deux étant confondus
   dans la grille.
4. « 40 images à 258 tokens est le meilleur réglage » — c'était le plus myope, et le dossard
   supplémentaire qu'il trouvait était du bruit non répliqué.

**Règles retenues** : lire au moins un texte complet avant d'annoncer un résultat ; donner la
mesure brute à côté de la conclusion ; répéter chaque condition avant de comparer ; ne jamais
filtrer la sortie d'un test avec `grep` (un `grep` sans correspondance masque les erreurs **et**
fait échouer le lot).

### Piège d'exécution : délai d'expiration et blocage silencieux

Un appel s'est figé **21 minutes** — processus vivant, 0 % de processeur, connexion TCP établie,
aucune donnée. Cause : `timeout=1800` sur les requêtes, là où un appel prend 40 à 80 s. La
logique de reprise existait mais restait inatteignable. **Ramené à 240 s.**

À retenir pour la boucle autonome du serveur : un processus vivant n'est pas un processus qui
travaille. Il faut un délai d'expiration court **et** un journal horodaté à chaque étape, pour
qu'un regard sur la date du dernier écrit suffise à dire si ça avance.

### Le temps de traitement est dominé par l'envoi, pas par le modèle

| Exécution | Appels | Total | Appels au modèle | Envoi / extraction |
|---|---|---|---|---|
| à l'aveugle (1re, tout à envoyer) | 21 | 23,4 min | 14,3 min | **9,1 min** |
| guidée (fichiers déjà chez Google) | 14 | **12,5 min** | 12,4 min | **0 min** |
| avec le son (tout à réexpédier) | 10 | 17,4 min | 10,8 min | **6,6 min** |

L'appel lui-même ne passe que de 49 à 56 s avec le son (+15 %) : **c'est le téléversement qui
double le temps**. Projeté sur 113,9 h de rushes :

| Chemin | Données à envoyer |
|---|---|
| Proxies à 17,5 Mbit/s (ceux de Rémi) | ~900 Go |
| Proxies à 3,6 Mbit/s | ~185 Go |
| **Gemma — images extraites en local** | **~21 Go** |

Gemma n'envoie que 64 images compressées par rush : **10 à 40 fois moins de données** que
l'envoi de la vidéo entière à Gemini. Un avantage logistique réel, à mettre en face de sa qualité
légèrement inférieure.

### Précision de lecture des dossards, contre la vérité terrain de Rémi

Vérité humaine sur `A003C0002` (lue sur l'original 4K) : **08, 16, 26, 62, 66, 75**.

| Manche | Modèle | Lus | Justes | Faux | Précision |
|---|---|---|---|---|---|
| à l'aveugle | Gemini 3.6 Flash | 08, 62, 66, 26 | 4 | 0 | **100 %** |
| guidée | Gemini 3.6 Flash | + **53** | 4 | 1 | 80 % |
| à l'aveugle / guidée | Gemma 4 31B | 08, 62, 66 | 3 | 0 | 100 % |

**Demander explicitement les dossards coûte de la précision** : le seul numéro inventé de tout le
test n'apparaît qu'en mode guidé — sans qu'on ait donné la moindre liste. Le modèle l'avait
toutefois signalé « lecture incertaine » : ne retenir que les lectures affirmées ramène la
précision à 100 %. Personne n'a lu le 16 ni le 75, que Rémi lui-même qualifie d'incertain et de
difficile — plafond probable du 720p réduit à 66 tokens par image.

---

## PHASE B — Industrialiser la description *(après la décision V1)*

- [ ] Trancher V4 (où stocker une description qui porte sur un rush entier)
- [ ] Chaîne de traitement par lots, reprenable après interruption, qui avance rush par rush et
      met `files.vision_status` à jour
- [ ] Si l'option Google est retenue : **le traitement doit tourner sur le NAS**, en envoyant au
      compte-gouttes pour respecter les limites de débit, sur plusieurs jours
- [ ] Empreintes sémantiques des descriptions (`visual_embedding`) pour la recherche
- [ ] Passe complète sur les 6 567 rushes, en commençant par les **4 814 sans voix identifiée**
      (le gain le plus fort)
- [ ] Écran de contrôle : voir les descriptions produites, en signaler une fausse

## PHASE C — Numéros de course et plaques *(après B)*

- [ ] Comparer, sur le même jeu de test, la chaîne à deux étages (détection puis OCR) et un
      modèle de vision récent en lecture directe. Les modèles de 2026 lisent bien mieux le texte
      qu'en avril — si l'un y arrive seul, toute une chaîne disparaît
- [ ] Réutiliser les acquis : liste blanche des dossards 01-78, filtre multi-rotation (6↔9),
      filtre de forme anti-hallucination
- [ ] Extraction depuis les **originaux 4K** (les dossards de moins de 50 px restaient illisibles)
- [ ] Recoupement automatique avec `persons.bib_number` et `persons.license_plate`

## PHASE D — Visages *(le plus tard)*

Architecturalement, c'est **le module vocal avec un autre capteur** : empreintes, regroupement,
validation humaine. Réutiliser ses leçons — dont celle-ci, mesurée le 2026-08-09 : une
identification automatique fiable à 99 % n'est **pas** atteignable sur ce matériau. Cadrage de
Rémi (« une aide, pas une vérité ») à tenir fermement.

- [ ] Constituer les visages de référence (`persons.reference_face_path` est vide)
- [ ] Empreintes faciales + regroupement, sur le modèle du module vocal
- [ ] Croisement **non automatique** avec l'identification vocale, comme indice supplémentaire

---

## Décisions à trancher

| # | Décision | Enjeu | Statut |
|---|---|---|---|
| **V1** | Où tourne le calcul : Fireworks, Google, ou local oMLX | Coût, durée, qualité. Tout en dépend | ⏳ **Objet de la Phase A** |
| **V2** | Le prompt demande-t-il la description seule, ou description + numéros ? | Mélanger les tâches a peut-être contribué aux hallucinations passées. Par défaut : **description seule** | ⏳ À trancher en A |
| **V3** | Images tirées des proxies 720p ou des originaux 4K | Proxies pour la description, 4K nécessaire pour les dossards | ⏳ Proposé : proxies en A, 4K en C |
| **V4** | Où stocker une description qui porte sur un rush entier | `video_frames` est structurée par image, pas par rush. Colonne sur `files` ? nouvelle table ? | ⏳ À trancher en B |
| **V5** | Ordre de traitement de la passe complète | Proposé : les 4 814 rushes sans voix identifiée d'abord | ⏳ À trancher en B |

---

## Journal

**2026-08-11** — Ouverture du chantier. État des lieux chiffré en base, archéologie des
tentatives précédentes (perdues avec le Mac vendu), Phase 0 clôturée sur décision de Rémi. Plan en
quatre phases arrêté, priorité donnée à la description visuelle.

---

## RÉGLAGES DE PRODUCTION VALIDÉS LE 2026-08-12 (soir)

### Gemma — prompt v5, validé par Rémi

Fichier : `scripts/vision/prompt_v5_complet.txt`. Gabarit complet (contexte + métadonnées du rush
+ consigne), champs substitués par rush : `{camera} {camera_type} {date_reelle} {heure_reelle}
{phase} {duree_s}`.

Ce qui a été retiré du prompt de production précédent, sans perte mesurée : le déroulé jour par
jour de l'événement, la liste des dix marques de motos, les quatre catégories de cylindrée, la
mention de fiabilité de l'heure, et la phrase « ces informations sont vérifiées ». 470 mots → 300.

**La phrase qui fait la différence**, et elle est de Rémi :

> « Si tu repère des motos, il y a très certainement des numéros ou du texte visible, tu dois
> autant que possible me les donner. »

Mesuré sur 6 rushes dont la vérité terrain est vérifiée à l'œil, **deux tirages par condition** :

| | numéros réels trouvés (union de 2 tirages) | valeurs inventées |
|---|---|---|
| v4 (« tu peux me les donner ») | 5 / 7 | 0 |
| **v5 (« il y a très certainement… tu dois »)** | **7 / 7** | **0** |

Le gain n'est pas du bruit : sur `VID_20260201_075154.mp4`, v4 ne voyait jamais le 21 sur deux
tirages, v5 le trouve dans les deux.

**Pourquoi cette formulation n'induit PAS d'hallucination**, alors que le prompt Gemini spécialisé
en produisait (O'NEAL, EXAN, TRIUMPH sur des rushes qui n'en portaient pas) : elle est
**conditionnée à la présence de motos** (« si tu repères des motos »). Elle n'amorce pas dans le
vide. Le prompt Gemini, lui, demandait de tout relever sans condition — d'où des marques
plausibles fabriquées. La nuance est fine et elle est décisive : **conditionner l'attente, ne
jamais la poser d'emblée.**

### Le bruit entre deux exécutions identiques — à connaître avant toute comparaison

Deux exécutions du MÊME prompt, sur les MÊMES images, avec le MÊME modèle, ont donné
**5 numéros puis 3**. L'écart entre deux tirages identiques est donc **plus grand que l'écart
mesuré entre deux prompts différents**. Toute comparaison de prompts sur un seul tirage mesure
du hasard. Règle : **au moins deux tirages par condition avant de conclure quoi que ce soit sur
la lecture des numéros.**

### Deux passes et union des lectures — documenté, mis de côté

L'union de trois tirages retrouvait les 6 numéros du corpus de test alors qu'aucun tirage seul
n'en avait plus de 5. Deux passes avec union des lectures augmenteraient donc mécaniquement la
détection, qui est la priorité n°1 du produit.

**Écarté pour l'instant** (décision de Rémi, 2026-08-12) : le budget est de 5 jours pour traiter
les 6 567 rushes, et une seconde passe doublerait le temps. Restreindre la seconde passe aux
rushes où la première a vu un numéro ne garantit rien — un rush dont la première passe n'a rien
vu est justement celui où une seconde passe aurait de la valeur.

**Mais le parallélisme change ce calcul.** Débit observé : 68 rushes/h, soit un rush toutes les
53 s, alors qu'un appel Gemma dure 41,6 s en moyenne — le goulot est le **fil consommateur
unique**, pas le quota. Le plafond réel est le TPM : 64 images × 66 jetons + marge ≈ 5 700 jetons
par requête, soit **2,8 requêtes par minute sous les 16 000 jetons/minute**, soit ~168 rushes/h.
Il y a donc de la marge pour **deux fils consommateurs Gemma**, ce qui approcherait le plafond
TPM et doublerait le débit — rendant deux passes réalisables dans le même budget de 5 jours.

Reste la question de la fusion, non tranchée : deux analyses du même rush avec le même moteur et
la même version de prompt violeraient la contrainte `UNIQUE (file_id, moteur, prompt_version)`.
Deux pistes : suffixer la version (`v5-passe1`, `v5-passe2`) et fusionner les observations à la
lecture, ou garder les deux descriptions et n'unir que les `vision_observations`.
