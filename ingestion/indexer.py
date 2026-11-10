"""Étape 3 — règles -> embeddings -> Postgres.

Usage : python ingestion/indexer.py
Entrée : data/regles.jsonl

Relançable sans risque : chaque règle est mise à jour (upsert) par son id.
"""

import json
import os
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "agents"))

from politique_agent.db import connexion, embedder  # noqa: E402

ENTREE = RACINE / "data" / "regles.jsonl"
LOT = 50  # nombre de textes envoyés par appel à l'API d'embedding


def texte_a_embedder(r: dict) -> str:
    # Le chemin ("42 Frais de mission › 42.5 Repas") est ajouté en tête :
    # une règle qui dit juste "Le plafond est de 25 €" devient compréhensible
    # hors contexte, et son vecteur se rapproche des questions sur les repas.
    return f"{r['chemin']}\n{r['texte']}"


def main() -> None:
    regles = [json.loads(l) for l in ENTREE.read_text(encoding="utf-8").splitlines() if l.strip()]
    print(f"{len(regles)} règles, modèle {os.environ['EMBED_MODEL']} ({os.environ['EMBED_DIM']} dim)")

    with connexion() as conn:
        ids = [r["id"] for r in regles]
        conn.execute("DELETE FROM regles WHERE NOT (id = ANY(%s))", (ids,))  # règles disparues
        for i in range(0, len(regles), LOT):
            lot = regles[i:i + LOT]
            vecteurs = embedder([texte_a_embedder(r) for r in lot], tache="RETRIEVAL_DOCUMENT")
            for r, v in zip(lot, vecteurs):
                conn.execute(
                    """
                    INSERT INTO regles (id, section, titre, chemin, client, texte, renvois, page, ordre, embedding)
                    VALUES (%(id)s, %(section)s, %(titre)s, %(chemin)s, %(client)s, %(texte)s,
                            %(renvois)s, %(page)s, %(ordre)s, %(embedding)s)
                    ON CONFLICT (id) DO UPDATE SET
                        section = EXCLUDED.section, titre = EXCLUDED.titre, chemin = EXCLUDED.chemin,
                        client = EXCLUDED.client, texte = EXCLUDED.texte, renvois = EXCLUDED.renvois,
                        page = EXCLUDED.page, ordre = EXCLUDED.ordre, embedding = EXCLUDED.embedding
                    """,
                    {**r, "embedding": v},
                )
            print(f"  {min(i + LOT, len(regles))}/{len(regles)}")
        n = conn.execute("SELECT count(*) FROM regles").fetchone()[0]
    print(f"OK — {n} règles en base.")


if __name__ == "__main__":
    main()
