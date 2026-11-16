"""Les 3 outils de l'agent : l'index, le sommaire, et "aller à la page".

ADK transforme automatiquement chaque fonction en "tool" : le NOM, les TYPES des
paramètres et la DOCSTRING sont envoyés au LLM, qui s'en sert pour décider quand
et comment appeler l'outil. Les docstrings sont donc des consignes pour le modèle.

L'unité est l'ARTICLE, identifié par son code. Les blocs sans code (matrices,
tableaux) sont identifiés par leur numéro de bloc.

Les docstrings et messages ne citent aucun code, client ou numéro de section de
la politique : ils restent justes quand le PDF est remplacé (docs/contrat-format.md).
"""

import re
from typing import Optional

from .db import clients_connus, connexion, decrire_renvois, normaliser_client, rechercher_articles

K_RESULTATS = 8   # articles renvoyés par rechercher_regles (courts : médiane ~200 caractères)
MAX_CODES = 20    # codes acceptés par appel à lire_regle


def rechercher_regles(question: str, client: Optional[str] = None) -> dict:
    """Recherche les articles de la politique les plus pertinents pour une question.

    À utiliser en PREMIER pour toute question sur la politique. Reformule la question
    de l'utilisateur en une requête claire et autonome (ex. "plafond de remboursement
    d'un repas client"). Si la question a plusieurs aspects, fais plusieurs recherches.

    Les résultats sont classés par pertinence, mais ce classement ne filtre pas :
    juge toi-même quels articles s'appliquent. Chaque article est accompagné de ses
    renvois (codes et titres seulement) : lis ceux dont tu as besoin avec lire_regle.

    Args:
        question: la requête de recherche, en français.
        client: nom du client si la question en mentionne un, tel qu'il est écrit.
            Les règles générales et celles de ce client sont cherchées. Sans client,
            seules les règles générales sont cherchées.

    Returns:
        resultats : les articles trouvés (code, chemin, client, page, texte, renvois).
        avertissement : présent si le client ne correspond à aucun client ayant des
            règles propres ; seules les règles générales sont alors renvoyées.
    """
    # Un client inconnu n'est PAS une erreur qui listerait les clients : la liste
    # est une règle de la politique, que la recherche doit trouver comme les autres.
    # Lister les clients ici permettait à l'agent de les énumérer avec un faux nom,
    # puis d'interroger leurs règles une à une (eval_agent.py, 16/11/2026).
    avertissement = None
    with connexion() as conn:
        try:
            officiel = normaliser_client(client, clients_connus(conn))
        except ValueError:
            officiel = None
            avertissement = (f"« {client} » ne correspond à aucun client ayant des règles "
                             "propres dans la politique : seules les règles générales sont "
                             "renvoyées. Ce n'est pas une décision sur ce client : cherche "
                             "les règles qui définissent quels clients sont admis.")
        lignes = rechercher_articles(conn, question, officiel, k=K_RESULTATS)
        resultats = [
            {
                "code": l["code"],
                "chemin": l["chemin"],
                "client": l["client"],
                "page": l["page"],
                "texte": l["texte"],
                "renvois": decrire_renvois(conn, l["renvois"]),
            }
            for l in lignes
        ]
    reponse = {"client": officiel, "resultats": resultats}
    if avertissement:
        reponse["avertissement"] = avertissement
    return reponse


def normaliser_codes(codes: list[str]) -> list[str]:
    """" abc-def-001 ", "ABC - DEF - 001" -> "ABC-DEF-001" ; "12.3." -> "12.3".
    Dédoublonne en gardant le premier."""
    propres = []
    for c in codes:
        c = re.sub(r"\s+", "", str(c)).upper().rstrip(".")
        if c and c not in propres:
            propres.append(c)
    return propres


def lire_regle(codes: list[str]) -> dict:
    """Retourne le texte intégral d'un ou plusieurs articles à partir de leurs codes.

    Lis en un seul appel tous les articles dont tu as besoin : ceux trouvés par
    rechercher_regles, leurs renvois, ou ceux d'une section listée par lister_section.
    Chaque article est renvoyé avec ses propres renvois (codes et titres), qu'il peut
    être nécessaire de lire à leur tour.

    Args:
        codes: liste de codes d'articles (au plus 20), tels qu'ils apparaissent dans
            les résultats ou les renvois. Les blocs sans code se lisent par leur numéro.

    Returns:
        articles : les articles trouvés, dans l'ordre du document.
        erreurs : un message par code inconnu (les autres codes sont quand même lus).
    """
    if isinstance(codes, str):  # tolérance : un seul code passé comme chaîne
        codes = [codes]
    codes = normaliser_codes(codes)
    erreurs = []
    if len(codes) > MAX_CODES:
        erreurs.append(f"{len(codes)} codes demandés, seuls les {MAX_CODES} premiers sont lus : "
                       "refais un appel pour les suivants.")
        codes = codes[:MAX_CODES]
    with connexion() as conn:
        lignes = conn.execute(
            """SELECT code, chemin, client, page, texte, renvois FROM articles
               WHERE code = ANY(%s) ORDER BY ordre""",
            (codes,),
        ).fetchall()
        articles = [
            {"code": code, "chemin": chemin, "client": cli, "page": page, "texte": texte,
             "renvois": decrire_renvois(conn, renvois)}
            for code, chemin, cli, page, texte, renvois in lignes
        ]
    trouves = {a["code"] for a in articles}
    erreurs += [f"Aucun article {c}. Utilise rechercher_regles ou lister_section pour trouver le bon code."
                for c in codes if c not in trouves]
    sortie = {"articles": articles}
    if erreurs:
        sortie["erreurs"] = erreurs
    return sortie


def lister_section(section: str) -> dict:
    """Liste les articles d'une section (codes et titres), dans l'ordre du document.

    C'est le sommaire : utile pour avoir une vue d'ensemble d'un thème, retrouver un
    article voisin, ou suivre un renvoi vers une section entière ("section 13").
    Lis ensuite les articles utiles avec lire_regle.

    Args:
        section: numéro de section, tel qu'il apparaît dans le chemin d'un article
            ou dans un renvoi (« section N »).
    """
    section = re.sub(r"(?i)^\s*(section|§)\s*", "", section).strip().rstrip(".")
    with connexion() as conn:
        tete = conn.execute(
            "SELECT titre, client FROM sections WHERE numero = %s", (section,)
        ).fetchone()
        if not tete:
            numeros = [n for (n,) in conn.execute("SELECT numero FROM sections ORDER BY ordre")]
            plage = f"{numeros[0]} à {numeros[-1]}" if numeros else "aucune : lancer l'ingestion"
            return {"erreur": f"Section {section} introuvable (sections {plage})."}
        lignes = conn.execute(
            "SELECT code, titre FROM articles WHERE section = %s ORDER BY ordre", (section,)
        ).fetchall()
    return {"section": section, "titre": tete[0], "client": tete[1],
            "articles": [{"code": c, "titre": t} for c, t in lignes]}
