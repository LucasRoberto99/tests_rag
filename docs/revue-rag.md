# Revue du pipeline RAG : constats et décisions

> Revue du 12 novembre 2026, sur la politique **FIN-EXP-2026 v3.3** (31 pages).
> Les mesures viennent d'une exécution réelle de `ingestion/extraire.py` et `ingestion/decouper.py` (pymupdf4llm 2.1).
> Ce document fixe les décisions. Leur mise en œuvre est décrite à la fin (« Mise en œuvre »).

---

## Mesures de départ

| Élément | Mesure |
| --- | --- |
| Articles codés (`FIN-PLA-002`, `CLI-HER-003`…) | **371** (médiane 246 caractères, 90 % sous 560, maximum 1 207) |
| « Règles » produites par `decouper.py` | **49**, c'est-à-dire des sections (« 10 », « 42.5 »…) |
| Fragments produits | **181**, de 1 à 8 articles chacun ; 3 commencent au milieu d'un article |
| Sections sous-découpées | 36, dont 9 au-dessus de 3 500 caractères |
| Taille d'un parent renvoyé (une section) | médiane 2 649 caractères, maximum 5 998 |
| Renvois entre sections écrits sous forme de codes | **67**, dont **13** capturés par la regex `RENVOI` |
| Codes abîmés à l'extraction | **6** (`FINHIE-007` ×2, `FINDAT-007`, `HOTGEN-010`, `INFMIS-009`, `REPDEP-001`) |
| Clients détectés | **5 sur 6** (L'Oréal Luxe manquant) |

---

## 1. Unité d'indexation : l'article

**Constat.** La section n'est pas inventée, c'est la structure du PDF. Mais l'utiliser comme unité de recherche est un choix du script : `DEBUT_REGLE` ouvre une règle à chaque numéro. Avec ce choix :

- une recherche avec `k=3` renvoie trois sections entières, soit environ 8 000 à 18 000 caractères ;
- un fragment peut mélanger jusqu'à 8 articles dans un seul vecteur (section 12 : `REP-DEP-001` à `008`) ;
- l'identifiant est technique (`10#2`, `36`) : impossible de faire `lire_regle("FIN-HIE-007")`.

**Décision.** Un seul niveau d'indexation : **l'article**. Pas de parent plus gros, pas de sous-découpage par taille.

- Identifiant = **code de l'article**.
- Le texte indexé est **préfixé de son chemin**, pour garder le contexte : `[36 Règles applicables aux missions Hermès › CLI-HER-003 Repas client]`.
- La section devient une **colonne** : filtre, ordre du document, `lister_section`.
- Les **blocs sans code** sont des unités à part entière, avec leur numéro : matrices `42`, `42.1` à `42.5`, section `44`. Le journal d'audit est informatif : le ranger à part ou ne pas l'indexer.
- Conséquence en base : les tables `regles` et `fragments` deviennent **une seule table d'articles** (code, section, chemin, titre, client, texte, page, ordre, renvois, embedding, tsv), plus éventuellement une petite table des sections.

**Réserve.** Ce choix tient parce que les articles sont courts. Si une version future contient des articles très longs, on sous-découpera ceux-là seulement.

---

## 2. Outils de l'agent et renvois

| Outil | Équivalent dans un livre | Usage |
| --- | --- | --- |
| `rechercher_regles(question, client?)` | l'index | Point d'entrée : trouve les articles pertinents à partir d'une question, où qu'ils soient dans le document. |
| `lister_section("13")` | le sommaire | Renvoie **les codes et les titres** des articles d'une section. |
| `lire_regle(["FIN-HIE-007", …])` | aller à la page | Renvoie le texte d'**un ou plusieurs** articles en un appel. |

**`lire_regle` avec plusieurs codes :**
- limiter le nombre de codes par appel (15 à 20) ;
- en cas de code inconnu, renvoyer une erreur pour ce code seulement ;
- normaliser les codes (majuscules, espaces), dédoublonner, respecter l'ordre du document.

**Renvois, à l'ingestion :**
- stocker dans la colonne `renvois` les **codes cités** dans le texte de l'article (motif `XXX-XXX-000`) ;
- garder aussi les renvois vers une section entière (« conformément à la section 13 »), que l'agent suit avec `lister_section`.

**Renvois, à la recherche.** Aujourd'hui, `rechercher_regles` ajoute automatiquement le **texte complet** des règles citées (via `SQL_RENVOIS`), c'est-à-dire des sections entières. Décision :

- **le texte des articles trouvés** ;
- **les renvois sous forme de codes et de titres seulement** ;
- l'agent lit ceux dont il a besoin avec `lire_regle([...])`.

**Limite connue.** Les exceptions client ne citent pas toujours la règle générale qu'elles remplacent (`CLI-HER-003` remplace `REP-CLI-003` sans la citer). Ce lien-là, c'est le filtre client et la hiérarchie du §3 qui le font, pas les renvois.

**Exemple de déroulé.** « Dîner avec un représentant Hermès à Londres, nous étions 3 de Converteo » :

1. `rechercher_regles("plafond repas client", client="Hermès")` renvoie notamment `CLI-HER-003`, `REP-CLI-005` et `GEO-ZON-005`, chacun avec ses renvois en codes ;
2. `lire_regle(["FIN-HIE-007", "GEO-ZON-006", "GEO-ZON-008"])`, les renvois de `GEO-ZON-005` ;
3. réponse, ou demande de l'information manquante (nombre de représentants du client, `INF-MIS-003`).

---

## 3. Codes abîmés à l'extraction

**Cause.** Ce n'est pas la regex de nettoyage du script : `pymupdf4llm` supprime lui-même tout tiret de fin de ligne quand il recolle les lignes (`helpers/document_layout.py`, ligne 535, sans option pour le désactiver). Le PDF contient « FIN-↵HIE-007 » à la page 8, et la sortie brute contient déjà `FINHIE-007`.

**La regex `(\w)-\n(\w)` de `nettoyer_page` ne se déclenche jamais** (0 occurrence dans la sortie brute) : la supprimer.

**Correctif.** Une réparation après extraction :

1. construire le dictionnaire des codes valides à partir des **titres d'articles**, qui sont intacts (ils commencent une ligne) ;
2. remplacer tout mot qui correspond à un code connu sans l'un de ses tirets (`FINHIE-007` → `FIN-HIE-007`), ou avec un tiret suivi d'une espace : `FIN- DEF-013`, dans l'article `CLI-HER-002` ;
3. signaler pendant l'ingestion tout mot qui ressemble à un code sans correspondre à aucun article.

Une troisième variante est apparue à la mise en œuvre : `TRP-<br>TAX-002`, un code coupé dans une cellule de tableau (matrice 42.2). Elle est réparée de la même façon.

---

## 4. Clients

**Constat.** La regex `[Cc]lient\s*:?\s*([A-Z][\w&-]+)` a trouvé 5 clients grâce à la seule phrase « cumul mensuel de repas client X » (`CLI-XXX-013`). Elle échoue sur L'Oréal à cause de l'apostrophe `’`. Effets avec le filtre `client IS NULL OR lower(client) = lower(%s)` :

- la section 39 (L'Oréal) est traitée comme une règle générale et ressort pour les autres clients ;
- `client="Hermes"` (sans accent) exclut la section 36.

**Décision (validée).**

- **Garder la colonne `client` et le filtre.** Le vecteur seul ne suffit pas : `CLI-HER-003` et `CLI-KER-006` ont un texte presque identique.
- **Remplissage** : l'article est dans une section dont le titre est « Règles applicables aux missions **X** » → `client = X`. Sinon `client = NULL`. `CLI-AUTH-*` (section 6) reste général.
- **À la recherche** : ramener le nom donné par l'agent au nom officiel, avec les variantes listées par le PDF (CAT-REF-007).

**Pistes écartées pour l'instant**, à reconsidérer si la forme du PDF change :

- lire le tableau de la matrice 42.4 (client → section) : plus précis, mais propre à ce document ;
- un LLM d'extraction à l'ingestion, avec une sortie contrainte à la liste des clients autorisés. Coût estimé pour un PDF de 100 pages avec Gemini 3.5 Flash-Lite : environ 0,10 à 0,15 $ **par version du PDF**.

---

## 5. Fusion RRF

**Constat sur le code actuel :**

- `vec` classe des fragments, `txt` classe des sections ;
- `sum(score_vec)` favorise les grosses sections. Exemple : 4 fragments LVMH aux rangs 3, 9, 15 et 22 donnent 0,0559, contre 0,0164 pour un seul fragment Taxis au rang 1 ;
- `min(frag_texte)` choisit le « passage pertinent » par ordre alphabétique.

**Avec l'article comme unité, ces deux défauts disparaissent** : un article donne un vecteur, et apparaît au plus une fois dans chaque liste.

**Fonctionnement cible :**

1. filtre client ;
2. deux classements des mêmes articles : vectoriel (25 candidats) et plein texte (25 candidats) ;
3. score = `1/(60 + rang_vec) + 1/(60 + rang_txt)`, et on garde les `k` meilleurs.

| Article | Rang vectoriel | Rang plein texte | Score |
| --- | --- | --- | --- |
| `TRP-TAX-003` Conditions de nuit | 1 | 2 | 0,0325 |
| `TIM-NGT-004` Transport nocturne | 3 | 1 | 0,0323 |
| `TRP-TAX-001` Plafond général | 2 | absent | 0,0161 |

*Exemple illustratif, pour la question « plafond d'un taxi la nuit ».*

**À savoir :**

- la RRF **classe, elle ne filtre pas** : elle renvoie toujours `k` articles, et c'est à l'agent de juger de leur pertinence ;
- la recherche plein texte est en **mode OU** (`replace('&', '|')`) : un seul mot commun suffit, et `ts_rank_cd` remet devant les articles qui partagent le plus de mots avec la question.

---

## Évaluation de la recherche

**But : trancher si le filtre client est utile.** L'argument contraire : la recherche hybride suffirait si le nom du client figure dans la question, car le plein texte et le vecteur le retrouvent. L'évaluation compare donc les deux modes, sur le même embedding de question :

- **avec filtre** : `client IS NULL OR client = <client normalisé>` ;
- **sans filtre** : le nom du client n'apparaît que dans le texte de la question.

**Méthode.** `eval/eval_recherche.py` appelle directement la recherche de `db.py`, sans LLM ni agent, sur les cas de `eval/cas_recherche.yaml` (question, client, codes attendus, codes interdits). Deux mesures sur les `k` premiers résultats (8 par défaut) :

- **rappel** : la part des codes attendus présents ;
- **contamination** : le nombre de résultats appartenant à un autre client que celui du cas. Pour un cas sans client, tout article client compte.

Le filtre est utile s'il réduit la contamination **sans faire baisser le rappel**. Les catégories à couvrir : dépenses sans client (repas seul, taxi de nuit, hôtel), repas client chez deux clients aux règles proches (`CLI-HER-003` / `CLI-KER-006`), variantes d'écriture (« Hermes », « L'Oreal Luxe »).

**Observation hors API, à confirmer par l'évaluation.** Seule la moitié plein texte a pu être mesurée ici. En mode OU, `ts_rank_cd` ne pondère pas les mots rares : « client » ou « plafond » pèsent autant que « Hermès ». Résultat : pour « Plafond d'un dîner client avec un représentant Hermès », `CLI-HER-003` n'arrive que 52e en plein texte, même avec le filtre, donc hors des 25 candidats. Il ne peut remonter que par le vecteur. Par ailleurs, la configuration `french` ne retire pas les accents : sans filtre, « Oreal » ne correspond pas à « Oréal ».

### Premiers résultats (6 cas d'exemple, k = 8, 13/11/2026)

| | Avec filtre | Sans filtre |
| --- | --- | --- |
| Rappel moyen | 75 % | 78 % |
| Contamination | **0** | **9** (6 cas sur 6) |
| Codes interdits remontés | 0 | 5 |

- **Filtre client : conservé.** Le rappel est équivalent, mais sans filtre chaque recherche remonte des règles d'autres clients. Exemple : « Plafond d'une nuit d'hôtel à Londres », sans client, remonte `CLI-CHA-009 Hôtel à Londres` (Chanel) en 2e position. À confirmer sur une vingtaine de cas.
- **Le nom du client dans la question ne suffit pas :** même avec « Hermès » ou « Kering » dans la question, `CLI-HER-003` et `CLI-KER-006` manquent.

### Problème révélé : la fusion RRF étouffe les meilleurs résultats vectoriels

`CLI-KER-006` est **1er en vectoriel** mais absent des 25 candidats plein texte : son score RRF vaut au mieux `1/(60+1)` = 0,0164. Or tout article présent dans les deux listes, même au 25e rang, obtient au moins `2/(60+25)` = 0,0235. **N'importe quel article présent dans les deux listes passe donc devant le 1er vectoriel absent du plein texte.**

Les articles clients sont justement ceux qui ratent le plein texte : très courts, ils perdent contre les articles longs qui répètent « plafond » ou « client » (pas de normalisation par la longueur, mode OU). À l'inverse, des articles hors sujet (`FIN-STA-003`, `FIN-HIE-007`) entrent grâce au plein texte seul.

### Leviers testés

`Reglages` (dans `agents/politique_agent/db.py`) rend la recherche paramétrable. `eval_recherche.py --variantes` compare, sur les mêmes embeddings et avec filtre :

| Variante | Levier |
| --- | --- |
| actuel (rrf 60) | référence |
| rrf 20, rrf 10 | constante RRF plus petite : les premiers rangs pèsent plus. Avec 10, un 1er vectoriel vaut `1/11` = 0,091 et passe devant tout article classé au-delà du 12e rang dans les deux listes |
| norm. log, norm. longueur | normalisation de `ts_rank_cd` (1 : `1 + log(longueur)`, 2 : longueur) : les articles courts ne sont plus pénalisés |
| titre x10 | chemin (section, code, titre) au poids A, corps au poids D : « Repas client », « Kering » dans le titre comptent davantage |
| vec x2 | la liste vectorielle compte double dans la fusion |
| rrf 20 / rrf 10 + titre + log | combinaisons |

Un levier à la fois d'abord, pour savoir ce qui change quoi.

### Résultats (20 cas, k = 8, avec filtre, 13/11/2026)

| Variante | Rappel moyen | Cas complets | Cas dégradés par rapport à rrf 60 |
| --- | --- | --- | --- |
| rrf 60 (ancien réglage) | 80 % | 14/20 | — |
| rrf 20 | 82 % | 15/20 | aucun |
| **rrf 10** | **92 %** | **18/20** | **aucun** |
| norm. log | 80 % | 14/20 | aucun |
| norm. longueur | 85 % | 15/20 | hotel-londres, alcool-chanel, alcool-richemont |
| titre x10 | 83 % | 15/20 | taxi-nuit |
| vec x2 | 82 % | 15/20 | aucun |
| rrf 20 + titre + log | 86 % | 15/20 | taxi-nuit, alcool-chanel |
| rrf 10 + titre + log | 86 % | 15/20 | taxi-nuit, alcool-chanel |

Contamination : 0 pour toutes les variantes (filtre client actif).

**Décision : `REGLAGES_AGENT = Reglages(rrf_k=10)`.** C'est la meilleure variante et la seule à corriger les cas clients sans rien casser. Elle avait été repérée sur les 6 premiers cas ; sur les 14 cas ajoutés ensuite, qui n'ont pas servi à la choisir, elle corrige `alcool-repas-seul` et `hotel-paris-lvmh` et n'en dégrade aucun.

- **Pourquoi rrf 10 et pas rrf 20 :** avec 10, un 1er vectoriel vaut `1/11` = 0,091 et passe devant tout article classé au-delà du 12e rang dans les deux listes. Avec 20, `1/21` = 0,048 reste sous la plupart des articles présents dans les deux listes.
- **Pourquoi « vec x2 » ne suffit pas :** doubler le poids du vectoriel double aussi la part vectorielle des articles présents dans les deux listes, qui gardent en plus leur bonus plein texte.
- **Pourquoi pas le titre ni la normalisation :** ils agissent sur le classement plein texte et déplacent d'autres articles au passage ; combinés à rrf 10, ils font moins bien que rrf 10 seul.

**Deux cas échouent dans toutes les variantes**, donc pour une autre raison que le réglage :

- `repas-seul-bureau` / `REP-IND-002` : l'article tient en une phrase (« Le plafond général est de 25 € par personne… ») sans mot commun avec la question. L'agent trouve `REP-IND-001` et peut lire la section 11 avec `lister_section`.
- `marque-dior` / `CLI-AUTH-004` : l'article cite « Dior » mot pour mot, mais c'est le seul mot qu'il partage avec la question. En mode OU, sans pondération des mots rares, « Dior » ne pèse pas plus que « dépense » ou « client » ; en vectoriel, `CLI-AUTH-001` (« Liste exhaustive ») est plus proche. Avec ce seul article, l'agent conclurait à un refus, alors que la politique prévoit une suspension. Ajouter la matrice `42.4` au socle a été envisagé puis écarté : ce serait écrire un numéro de section dans le code (voir « Indépendance vis-à-vis du PDF »). Limite connue, mesurée par `eval_agent.py`.

**Levier d'architecture, indépendant du classement :** une section client ne compte que 14 ou 15 articles. Quand un client est déclaré, la section entière peut être ajoutée au contexte de l'agent de décision ; la recherche n'a plus qu'à trouver les règles générales.

---

## Indépendance vis-à-vis du PDF (16/11/2026)

Principe : un administrateur peut remplacer le PDF ; le code doit continuer à fonctionner. Le code ne contient donc que le **format** attendu du document, jamais son **contenu**. Détail dans [contrat-format.md](contrat-format.md).

- **Socle supprimé.** `SOCLE = ["3", "5", "42.5"]` injectait à chaque tour des sections désignées par leur numéro dans la v3.3. Avec une autre version, l'agent aurait reçu de mauvais textes sans aucune erreur. Les consignes demandent désormais à l'agent de chercher lui-même les règles transverses (priorité entre règles, états d'une demande, plafonds journaliers et cumuls, ordre de calcul, admissibilité du client).
- **Effet mesuré par `eval/eval_agent.py --socle 3,5,42.5`**, qui compare l'agent sans socle et avec ces articles injectés. La recherche n'est pas concernée : `eval_recherche.py` donne les mêmes chiffres avec ou sans socle.
- **« Fin du document »** remplacé par une règle de format : le premier titre non numéroté de même niveau qu'une section termine le corps normatif. Seul effet sur la v3.3 : la ligne « Fin du document » reste dans le texte du bloc `44`.
- **Sections client** : la formulation « Règles applicables aux missions X » est conservée, mais comme règle explicite du contrat ; l'ingestion s'arrête si aucune section client n'est trouvée.
- **Contrat vérifié à l'ingestion** : aucune section, aucun article codé ou aucune section client arrête l'ingestion avec un message qui dit ce qui était attendu.
- **Consignes et outils** : plus de « FIN-EXP-2026 », de « sections 1 à 44 » ni d'exemples de codes ou de clients ; la plage de sections est lue en base. `extraire.py` prend l'unique PDF de `data/`, quel que soit son nom.

## Évaluation de l'agent (16/11/2026, 20 cas, 1 passage)

`eval/eval_agent.py --socle 3,5,42.5` : l'agent sans socle, puis avec l'ancien socle injecté.

| | Sans socle | Avec l'ancien socle |
| --- | --- | --- |
| Articles attendus cités | 88 % | 90 % |
| Articles attendus lus | 98 % | 100 % |
| Verdicts justes | 16/17 (17/17 en réalité, voir ci-dessous) | 17/17 |
| Tokens d'entrée par question | **26 467** | 36 479 (+38 %) |
| Appels d'outils, durée | 5,2 / 27 s | 5,0 / 28 s |

**Décision : le socle reste supprimé.** Aucune différence de justesse, et environ 10 000 tokens d'entrée de moins par question.

- `train-premiere-classe` : verdict juste, mais écrit « 3 heures et 30 minutes », formulation absente du cas (corrigé).
- `taxi-nuit` : sans socle, `TIM-NGT-004` n'est pas trouvé, mais le verdict (50 €) est juste ; un seul passage ne permet pas de conclure.
- `marque-dior` : « suspendu, à reformuler au nom de LVMH », avec `CLI-AUTH-004`, dans les deux variantes. L'agent compense en plusieurs étapes ce que la recherche seule ratait : la matrice `42.4` n'est pas nécessaire au socle.

**Problèmes communs aux deux variantes, corrigés :**

- **Attendus trop exigeants** : `REP-CLI-003` (remplacé par la règle du client) et `BRK-GEN-001` (repris par `BRK-GEN-002`) n'étaient cités dans aucune variante. Ils sont retirés des cas.
- **Parcours des clients sur des questions sans client** : sur `hotel-londres`, 13 appels d'outils. L'agent appelait la recherche avec un faux client (« Inconnu », « faux_client ») pour obtenir la liste des clients dans le message d'erreur, puis interrogeait les six clients un par un, et citait la règle Chanel (`CLI-CHA-009`) dans une réponse générale. Corrections :
  - un client inconnu ne renvoie plus d'erreur avec la liste des clients, mais les règles générales avec un avertissement. La liste des clients admis est une règle de la politique, que la recherche trouve comme les autres ;
  - consigne : une question sans client porte sur les règles générales ; ne pas parcourir les règles propres à chaque client.

## Choix assumés

- **`calculer` retiré** : les calculs sont simples, et l'outil ajoutait de la latence et du coût. Supprimer le code mort dans `tools.py` et corriger la docstring, qui annonce encore « Les 4 outils ».
- **Pas d'index HNSW** : environ 380 vecteurs, la recherche exacte suffit.

## Bonnes pratiques à garder

- Un **rapport d'ingestion** à chaque version du PDF : nombre d'articles, codes réparés ou inconnus, articles par client. L'ingestion s'arrête sur les incohérences.
- Un **jeu de questions de référence** (question → codes attendus), rejoué à chaque nouvelle version avant de mettre l'index en service.

## Mise en œuvre

Mesures après réindexation (`decouper.py`, sans API) :

| Élément | Mesure |
| --- | --- |
| Articles codés | **371** |
| Blocs sans code | **7** : `42`, `42.1` à `42.5`, `44` |
| Codes réparés | **8** : les 6 connus, `FIN- DEF-013`, `TRP-<br>TAX-002` |
| Codes inconnus | **0** |
| Articles par client | LVMH 14, Chanel 15, Hermès 14, Kering 15, Richemont 14, L’Oréal Luxe 14 ; 292 généraux, blocs compris |
| Renvois | 102 dans 71 unités : 82 vers des articles, 2 vers des blocs (`42.5`), 18 vers des sections |

Choix faits à la mise en œuvre :

- **Journal de consolidation non indexé** : il est informatif (la disposition finale le dit), et il cite des dizaines de codes qu'il ne fait que lister. La recherche le ferait remonter sur presque toutes les questions. Même traitement pour la note de version et le sommaire, en tête du document.
- **Forme des renvois** : un code (`FIN-HIE-007`) ou un numéro de bloc (`42.5`) se lit avec `lire_regle` ; une section entière est stockée sous la forme `section 13` et se lit avec `lister_section`. « sections 34 à 39 » donne les six sections ; « sections 1 à 44 », qui désigne tout le document, est ignoré.
- **Filtre actif sans client** : seules les règles générales sont cherchées (`client IS NULL`).
- **Client inconnu** : d'abord une erreur avec la liste des clients autorisés, puis, depuis le 16/11, une recherche sur les règles générales avec un avertissement, sans la liste (voir « Évaluation de l'agent »).
- **Deux défauts d'extraction corrigés en plus** : le pied de page « Page N » restait dans le texte et cassait une phrase de `FIN-DAT-007` au recollage des pages ; deux titres débordent sur le corps dans le PDF lui-même (`FIN-PLA-007` « … facturé », `CTL-COH-001` « … déclaration »).
- **Schéma** : les tables `regles` et `fragments` sont remplacées par `sections` et `articles`. Il faut recréer le volume Docker (`docker compose down -v`).

## Reste à décider

L'architecture cible du nouveau projet :

- qui décide d'une dépense (le LLM, le code, ou un mélange des deux) ;
- comment l'agent utilise ce RAG ;
- le modèle de données : les 5 états de la politique, le montant remboursé distinct du montant déclaré, la version du PDF et les articles cités pour chaque décision.
