"""Étape 3 — règles + fragments -> embeddings -> Postgres.

Usage : python ingestion/indexer.py
Entrée : data/regles.jsonl

Insère les règles (source de vérité, sans embedding) dans `regles`
et les fragments (avec embeddings) dans `fragments`.

Relançable sans risque : chaque entrée est mise à jour (upsert) par son id.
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
VERSION_CHUNKING = "2"
MODELE_EMBEDDING = os.environ.get("EMBED_MODEL", "gemini-embedding-001")


def main() -> None:
    regles = [json.loads(l) for l in ENTREE.read_text(encoding="utf-8").splitlines() if l.strip()]
    tous_fragments = []
    for r in regles:
        for f in r.get("fragments", []):
            f["regle_id"] = r["id"]
            tous_fragments.append(f)

    print(f"{len(regles)} règles, {len(tous_fragments)} fragments, "
          f"modèle {MODELE_EMBEDDING} ({os.environ.get('EMBED_DIM', 768)} dim)")

    with connexion() as conn:
        # --- Règles (sans embedding) ---
        ids_regles = [r["id"] for r in regles]
        conn.execute("DELETE FROM regles WHERE NOT (id = ANY(%s))", (ids_regles,))
        for r in regles:
            conn.execute(
                """
                INSERT INTO regles (id, section, titre, chemin, client, texte, renvois, page, ordre)
                VALUES (%(id)s, %(section)s, %(titre)s, %(chemin)s, %(client)s, %(texte)s,
                        %(renvois)s, %(page)s, %(ordre)s)
                ON CONFLICT (id) DO UPDATE SET
                    section = EXCLUDED.section, titre = EXCLUDED.titre, chemin = EXCLUDED.chemin,
                    client = EXCLUDED.client, texte = EXCLUDED.texte, renvois = EXCLUDED.renvois,
                    page = EXCLUDED.page, ordre = EXCLUDED.ordre
                """,
                r,
            )
        print(f"  {len(regles)} règles insérées")

        # --- Fragments (avec embeddings) ---
        ids_fragments = [f["id"] for f in tous_fragments]
        conn.execute("DELETE FROM fragments WHERE NOT (id = ANY(%s))", (ids_fragments,))
        for i in range(0, len(tous_fragments), LOT):
            lot = tous_fragments[i:i + LOT]
            vecteurs = embedder([f["texte"] for f in lot], tache="RETRIEVAL_DOCUMENT")
            for f, v in zip(lot, vecteurs):
                conn.execute(
                    """
                    INSERT INTO fragments (id, regle_id, ordre, texte, embedding,
                                           version_chunking, modele_embedding)
                    VALUES (%(id)s, %(regle_id)s, %(ordre)s, %(texte)s, %(embedding)s,
                            %(version_chunking)s, %(modele_embedding)s)
                    ON CONFLICT (id) DO UPDATE SET
                        regle_id = EXCLUDED.regle_id, ordre = EXCLUDED.ordre,
                        texte = EXCLUDED.texte, embedding = EXCLUDED.embedding,
                        version_chunking = EXCLUDED.version_chunking,
                        modele_embedding = EXCLUDED.modele_embedding
                    """,
                    {**f, "embedding": v, "version_chunking": VERSION_CHUNKING,
                     "modele_embedding": MODELE_EMBEDDING},
                )
            print(f"  fragments {min(i + LOT, len(tous_fragments))}/{len(tous_fragments)}")

        n_r = conn.execute("SELECT count(*) FROM regles").fetchone()[0]
        n_f = conn.execute("SELECT count(*) FROM fragments").fetchone()[0]
    print(f"OK — {n_r} règles, {n_f} fragments en base.")


if __name__ == "__main__":
    main()
