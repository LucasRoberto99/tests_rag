"""Connexion Postgres + calcul d'embeddings (partagés par l'ingestion et l'agent)."""

import os
from pathlib import Path

import numpy as np
import psycopg
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pgvector.psycopg import register_vector

# .env à la racine du projet (rag-politique/.env)
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

_client_genai: genai.Client | None = None


def connexion() -> psycopg.Connection:
    """Nouvelle connexion (à utiliser avec `with`). register_vector permet
    d'envoyer/recevoir directement des tableaux numpy pour la colonne vector."""
    conn = psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)
    register_vector(conn)
    return conn


def embedder(textes: list[str], tache: str) -> list[np.ndarray]:
    """Transforme des textes en vecteurs.

    tache = "RETRIEVAL_DOCUMENT" pour indexer les règles,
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
