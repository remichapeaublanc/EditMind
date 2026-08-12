# Module Vision — défauts de la V1 et correctifs à faire

**Établi le 2026-08-12** au lendemain de la répétition sur 205 rushes.
Suivi général du module : [`TODO_VISION.md`](TODO_VISION.md). Mesures et réglages :
même fichier, section « Résultats mesurés ».

**Objectif** : rendre la V1 **fiable et autonome** avant de la lancer sur les 6 567 rushes,
sans supervision, pendant une semaine.

---

## ÉTAT AU 2026-08-12 (fin de journée) — corrigés, et ce qui reste

Commits `0bb7c0b` (boucle + analyseur) et `fbc5c08` (interface).

| Défaut | État |
|---|---|
| 1.1 Files traitées en séquence | ✅ Une file et des fils par moteur. Vérifié en marche : les deux progressent de front. |
| 1.2 Comptage de quota faux | ✅ Tout appel parti est compté. Vérifié : 7 appels Gemini envoyés, 7 comptés. **Sans marge** — le 429 fait autorité. |
| 1.3 Message d'erreur perdu | ✅ Premier échec réel remonté : « HTTP 503, high demand » au lieu de « échec après 5 tentatives ». |
| 1.4 Tâches bloquées en `en_cours` | ✅ Suivi dès la prise, SIGTERM branché, `stop_grace_period` 120 s, récupération toutes les 10 min. Les 7 bloquées ont été récupérées automatiquement au premier démarrage. |
| 1.5 Deux échecs ffmpeg reproductibles | ✅ **Élucidé** : fichiers de 0,44 s et 0,06 s, pas une caméra défaillante. 56 rushes < 1 s dans le corpus → statut `ignore` (migration 009). |
| 2.1 Réponse moins détaillée que le raisonnement | ⏳ Non traité — dépend de l'expérience « prompt v2 », voir plus bas. |
| 2.2 Résumé global perdu | ✅ Colonne `resume` (migration 008) + `extraire_resume()`. **81 vrais résumés sur 198** (voir la correction de mesure ci-dessous). |
| 2.3 Numéros à 3 chiffres | ✅ Plausibilité à 2 chiffres ; les 8 fausses identifications sont parties ; les lectures écartées alimentent la file Gemini. |
| 2.4 Détection du doute trop étroite | ✅ Bug de fenêtre corrigé + vocabulaire relevé sur le corpus. 6 → 13 lectures douteuses. |
| 3.1 Nettoyage des timecodes | ✅ Motif calibré sur les 1 484 segments : **610 sales → 0**. |
| 3.2 Barre de progression | ✅ Débit et temps restant affichés par moteur. |
| ❶ Échec silencieux compté comme succès | ✅ Archive d'abord, validation ensuite : `finishReason != STOP` ou texte vide = échec. |
| ❷ Résumé jeté sur 185/198 | ✅ Voir 2.2 — le chiffre réel était surestimé, correction ci-dessous. |
| ❸ 13 rushes à un seul segment | ✅ Séparateur « à » et dièses Markdown ajoutés. 912 segments portent une plage complète, +14 segments récupérés. |
| ❹ Doute : vocabulaire + fenêtre | ✅ Voir 2.4. |
| ❺ Quota compté seulement en cas de succès | ✅ Voir 1.2. |
| ❻ Images non purgées en cas d'échec | ✅ **Doctrine inversée** : on garde toutes les images 720p (vignettes + réemploi). Place vérifiée : 1,8 To libre. |
| ❼ 28 observations sur un même rush | ✅ Conservées volontairement : chaque apparition horodatée est ce qu'on veut pour répondre à « où ». |
| ❽ Arrêt à 02:54 non élucidé | ✅ **Il n'y a pas eu d'arrêt** : Gemma a vidé sa file à 02:54 et le worker est passé à Gemini jusqu'à 04:11. C'était le défaut 1.1 en train de se produire. |

### Correction de mesure à retenir

J'ai annoncé successivement **93-97 %**, puis **102**, puis **81** descriptions portant un résumé
global. Les deux premiers chiffres étaient faux, et le premier a été donné à Rémi avant
vérification. La cause : « de la prose avant le premier timecode » comptait aussi
« Voici la description des rushes de tournage : », qui n'apprend rien. Le discriminant retenu est
l'ouverture — une annonce parle **de la description**, un résumé parle **de la vidéo**.

**Chiffre à retenir : 81 résumés sur 198 (41 %).** C'est ce qui rend l'expérience 6.2 (demander
le résumé dans le prompt) nettement plus intéressante qu'il n'y paraissait.

### Défauts trouvés pendant les correctifs, non listés jusqu'ici

- **Horodatage recalculé au lieu d'être mesuré.** `_parties()` estimait l'instant de chaque image
  par `durée × (k+0,5)/n`, alors que la méthode `fps=1` les produit à t = 0, 1, 2… s et que ffmpeg
  rend souvent **une image de moins que demandé (47 rushes courts sur 106)** en numérotant à
  partir de 1. Dérive bornée à ~1 s, rushes courts uniquement — mais l'horodatage est ce qui a
  fait tomber l'erreur de timecode à 1 %, autant qu'il soit exact.
- **Un 429 ne dit pas la même chose selon la limite touchée.** Ranger Gemma pour la journée parce
  qu'il a dépassé ses 16 000 tokens/minute aurait arrêté toute la passe 24 h.
- **Le statut `ignore` n'existait pas en base** : la contrainte `CHECK` l'aurait refusé à
  l'exécution (migration 009).
- **Gemini structure ses réponses en titres Markdown** (`### **00:02 - 01:25 : …**`), que Gemma
  n'emploie pas — non reconnus comme blocs horodatés.

### Ce qui reste ouvert

1. **Expérience « Gemini spécialisé »** (le plus important) — aujourd'hui Gemini reçoit
   exactement la même matière que Gemma, donc sa contre-analyse ne peut que répéter. À mesurer :
   inventaire des proxies existants, coût d'un proxy 720p HEVC en `hevc_vaapi`, prompt spécialisé
   sur les numéros et inscriptions, comparaison à trois branches dans la limite de 20 appels/jour.
2. **Expérience « résumé dans le prompt »** — l'exiger le rend-il systématique, ou détourne-t-il
   l'attention du modèle ? Presque gratuit (Gemma a 14 400 appels/jour).
3. **Le chemin 429 n'a pas pu être éprouvé en conditions réelles** : aucun 429 n'est survenu
   pendant les tests, et je n'ai pas voulu brûler du quota pour en provoquer un.
4. **Vérifier comment Google compte réellement** : un 429 refusé consomme-t-il du quota, et la
   remise à zéro est-elle bien à minuit Pacifique ? Une journée de relevé contre le tableau de
   bord tranchera.

---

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

---

## Défauts supplémentaires trouvés par l'audit de l'agent externe (2026-08-12)

Audit en lecture seule sur les 199 analyses et leurs archives JSON. Chaque point ci-dessous
porte sa mesure.

### ❶ Un échec silencieux enregistré comme succès — **le plus grave**
Le rush **3082** a reçu `finishReason: PROHIBITED_CONTENT` et un contenu vide. Le worker
n'inspecte **jamais** `finishReason` : il a écrit une description de **0 caractère**, marqué le
job `fait` et `files.vision_status='fait'`. Vérifié en base.

Sur 199 réponses, une seule est concernée — mais le trou de validation rend **invisible** tout
blocage futur. Sur 6 567 rushes sans supervision, des dizaines de rushes pourraient être
comptés traités sans l'être.

→ Traiter comme un échec toute réponse dont `finishReason != STOP` ou dont le texte est vide.

### ❷ Le résumé global est jeté sur 185 descriptions sur 198
Bien plus massif que je ne le pensais : `decouper_segments` ne garde que ce qui suit le premier
timecode, et **185 descriptions commencent par une ligne de prose non horodatée** qui disparaît
donc entièrement. Ce n'est pas un cas isolé, c'est le comportement dominant.

### ❸ 13 rushes n'ont qu'un seul segment : les timecodes sont en milieu de phrase
Le motif de découpe est ancré en début de ligne. Une formulation comme
« *De [00:01] à [02:11], la caméra effectue…* » produit **un seul segment** et la plage réelle
est perdue pour la recherche. 13 rushes sur 199 (6,5 %).

Et la granularité générale est **très en deçà** de ce que les mesures promettaient : médiane de
**4 segments** par rush, moyenne 5-6, là où le test annonçait 25 à 47 repères. À rapprocher du
défaut 2.1 (le modèle compresse).

### ❹ La détection du doute rate des formulations réelles — et a un bug de fenêtre
Deux problèmes distincts, tous deux vérifiés sur les textes produits :
- **Vocabulaire trop étroit** : les modèles écrivent « flou », « légèrement floue »,
  « partiellement visible », « aperçoit partiellement », « brumeux » — **aucun n'est dans la
  liste**. 14 lectures marquées `affirme` portent en réalité un signal de doute.
- **Bug de fenêtre** : « *le numéro 76 semble être lisible* » est classé `affirme` alors que
  « semble » **est** dans la liste — la phrase isolée par `_phrase_contenant` ne contient pas le
  mot. Il faut analyser au niveau de la ligne, pas de la phrase découpée.

Bilan : 138 `affirme` pour seulement 6 `incertain`. La file Gemini est donc vide **à tort**.

### ❺ Le compteur de quota n'incrémente qu'en cas de succès — voilà les 24 appels pour 20
`comptabiliser_quota` n'est appelé qu'après une réponse 200. Les 6 échecs Gemini ont consommé
**jusqu'à 5 appels réels chacun** sans jamais être comptés. C'est l'explication du dépassement
constaté sur le tableau de bord Google, et elle est plus simple que l'hypothèse d'un compteur
mal remis à zéro.

→ Compter **tout appel parti**, y compris ceux qui échouent. Un 429 consomme du quota.

### ❻ Les images ne sont pas purgées en cas d'échec
13 dossiers `images/` subsistent (~885 fichiers) : 7 jobs bloqués, 6 échecs Gemini, 2 vides. Le
choix de conserver les images en cas d'échec était délibéré (éviter une réextraction), mais rien
ne les nettoie une fois le job définitivement abandonné.

### ❼ Une observation répétée 28 fois sur un même rush
Le rush **266** porte 28 fois le dossard 08 (Participant C), de 36 s à 658 s. Le regroupement
de l'interface l'affiche en une pastille, mais **la base stocke 28 lignes**. À trancher : est-ce
le comportement voulu (chaque apparition horodatée) ou faut-il regrouper à l'écriture ?

### ❽ Débit réel et projection
Mesuré sur la plage saine 00:02→02:54 : **68 rushes/heure**, soit environ **4 jours** pour les
6 567 rushes. Appel Gemma : 41,6 s en moyenne (médiane 36 s, maximum 234 s). Appel Gemini :
10,8 s. Coût projeté : ~32,6 M de tokens, **gratuit**, mais qui viendra buter sur le plafond de
tokens par minute.

**Et un point non élucidé** : le traitement s'est arrêté à 02:54. La cause n'est pas comprise —
à rapprocher du passage inexpliqué de `vision_controle` à `arrete` observé la veille, pour
lequel une trace a été ajoutée.

### Ce que l'audit confirme comme sain
199 analyses pour 199 archives JSON, **aucun doublon**, aucune troncature par dépassement de
tokens, aucun segment vide, aucun timecode aberrant (un seul dépasse la durée, de 2,5 s), et
**aucune lecture affirmée hors de la plage 1-78**. La partie anglaise du JSON est bien le
raisonnement, correctement écartée.

---

## RÉSULTATS DES DEUX EXPÉRIENCES (2026-08-12, soir)

Résultats bruts conservés sur le NAS : `/data/vision/_experience/` (Gemini, 8 appels) et
`/data/vision/_experience_resume/` (Gemma, 20 appels). Un `.json` complet et un `.txt` lisible
par appel.

### Expérience 1 — Gemini spécialisé sur vidéo native

Trois branches sur 4 rushes : (a) l'existant en base, (b) nouveau proxy HEVC 720p qp=6,
(c) proxy H.264 existant. Branches (b) et (c) avec le prompt spécialisé
(`scripts/vision/prompt_gemini_specialise.txt`).

**Le prompt spécialisé est le vrai gain, et il est massif.** Gemma ne produisait que des numéros
de course ; Gemini spécialisé rend en plus les marques (SUZUKI, TRIUMPH, Africa Twin, Ténéré,
ACERBIS, EXAN, O'NEAL, IXON), les inscriptions de vêtements et d'oriflammes (DEMO EVENT, TROPHY),
les plaques d'immatriculation, et **où** chaque élément est écrit sur la machine ou le pilote.

**Le nouveau proxy n'a PAS montré d'avantage net.** Sur 4 rushes : 38 lignes de lecture en (b)
contre 34 en (c), et **les mêmes ensembles de numéros sur 3 rushes sur 4**. Le seul écart porte
sur le rush 96, où les deux branches se contredisent (b : « 47 certain » et plaque
« EE ??? FF incertain, format italien » ; c : « 77 probable » et plaque « DD-789-EE (France),
certain »). Échantillon trop petit pour trancher — mais assez pour dire que le ré-encodage
n'est pas la priorité.

**Deux alertes.** Les deux branches affirment « certain » des valeurs hors de la plage 01-78 :
**79** (rush 1480), plus **105** et **106** — ces dernières étant les plaques d'une autre course
déjà connues. La liste blanche appliquée EN SORTIE les écarte : c'est la preuve qu'elle doit
rester. Et deux lectures de plaque marquées « certain » se contredisent d'une branche à l'autre :
un « certain » de Gemini n'est pas une garantie.

### Expérience 2 — Demander le résumé dans le prompt

20 rushes étalés de 1 s à 35 min, réanalysés par Gemma avec un paragraphe supplémentaire
demandant une phrase de synthèse. Images déjà sur disque, aucune ré-extraction.

| | v1 (actuel) | v2 (avec demande de résumé) |
|---|---|---|
| Résumés | 8 / 20 (40 %) | **20 / 20 (100 %)** |
| Segments | 185 | **255 (+38 %)** |
| Lectures de dossards | 16 | 8 |
| Longueur de description | — | +7 % |

Les deux premiers gains sont nets et vont dans le sens du produit : un résumé systématique et
une granularité en hausse de 38 %, c'est exactement ce qui rend un rush retrouvable.

**La division par deux des lectures de dossards demande une nuance.** Contrôle sur le rush 2430 :
v1 écrivait « le numéro **76** semble être lisible », v2 écrit « le numéro de course sur la moto
**n'est pas lisible** ». Ce n'est pas une omission, c'est un refus assumé — possiblement plus
honnête. Sans vérité terrain on ne peut pas dire laquelle des deux versions a raison.

En pratique la perte est peu coûteuse : les lectures de Gemma servent surtout à **alimenter la
file de contre-analyse**, or celle-ci est déjà saturée par le plafond de 20 appels/jour de
Gemini. La description, elle, est le produit principal.

### Un défaut d'analyseur découvert par cette mesure

La chute annoncée était d'abord **16 → 1**. Vérification faite sur le texte complet : le modèle
avait écrit « le numéro de course "25" est visible » — c'est le motif d'extraction qui ne voyait
ni les mots intercalés (« numéro DE COURSE 25 ») ni les guillemets autour du chiffre, alors qu'il
gérait le gras. Corrigé, la chute réelle est **16 → 8**, et la production y gagne :
217 → 223 observations, 191 → 197 identifications.

---

## CLÔTURE — 2026-08-12 au soir : la V1 est en production

**Tous les défauts listés dans ce document sont corrigés**, plus onze autres découverts en
chemin. La passe complète tourne sur les 6 500 rushes à **100 rushes/heure, zéro échec**.

Ce fichier reste comme trace du diagnostic. L'état de référence du module — réglages de
production, quotas, prompts — vit désormais dans `ARCHITECTURE.md` §5 et dans le journal de
`CLAUDE.md` racine.

### Les défauts découverts pendant les correctifs, qui ne figuraient pas ci-dessus

- **`MEDIA_RESOLUTION_LOW` appliqué à Gemini.** Réglage choisi pour Gemma, dont le plafond de
  16 000 jetons/minute l'impose ; Gemini en accepte 125 000. Bridé, il ne lisait ni une plaque ni
  une rangée de dossards en arrière-plan. En `HIGH` : 4× plus de détail par image, et les deux
  deviennent lisibles. **C'était le vrai verrou, pas la qualité du proxy.**
- **Un 429 ne dit pas la même chose selon la limite touchée.** Ranger Gemma pour la journée parce
  qu'il a dépassé ses jetons par minute aurait arrêté toute la passe 24 h.
- **Le plafond de sortie à 4 000 jetons tronquait les rushes longs** (`finishReason=MAX_TOKENS`).
  Porté à 8 192 pour le worker ; le banc d'essai garde 4 000, valeur sous laquelle toute la
  campagne de mesures a été menée.
- **`video_metadata.fps` retiré « pour laisser Gemini choisir »** : il choisit 1 image/seconde, ce
  qui rend un rush de 35 minutes structurellement impossible (556 000 jetons demandés pour 125 000
  autorisés). La cadence est désormais calculée pour tenir sous 120 000.
- **Le motif d'extraction des plaques** exigeait la valeur immédiatement après le mot-clé, alors
  que le modèle écrit « plaque d'immatriculation **lisible :** "CC-456-DD" ». Zéro plaque n'était
  extraite. Après correction : 14 extraites, 6 pilotes identifiés.
- **La comparaison des plaques était exacte** alors que la base stocke des tirets et que les
  modèles lisent des espaces — aucune ne pouvait correspondre.
- **`reparse.py` portait sa propre copie de `resoudre_personne`**, restée en comparaison exacte :
  les plaques sortaient de l'extraction mais aucune ne trouvait sa personne.
- **`dict.get(clé, défaut)` évalue le défaut AVANT l'appel** : `item.get("n_images",
  len(item["images"]))` levait `KeyError` sur un lot Gemini même quand `n_images` était présent.
- **`arrete` faisait sortir le processus**, que `restart: unless-stopped` relançait aussitôt :
  cycle de redémarrages. Deux réglages bons séparément qui se contredisaient ensemble.
- **Le nettoyage du résumé était défait par son repli** : les annonces retirées revenaient par
  `_apercu(description)`, la description commençant justement par l'annonce.
- **La spécificité CSS** : `.vs-seg-vig img` l'emportait sur `.vs-seg-enlarge`, ramenant
  l'agrandissement au survol à la taille de la vignette.

### La déduplication, abandonnée sur un chiffre faux

J'avais annoncé « 1 907 copies redondantes, 29 % du corpus ». Ce chiffre mesurait le couple
`(taille, durée)` alors que le code comparait `(nom, taille)`. Sur le critère réellement
appliqué : **13 groupes, 18 copies, 0,28 %** — seize minutes économisées sur quatre-vingt-seize
heures. Retirée (migration 011 annule la 010), sur la consigne de Rémi : mieux vaut analyser deux
fois un rush que d'en taire un.

### Ce qui reste ouvert

1. Les rushes **360°** passent par leurs anciens proxies équirectangulaires, non optimaux.
2. La **stratégie de deux passes** avec union des lectures — documentée dans `TODO_VISION.md`,
   écartée faute de temps. Le débit mesuré (100/h contre un plafond théorique de 168/h) montre
   qu'un second fil consommateur Gemma la rendrait tenable dans le même budget.
3. Les **véhicules d'organisation n'ont aucune plaque en base** (codes internes V01–V16) : une
   plaque lue à l'image ne peut donc désigner qu'un pilote, jamais l'ambulance ou le camion.
4. Le **chemin 429 n'a jamais été éprouvé** sur un vrai dépassement en production.
