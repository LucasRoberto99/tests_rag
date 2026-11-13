"""Étape 3 — articles -> embeddings -> Postgres.

Usage : python ingestion/indexer.py
Entrée : data/articles.jsonl (produit par decouper.py)

Remplit `sections` (le sommaire) et `articles` (une ligne par article ou bloc,
avec son embedding). L'embedding est calculé sur `texte_indexe`, c'est-à-dire
le texte préfixé de son chemin ; la colonne tsvector est générée par Postgres
à partir du même texte.

Relançable sans risque : chaque ligne est mise à jour (upsert) par son code, et
les articles disparus du PDF sont supprimés.
"""

import json
import os
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "agents"))

from politique_agent.db import connexion, embedder  # noqa: E402

ENTREE = RACINE / "data" / "articles.jsonl"
LOT = 50  # nombre de textes envoyés par appel à l'API d'embedding
VERSION_CHUNKING = "3"  # 3 = un article par ligne (2 = sections + fragments)
MODELE_EMBEDDING = os.environ.get("EMBED_MODEL", "gemini-embedding-001")


def sections_de(articles: list[dict]) -> list[dict]:
    """Sommaire déduit des articles : (numéro, titre, client), dans l'ordre du document."""
    vues: dict[str, dict] = {}
    for a in articles:
        vues.setdefault(a["section"], {"numero": a["section"], "titre": a["section_titre"],
                                       "client": a["client"], "ordre": len(vues)})
    return list(vues.values())


def main() -> None:
    if not ENTREE.exists():
        sys.exit(f"{ENTREE} introuvable : lancer d'abord ingestion/decouper.py")
    articles = [json.loads(l) for l in ENTREE.read_text(encoding="utf-8").splitlines() if l.strip()]
    sections = sections_de(articles)
    print(f"{len(articles)} articles et blocs, {len(sections)} sections, "
          f"modèle {MODELE_EMBEDDING} ({os.environ.get('EMBED_DIM', 768)} dim)")

    with connexion() as conn, conn.transaction():
        # Une seule transaction : en cas d'erreur (API, réseau), la base garde
        # l'index précédent au lieu d'un mélange des deux versions.
        conn.execute("DELETE FROM articles WHERE NOT (code = ANY(%s))", ([a["code"] for a in articles],))
        conn.execute("DELETE FROM sections WHERE NOT (numero = ANY(%s))", ([s["numero"] for s in sections],))
        # ordre est UNIQUE : on libère les positions avant de réécrire
        conn.execute("UPDATE articles SET ordre = -ordre - 1")
        for s in sections:
            conn.execute(
                """
                INSERT INTO sections (numero, titre, client, ordre)
                VALUES (%(numero)s, %(titre)s, %(client)s, %(ordre)s)
                ON CONFLICT (numero) DO UPDATE SET
                    titre = EXCLUDED.titre, client = EXCLUDED.client, ordre = EXCLUDED.ordre
                """,
                s,
            )

        for i in range(0, len(articles), LOT):
            lot = articles[i:i + LOT]
            vecteurs = embedder([a["texte_indexe"] for a in lot], tache="RETRIEVAL_DOCUMENT")
            for a, v in zip(lot, vecteurs):
                conn.execute(
                    """
                    INSERT INTO articles (code, section, chemin, titre, client, texte, texte_indexe,
                                          page, ordre, renvois, embedding,
                                          version_chunking, modele_embedding)
                    VALUES (%(code)s, %(section)s, %(chemin)s, %(titre)s, %(client)s, %(texte)s,
                            %(texte_indexe)s, %(page)s, %(ordre)s, %(renvois)s, %(embedding)s,
                            %(version_chunking)s, %(modele_embedding)s)
                    ON CONFLICT (code) DO UPDATE SET
                        section = EXCLUDED.section, chemin = EXCLUDED.chemin,
                        titre = EXCLUDED.titre, client = EXCLUDED.client,
                        texte = EXCLUDED.texte, texte_indexe = EXCLUDED.texte_indexe,
                        page = EXCLUDED.page, ordre = EXCLUDED.ordre, renvois = EXCLUDED.renvois,
                        embedding = EXCLUDED.embedding,
                        version_chunking = EXCLUDED.version_chunking,
                        modele_embedding = EXCLUDED.modele_embedding
                    """,
                    {**a, "embedding": v, "version_chunking": VERSION_CHUNKING,
                     "modele_embedding": MODELE_EMBEDDING},
                )
            print(f"  articles {min(i + LOT, len(articles))}/{len(articles)}")

        n_a = conn.execute("SELECT count(*) FROM articles").fetchone()[0]
        n_s = conn.execute("SELECT count(*) FROM sections").fetchone()[0]
        par_client = conn.execute(
            "SELECT coalesce(client, '(général)'), count(*) FROM articles GROUP BY 1 ORDER BY 1"
        ).fetchall()
    print(f"OK — {n_a} articles et blocs, {n_s} sections en base.")
    print("Par client : " + ", ".join(f"{c} {n}" for c, n in par_client))


if __name__ == "__main__":
    main()
