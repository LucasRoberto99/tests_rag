# tests_rag

Banc d'essai RAG sur la politique de notes de frais **FIN-EXP-2026** (`data/FIN-EXP-2026.pdf`, v3.3).
Les décisions de conception sont dans [`docs/revue-rag.md`](docs/revue-rag.md).

Pipeline : PDF → `data/extrait.md` → `data/articles.jsonl` (un article par ligne) → PostgreSQL + pgvector → agent ADK.

## Prérequis

- Python 3.10 ou plus, Docker.
- Une clé d'API Gemini.
- Un fichier `.env` à la racine :

  ```
  GOOGLE_API_KEY=...
  DATABASE_URL=postgresql://rag:rag@localhost:5499/politique
  # facultatif : EMBED_MODEL=gemini-embedding-001, EMBED_DIM=768, AGENT_MODEL=...
  ```

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Base de données

```bash
docker compose up -d     # PostgreSQL 17 + pgvector, port 5499 ; applique ingestion/schema.sql au premier démarrage
```

`schema.sql` n'est exécuté que sur un volume vide. **Après une modification du schéma**, comme le passage des tables `regles`/`fragments` à `sections`/`articles`, il faut recréer le volume :

```bash
docker compose down -v && docker compose up -d
```

## Ingestion

```bash
python ingestion/extraire.py    # l'unique PDF de data/ -> data/extrait.md (à relire)
python ingestion/decouper.py    # -> data/articles.jsonl + rapport d'ingestion
python ingestion/indexer.py     # embeddings Gemini + insertion en base (clé et base nécessaires)
```

`decouper.py` affiche le rapport : articles, blocs sans code, codes réparés, codes inconnus, articles par client, renvois. Il s'arrête sans rien écrire en cas d'incohérence bloquante : contrat de format non respecté (aucune section, aucun article codé, aucune section client), code en double, article vide. Valeurs attendues pour la v3.3 : 371 articles, 7 blocs, 8 codes réparés, 0 code inconnu, 6 clients.

**Remplacer la politique** : le code ne contient aucun contenu du PDF, seulement le format attendu. Voir [docs/contrat-format.md](docs/contrat-format.md) pour ce que le document doit respecter et la marche à suivre.

## Agent

```bash
adk web agents           # puis choisir politique_agent
```

## Évaluation de la recherche

```bash
python eval/eval_recherche.py --verifier     # contrôle le fichier de cas (sans base ni API)
python eval/eval_recherche.py                # k = 8, avec et sans filtre client
python eval/eval_recherche.py --k 5 --detail # autre k, et les résultats de chaque cas
python eval/eval_recherche.py --variantes    # compare les réglages de la recherche (avec filtre)
python eval/eval_recherche.py --variantes --detail      # + codes manquants par variante
python eval/eval_recherche.py --rrf-k 20 --poids-titre  # un réglage précis, avec et sans filtre
```

Réglages disponibles : `--rrf-k` (constante RRF, 10 pour l'agent), `--poids-vec` et `--poids-txt` (poids des deux listes), `--normalisation` (0, 1 ou 2, voir `ts_rank_cd`), `--poids-titre` (chemin et titre au poids A). Les valeurs de l'agent sont dans `REGLAGES_AGENT` (`agents/politique_agent/db.py`) : on ne les change qu'après évaluation.

Les cas sont dans `eval/cas_recherche.yaml` (20 cas, propres à la v3.3 : à refaire pour une autre version). Le script lance chaque cas avec et sans filtre client, puis affiche par cas et au total :
- le **rappel** : la part des codes attendus dans les `k` résultats ;
- la **contamination** : le nombre de résultats d'un autre client ;
- les codes interdits trouvés.

## Évaluation de l'agent

`eval_recherche.py` ne mesure que la recherche. `eval_agent.py` pose les mêmes questions à l'agent complet (vrais appels Gemini, clé nécessaire) :

```bash
python eval/eval_agent.py                       # l'agent tel qu'il est
python eval/eval_agent.py --socle 3,5,42.5      # compare avec ces articles injectés d'office dans le prompt
python eval/eval_agent.py --ids marque-dior,taxi-nuit --detail   # appels d'outils et réponses
python eval/eval_agent.py --repetitions 3       # le LLM varie : moyenne sur 3 passages
```

Par variante : **citations** (codes attendus cités dans la réponse), **consultés** (codes attendus dont l'agent a lu le texte : consultés mais non cités = problème de raisonnement, non consultés = problème de recherche), **verdict** (la réponse contient le montant ou le mot attendu, champ `verdict` des cas), **contamination** (codes cités d'un autre client), appels d'outils, tokens et durée. Résultats bruts dans `eval/resultats/` (ignoré par git).
