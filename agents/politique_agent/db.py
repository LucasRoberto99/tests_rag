"""Connexion Postgres, embeddings et recherche (partagés par l'ingestion, l'agent
et l'évaluation)."""

import os
import re
import unicodedata
from dataclasses import dataclass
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
PREFIXE_SECTION = "section "  # renvoi vers une section entière : "section 13"


@dataclass(frozen=True)
class Reglages:
    """Réglages de la recherche hybride. Les valeurs par défaut sont les valeurs
    classiques ; celles de l'agent sont dans REGLAGES_AGENT, ci-dessous.
    eval/eval_recherche.py --variantes en compare d'autres.

    rrf_k        : constante de la RRF, score = poids / (rrf_k + rang). 60 est la
                   valeur classique, pensée pour de longues listes ; plus elle est
                   petite, plus les premiers rangs pèsent.
    poids_vec    : poids de la liste vectorielle dans la fusion.
    poids_txt    : poids de la liste plein texte dans la fusion.
    normalisation: option de ts_rank_cd. 0 = aucune (les articles longs sont
                   avantagés) ; 1 = divise par 1 + log(longueur) ; 2 = divise
                   par la longueur. Voir la doc PostgreSQL « Ranking Search Results ».
    poids_titre  : si vrai, le chemin (section, code, titre) pèse au poids A et le
                   corps au poids D (×10 avec les poids par défaut de ts_rank_cd).
                   Le tsvector est alors calculé à la volée (378 lignes : négligeable).
    """
    rrf_k: int = 60
    poids_vec: float = 1.0
    poids_txt: float = 1.0
    normalisation: int = 0
    poids_titre: bool = False


# Réglages de l'agent, choisis par évaluation (docs/revue-rag.md, « Leviers testés ») :
# rrf_k = 10 donne 92 % de rappel sur 20 cas contre 80 % avec 60, sans dégrader
# aucun cas. Avec 60, un 1er vectoriel absent du plein texte (1/61) passait
# derrière tout article présent dans les deux listes (au moins 2/85).
REGLAGES_AGENT = Reglages(rrf_k=10)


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
    typographique) ni espaces. « L’Exemple Groupe », « L'Exemple groupe »,
    « LExemple Groupe » -> « lexemplegroupe » : couvre les variantes typographiques
    usuelles d'un nom de client (accents, casse, apostrophes)."""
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
#  - fusion RRF : score = poids_vec/(rrf_k + rang_vec) + poids_txt/(rrf_k + rang_txt).
#    Un article = un vecteur : il apparaît au plus une fois dans chaque liste.
#  Les paramètres viennent de Reglages (voir ci-dessus).
SQL_RECHERCHE = """
WITH q AS (
    SELECT replace(plainto_tsquery('french', %(question)s)::text, '&', '|')::tsquery AS tsq
),
candidats AS (
    SELECT code, ordre, embedding,
           CASE WHEN %(poids_titre)s
                THEN setweight(to_tsvector('french', chemin), 'A') || to_tsvector('french', texte)
                ELSE tsv END AS tsv
    FROM articles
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
    SELECT code, row_number() OVER (ORDER BY ts_rank_cd(tsv, q.tsq, %(norm)s) DESC, ordre) AS rang
    FROM candidats, q
    WHERE q.tsq::text <> '' AND tsv @@ q.tsq
    ORDER BY ts_rank_cd(tsv, q.tsq, %(norm)s) DESC, ordre
    LIMIT %(n)s
),
scores AS (
    SELECT code, vec.rang AS rang_vec, txt.rang AS rang_txt,
           coalesce(%(poids_vec)s::float8 / (%(rrf)s + vec.rang), 0)
         + coalesce(%(poids_txt)s::float8 / (%(rrf)s + txt.rang), 0) AS score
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
                        emb: np.ndarray | None = None,
                        reglages: Reglages = REGLAGES_AGENT) -> list[dict]:
    """Recherche hybride. `client` doit être un nom OFFICIEL (voir normaliser_client).

    filtrer_client=True  : client IS NULL OR client = <client>. Sans client, seules
                           les règles générales sont cherchées.
    filtrer_client=False : aucun filtre ; le nom du client ne compte que s'il est
                           écrit dans la question (texte libre). Sert à l'évaluation.
    emb : embedding de la question, s'il est déjà calculé (évite un appel API).
    reglages : constante RRF, poids des listes, normalisation, poids du titre.
    """
    if emb is None:
        [emb] = embedder([question], tache="RETRIEVAL_QUERY")
    lignes = conn.execute(
        SQL_RECHERCHE,
        {"question": question, "client": client, "filtrer": filtrer_client, "emb": emb,
         "n": TOP_CANDIDATS, "rrf": reglages.rrf_k, "poids_vec": reglages.poids_vec,
         "poids_txt": reglages.poids_txt, "norm": reglages.normalisation,
         "poids_titre": reglages.poids_titre, "k": k},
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
