# Contrat de format de la politique

> Le PDF de la politique est la seule source de vérité, et un administrateur peut le remplacer à tout moment.
> Le code ne contient donc **aucun contenu** de la politique : pas de numéro de section, pas de code d'article, pas de nom de client.
> Il ne repose que sur la **forme** du document, décrite ici. Un nouveau PDF qui respecte ce contrat s'ingère sans toucher au code ; sinon, l'ingestion s'arrête avec un rapport et l'index en service reste inchangé.

Les règles ci-dessous portent sur le texte produit par `ingestion/extraire.py` (Markdown issu de pymupdf4llm). Les expressions régulières correspondantes sont regroupées sous « Contrat de format », en tête de `ingestion/decouper.py`.

## Ce que le document doit respecter

| # | Règle | Exemple | Si elle n'est pas respectée |
| --- | --- | --- | --- |
| 1 | **Sections numérotées** : chaque section a un titre « N. Titre ». | `12. Repas en déplacement` | aucune section : **ingestion arrêtée** |
| 2 | **Articles codés** : chaque règle a un titre « CODE - Titre », avec un code au format `[A-Z]{2,4}-[A-Z]{2,4}-\d{3}`, unique dans le document. | `ABC-DEF-001 - Plafond général` | aucun article : **ingestion arrêtée** ; code en double : **ingestion arrêtée** |
| 3 | **Blocs sans code** (matrices, tableaux) : titre numéroté « N.M Titre » à l'intérieur de la section N. | `12.3 Matrice de décision` | le texte reste rattaché à l'unité précédente |
| 4 | **Sections client** : chaque client a sa section, intitulée « Règles applicables aux missions *Client* ». Ses articles reçoivent ce client ; tous les autres sont généraux. | `Règles applicables aux missions Acme` | aucune section client : **ingestion arrêtée** |
| 5 | **Fin du corps normatif** : le premier titre **non numéroté** de même niveau qu'une section (journal, historique…) termine les règles. Ce qui suit n'est pas indexé. | `Journal de consolidation` | du contenu informatif serait indexé (visible dans le rapport) |
| 6 | **Avant la première section** (page de garde, note de version, sommaire) : non indexé. | — | — |
| 7 | **Un seul PDF** dans `data/`, quel que soit son nom (ou un chemin passé à `extraire.py`). | — | plusieurs PDF : **extraction arrêtée** |

## Ce que le code déduit seul, à chaque ingestion

- la liste des sections, des articles et des blocs, et leur ordre ;
- les clients et le rattachement de chaque article (règle 4) ;
- les renvois : codes cités dans le texte, et renvois vers une section (« section N ») ;
- la réparation des codes abîmés par l'extraction, à partir des titres d'articles ;
- le rapport : nombre d'articles, de blocs, de codes réparés ou inconnus, d'articles par client.

## Ce qui n'est plus dans le code

| Avant | Pourquoi c'était un problème | Maintenant |
| --- | --- | --- |
| Socle `["3", "5", "42.5"]` injecté à chaque tour | numéros de section propres à la v3.3 : avec une autre version, l'agent aurait reçu de mauvais textes sans aucune erreur | **supprimé** : l'agent cherche les règles transverses avec `rechercher_regles`, et ses consignes lui rappellent de le faire |
| Marqueur « Fin du document » | phrase propre à ce PDF | règle 5, fondée sur le niveau des titres |
| « FIN-EXP-2026 », « sections 1 à 44 », exemples de codes et de clients dans les consignes et les outils | texte faux dès la version suivante | formulations neutres ; la plage de sections est lue en base |
| Chemin `data/FIN-EXP-2026.pdf` | nom de fichier propre à cette version | l'unique PDF de `data/` |

## Remplacer la politique

1. Remplacer le PDF dans `data/`.
2. `python ingestion/extraire.py && python ingestion/decouper.py`, puis lire le rapport. S'il s'arrête, le PDF ne respecte pas le contrat : le corriger, ou adapter le contrat (et seulement lui).
3. `python ingestion/indexer.py`.
4. **Mettre à jour le jeu de cas** (`eval/cas_recherche.yaml`) : les codes attendus changent avec le contenu. Ce fichier est propre à une version de la politique ; il fait partie de la publication, pas du code.
5. `python eval/eval_recherche.py` et `python eval/eval_agent.py` : vérifier que les chiffres tiennent avant de mettre la nouvelle version en service.

## Limites connues

- Le contrat porte sur le Markdown produit par pymupdf4llm : un PDF mis en page très différemment (titres non reconnus comme tels) peut le rompre même si le texte est bon. Le rapport le montre (nombre de sections, d'articles).
- La règle 4 suppose une formulation fixe des titres de sections client. C'est un choix assumé pour rester simple ; l'alternative est une extraction des clients par LLM à l'ingestion, avec une réponse contrainte et vérifiée.
- L'évaluation (`eval/cas_recherche.yaml`) est propre à une version : un nouveau PDF demande un nouveau jeu de cas.
