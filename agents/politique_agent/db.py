"""Connexion Postgres, embeddings et recherche (partagés par l'ingestion, l'agent
et l'évaluation)."""

import os
import re
import unicodedata
from pathlib import Path

import numpy as np
import psycopg
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pgvector.psycopg import register_vector

# .env à la racine du projet
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

_client_genai: genai.Client | None = None

TOP_CANDIDATS = 25  # candidats récupérés par chaque méthode avant fusion
RRF_K = 60          # constante classique de la Reciprocal Rank Fusion
PREFIXE_SECTION = "section "  # renvoi vers une section entière : "section 13"


def connexion() -> psycopg.Connection:
    """Nouvelle connexion (à utiliser avec `with`). register_vector permet
    d'envoyer/recevoir directement des tableaux numpy pour la colonne vector."""
    conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    register_vector(conn)
    return conn


def embedder(textes: list[str], tache: str) -> list[np.ndarray]:
    """Transforme des textes en vecteurs.

    tache = "RETRIEVAL_DOCUMENT" pour indexer les articles,
            "RETRIEVAL_QUERY"    pour la question de l'utilisateur.
    Le modèle optimise différemment les deux côtés (question courte vs passage).
    """
    global _client_genai
    if _client_genai is None:
        _client_genai = genai.Client()  # lit GOOGLE_API_KEY
    rep = _client_genai.models.embed_content(
        model=os.environ.get("EMBED_MODEL", "gemini-embedding-001"),
        contents=textes,
        config=types.EmbedContentConfig(
            task_type=tache,
            output_dimensionality=int(os.environ.get("EMBED_DIM", 768)),
        ),
    )
    vecteurs = []
    for e in rep.embeddings:
        v = np.array(e.values, dtype=np.float32)
        # En dimension réduite (< 3072), gemini-embedding-001 ne renvoie pas
        # des vecteurs de norme 1 : on normalise pour que le cosinus soit fiable.
        vecteurs.append(v / np.linalg.norm(v))
    return vecteurs


# ---------------------------------------------------------------------------
# Clients : ramener le nom donné ("Hermes", "L'Oreal Luxe") au nom officiel
# ---------------------------------------------------------------------------

def cle_client(nom: str) -> str:
    """Clé de comparaison : sans casse, sans accents, sans apostrophes (droite ou
    typographique) ni espaces. "L’Oréal Luxe", "L'Oreal Luxe", "LOréal Luxe" ->
    "lorealluxe" : ce sont les variantes admises par CAT-REF-007."""
    s = unicodedata.normalize("NFKD", nom)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^0-9a-z]", "", s.lower())


def normaliser_client(nom: str | None, connus: list[str]) -> str | None:
    """Nom officiel du client parmi `connus`, None si `nom` est vide.
    Lève ValueError si le nom ne correspond à aucun client connu : mieux vaut une
    erreur claire qu'un filtre silencieux qui ne garderait que les règles générales."""
    if nom is None or not nom.strip():
        return None
    par_cle = {cle_client(c): c for c in connus}
    if (officiel := par_cle.get(cle_client(nom))) is None:
        raise ValueError(f"client inconnu : « {nom} ». Clients autorisés : {', '.join(connus)}.")
    return officiel


def clients_connus(conn: psycopg.Connection) -> list[str]:
    lignes = conn.execute(
        "SELECT client FROM sections WHERE client IS NOT NULL ORDER BY ordre"
    ).fetchall()
    return [c for (c,) in lignes]


# ---------------------------------------------------------------------------
# Recherche HYBRIDE au niveau article
# ---------------------------------------------------------------------------
#  - filtre client (désactivable, pour l'évaluation) ;
#  - vec : les 25 articles les plus proches sémantiquement (distance cosinus,
#          recherche exacte : pas d'index HNSW à cette échelle) ;
#  - txt : les 25 meilleurs articles en plein texte, en mode OU ('&' -> '|') ;
#  - fusion RRF : score = 1/(60 + rang_vec) + 1/(60 + rang_txt).
#    Un article = un vecteur : il apparaît au plus une fois dans chaque liste.
SQL_RECHERCHE = """
WITH q AS (
    SELECT replace(plainto_tsquery('french', %(question)s)::text, '&', '|')::tsquery AS tsq
),
candidats AS (
    SELECT code, ordre, embedding, tsv FROM articles
    WHERE NOT %(filtrer)s OR client IS NULL OR client = %(client)s
),
vec AS (
    SELECT code, row_number() OVER (ORDER BY embedding <=> %(emb)s, ordre) AS rang
    FROM candidats
    WHERE embedding IS NOT NULL
    ORDER BY embedding <=> %(emb)s, ordre
    LIMIT %(n)s
),
txt AS (
    SELECT code, row_number() OVER (ORDER BY ts_rank_cd(tsv, q.tsq) DESC, ordre) AS rang
    FROM candidats, q
    WHERE q.tsq::text <> '' AND tsv @@ q.tsq
    ORDER BY ts_rank_cd(tsv, q.tsq) DESC, ordre
    LIMIT %(n)s
),
scores AS (
    SELECT code, vec.rang AS rang_vec, txt.rang AS rang_txt,
           coalesce(1.0 / (%(rrf)s + vec.rang), 0)
         + coalesce(1.0 / (%(rrf)s + txt.rang), 0) AS score
    FROM vec FULL OUTER JOIN txt USING (code)
)
SELECT a.code, a.section, a.chemin, a.titre, a.client, a.texte, a.page, a.renvois,
       s.rang_vec, s.rang_txt, s.score
FROM scores s
JOIN articles a USING (code)
ORDER BY s.score DESC, a.ordre
LIMIT %(k)s
"""

COLONNES_RECHERCHE = ["code", "section", "chemin", "titre", "client", "texte", "page",
                      "renvois", "rang_vec", "rang_txt", "score"]


def rechercher_articles(conn: psycopg.Connection, question: str, client: str | None = None,
                        k: int = 8, filtrer_client: bool = True,
                        emb: np.ndarray | None = None) -> list[dict]:
    """Recherche hybride. `client` doit être un nom OFFICIEL (voir normaliser_client).

    filtrer_client=True  : client IS NULL OR client = <client>. Sans client, seules
                           les règles générales sont cherchées.
    filtrer_client=False : aucun filtre ; le nom du client ne compte que s'il est
                           écrit dans la question (texte libre). Sert à l'évaluation.
    emb : embedding de la question, s'il est déjà calculé (évite un appel API).
    """
    if emb is None:
        [emb] = embedder([question], tache="RETRIEVAL_QUERY")
    lignes = conn.execute(
        SQL_RECHERCHE,
        {"question": question, "client": client, "filtrer": filtrer_client, "emb": emb,
         "n": TOP_CANDIDATS, "rrf": RRF_K, "k": k},
    ).fetchall()
    return [dict(zip(COLONNES_RECHERCHE, l)) for l in lignes]


def decrire_renvois(conn: psycopg.Connection, renvois: list[str]) -> list[dict]:
    """Renvois -> codes et titres seulement, SANS le texte : l'agent lit ceux dont
    il a besoin avec lire_regle (articles, blocs) ou lister_section (sections)."""
    sections = [r.removeprefix(PREFIXE_SECTION) for r in renvois if r.startswith(PREFIXE_SECTION)]
    codes = [r for r in renvois if not r.startswith(PREFIXE_SECTION)]
    titres_codes = dict(conn.execute(
        "SELECT code, titre FROM articles WHERE code = ANY(%s)", (codes,)).fetchall())
    titres_sections = dict(conn.execute(
        "SELECT numero, titre FROM sections WHERE numero = ANY(%s)", (sections,)).fetchall())
    sortie = []
    for r in renvois:
        if r.startswith(PREFIXE_SECTION):
            num = r.removeprefix(PREFIXE_SECTION)
            sortie.append({"section": num, "titre": titres_sections.get(num)})
        else:
            sortie.append({"code": r, "titre": titres_codes.get(r)})
    return sortie
