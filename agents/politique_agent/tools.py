"""Les 4 outils de l'agent.

ADK transforme automatiquement chaque fonction en "tool" : le NOM, les TYPES des
paramètres et la DOCSTRING sont envoyés au LLM, qui s'en sert pour décider quand
et comment appeler l'outil. Les docstrings sont donc des consignes pour le modèle.
"""

import ast
import operator
from typing import Optional

from .db import connexion, embedder

TOP_CANDIDATS = 20  # candidats récupérés par chaque méthode avant fusion
RRF_K = 60          # constante classique de la Reciprocal Rank Fusion

# Recherche HYBRIDE en une requête :
#  - vec : les 20 règles les plus proches sémantiquement (distance cosinus <=>, index HNSW)
#  - txt : les 20 meilleures en plein texte (mots-clés, numéros, montants ; index GIN)
#    plainto_tsquery met des ET entre les mots ; on les remplace par des OU, sinon
#    une question en langage naturel ne matche presque jamais.
#  - fusion RRF : score = Σ 1/(60 + rang). Robuste car on combine des RANGS et non
#    des scores d'échelles différentes.
#  - client : règles générales (client NULL) + celles du client demandé.
SQL_RECHERCHE = """
WITH q AS (
    SELECT replace(plainto_tsquery('french', %(question)s)::text, '&', '|')::tsquery AS tsq
),
filtre AS (
    SELECT * FROM regles
    WHERE %(client)s::text IS NULL OR client IS NULL OR lower(client) = lower(%(client)s)
),
vec AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(emb)s) AS rang
    FROM filtre ORDER BY embedding <=> %(emb)s LIMIT %(n)s
),
txt AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q.tsq) DESC) AS rang
    FROM filtre, q WHERE q.tsq::text <> '' AND tsv @@ q.tsq
    ORDER BY ts_rank_cd(tsv, q.tsq) DESC LIMIT %(n)s
)
SELECT r.id, r.chemin, r.client, r.texte, r.page,
       vec.rang AS rang_vecteur, txt.rang AS rang_texte,
       coalesce(1.0 / (%(rrf)s + vec.rang), 0) + coalesce(1.0 / (%(rrf)s + txt.rang), 0) AS score
FROM vec FULL OUTER JOIN txt USING (id)
JOIN regles r USING (id)
ORDER BY score DESC
LIMIT %(k)s
"""


def rechercher_regles(question: str, client: Optional[str] = None, k: int = 5) -> dict:
    """Recherche les règles de la politique les plus pertinentes pour une question.

    À utiliser en PREMIER pour toute question sur la politique. Reformule la question
    de l'utilisateur en une requête claire et autonome (ex. "plafond de remboursement
    des repas lors d'un déplacement"). Les résultats sont des extraits : utilise
    lire_regle pour obtenir le texte complet d'une règle avant de conclure.

    Args:
        question: la requête de recherche, en français.
        client: nom du client si la question concerne un client précis, sinon ne pas renseigner.
        k: nombre de règles à retourner (5 par défaut, 10 maximum).

    Returns:
        Les règles trouvées : id, chemin dans le document, extrait, page et score.
    """
    k = max(1, min(int(k), 10))
    [emb] = embedder([question], tache="RETRIEVAL_QUERY")
    with connexion() as conn:
        lignes = conn.execute(
            SQL_RECHERCHE,
            {"question": question, "client": client, "emb": emb, "n": TOP_CANDIDATS, "rrf": RRF_K, "k": k},
        ).fetchall()
    return {
        "resultats": [
            {
                "id": id_,
                "chemin": chemin,
                "client": cli,
                "extrait": texte if len(texte) <= 600 else texte[:600] + " […]",
                "page": page,
                # utile pour comprendre le RAG dans l'onglet Events d'adk web :
                "rang_vecteur": rv,
                "rang_texte": rt,
                "score": round(float(score), 4),
            }
            for id_, chemin, cli, texte, page, rv, rt, score in lignes
        ]
    }


def lire_regle(id: str) -> dict:
    """Retourne le texte intégral d'une règle à partir de son identifiant (ex. "42.5").

    Indique aussi les règles auxquelles elle renvoie ("cf. ..."), qu'il peut être
    nécessaire de lire à leur tour pour répondre complètement.

    Args:
        id: identifiant numérique de la règle, ex. "42.5" ou "3.1.2".
    """
    id = id.strip().rstrip(".")
    with connexion() as conn:
        ligne = conn.execute(
            "SELECT id, chemin, client, texte, page, renvois FROM regles WHERE id = %s", (id,)
        ).fetchone()
        if not ligne:
            return {"erreur": f"Aucune règle {id}. Utilise lister_section pour voir les ids existants."}
        id_, chemin, cli, texte, page, renvois = ligne
        cibles = conn.execute(
            "SELECT id, chemin FROM regles WHERE id = ANY(%s) ORDER BY ordre", (renvois,)
        ).fetchall()
    return {
        "id": id_, "chemin": chemin, "client": cli, "page": page, "texte": texte,
        "renvois": [{"id": i, "chemin": c} for i, c in cibles],
    }


def lister_section(section: str) -> dict:
    """Liste les règles d'une section ou sous-section (ids et chemins), dans l'ordre du document.

    Utile pour avoir une vue d'ensemble d'un thème, ou retrouver une règle voisine.

    Args:
        section: numéro de section, ex. "42" (toute la section) ou "42.5" (une sous-section).
    """
    section = section.strip().rstrip(".")
    with connexion() as conn:
        lignes = conn.execute(
            """SELECT id, chemin, client FROM regles
               WHERE id = %(s)s OR id LIKE %(s)s || '.%%' ORDER BY ordre""",
            {"s": section},
        ).fetchall()
    if not lignes:
        return {"erreur": f"Section {section} introuvable."}
    return {"section": section, "regles": [{"id": i, "chemin": c, "client": cl} for i, c, cl in lignes]}


# --- calculer : évaluation arithmétique SÛRE (jamais eval() sur un texte venant d'un LLM) ---
_OPERATEURS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
    ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FONCTIONS = {"min": min, "max": max, "round": round, "abs": abs}


def _evaluer(noeud: ast.AST) -> float:
    match noeud:
        case ast.Expression(body=b):
            return _evaluer(b)
        case ast.Constant(value=v) if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v
        case ast.BinOp(left=g, op=op, right=d) if type(op) in _OPERATEURS:
            if isinstance(op, ast.Pow) and abs(_evaluer(d)) > 100:
                raise ValueError("exposant trop grand")
            return _OPERATEURS[type(op)](_evaluer(g), _evaluer(d))
        case ast.UnaryOp(op=op, operand=o) if type(op) in _OPERATEURS:
            return _OPERATEURS[type(op)](_evaluer(o))
        case ast.Call(func=ast.Name(id=nom), args=args, keywords=[]) if nom in _FONCTIONS:
            return _FONCTIONS[nom](*[_evaluer(a) for a in args])
    raise ValueError(f"élément non autorisé : {ast.dump(noeud)[:60]}")


def calculer(expression: str) -> dict:
    """Calcule une expression arithmétique de façon exacte.

    À utiliser pour TOUT calcul (totaux, plafonds × nombre de jours, pourcentages,
    dépassements) plutôt que de calculer de tête.
    Opérations autorisées : + - * / // % ** et parenthèses, fonctions min, max, round, abs.
    Utiliser le point comme séparateur décimal. Ex. : "min(3 * 25.5, 70)" ou "1250 * 0.15".

    Args:
        expression: l'expression à calculer.
    """
    try:
        resultat = _evaluer(ast.parse(expression, mode="eval"))
        if isinstance(resultat, float):
            resultat = round(resultat, 6)
        return {"expression": expression, "resultat": resultat}
    except ZeroDivisionError:
        return {"erreur": "division par zéro"}
    except (SyntaxError, ValueError, TypeError) as e:
        return {"erreur": f"expression invalide : {e}"}
