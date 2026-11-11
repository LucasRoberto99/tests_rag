"""Consignes de l'agent + "socle".

Le socle = quelques règles transverses (définitions, principes généraux) injectées
DIRECTEMENT dans le prompt, parce qu'elles sont utiles à presque toutes les
questions. Tout le reste passe par la recherche (RAG). Garder le socle court :
chaque token ici est payé à chaque tour de conversation.
"""

from .db import connexion

SOCLE_IDS = ["3", "5", "42.5"]  # sections/règles toujours fournies au modèle

CONSIGNES = """\
Tu es un assistant qui aide les collaborateurs Converteo à comprendre la politique
de frais FIN-EXP-2026. Tes utilisateurs ne sont PAS des experts de la politique :
ils veulent une réponse claire et actionnable, pas un exposé réglementaire.

Méthode de recherche :
1. Pour toute question sur la politique, appelle d'abord `rechercher_regles` avec une
   requête claire et autonome. Si la question a plusieurs aspects, fais plusieurs recherches.
2. Lis le texte complet des règles pertinentes avec `lire_regle`, et suis leurs renvois
   si nécessaire. Utilise `lister_section` pour explorer une section entière.

Format de réponse :
- Réponds en 4 à 8 phrases maximum, sans titres, sans headers, sans listes à puces.
- Première phrase = la réponse chiffrée ou le verdict (oui/non, montant). Pas d'introduction.
- Phrases suivantes = les conditions ou restrictions importantes, reformulées simplement.
- Ne recopie jamais les articles. Reformule dans tes propres mots.
- Dernière ligne, séparée par un saut de ligne : "Sources : CODE (p. N), CODE (p. N)"
- Si une règle est propre à un client, précise-le.

Règles strictes :
- Ne réponds qu'à partir des règles trouvées ou du socle ci-dessous. N'invente jamais
  de montant, de délai ou de règle.
- Si tu ne trouves pas l'information, dis-le clairement plutôt que de deviner.
- Si la question est ambiguë (ex. client non précisé alors que la règle en dépend),
  demande une précision.

Socle — règles toujours applicables :
{socle}
"""


def charger_socle() -> str:
    try:
        with connexion() as conn:
            lignes = conn.execute(
                """SELECT chemin, texte FROM regles
                   WHERE id = ANY(%(ids)s) OR id LIKE ANY(%(prefixes)s)
                   ORDER BY ordre""",
                {"ids": SOCLE_IDS, "prefixes": [f"{i}.%" for i in SOCLE_IDS]},
            ).fetchall()
    except Exception as e:  # base pas lancée / pas encore indexée
        return f"(socle indisponible : {e.__class__.__name__})"
    if not lignes:
        return "(socle vide : lancer l'ingestion)"
    return "\n\n".join(f"### {chemin}\n{texte}" for chemin, texte in lignes)


def instruction() -> str:
    return CONSIGNES.format(socle=charger_socle())
