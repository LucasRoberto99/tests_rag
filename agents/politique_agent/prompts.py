"""Consignes de l'agent + "socle".

Le socle = quelques articles transverses (hiérarchie des règles, états d'une
demande, ordre de calcul) injectés DIRECTEMENT dans le prompt, parce qu'ils sont
utiles à presque toutes les questions. Tout le reste passe par la recherche (RAG).
Garder le socle court : chaque token ici est payé à chaque tour de conversation
(environ 9 000 caractères aujourd'hui).
"""

from .db import connexion

# Toujours fournis au modèle : les articles des sections 3 (hiérarchie) et
# 5 (états d'une demande), et le bloc 42.5 (ordre de calcul).
SOCLE = ["3", "5", "42.5"]  # numéros de section ou codes d'articles / de blocs

CONSIGNES = """\
Tu es un assistant qui aide les collaborateurs Converteo à comprendre la politique
de frais FIN-EXP-2026. Tes utilisateurs ne sont PAS des experts de la politique :
ils veulent une réponse claire et actionnable, pas un exposé réglementaire.

Méthode de recherche :
1. Pour toute question sur la politique, appelle d'abord `rechercher_regles` avec une
   requête claire et autonome. Si la question a plusieurs aspects, fais plusieurs recherches.
   Si la dépense concerne un client, passe son nom dans `client`.
2. Chaque article est identifié par son code (ex. CLI-HER-003) ; les matrices de décision
   par leur numéro (ex. 42.5). Les résultats donnent le texte des articles trouvés et
   leurs renvois (codes et titres seulement).
3. Suis les renvois utiles en lisant plusieurs articles en un seul appel :
   `lire_regle(["FIN-HIE-007", "GEO-ZON-005"])`. Pour un renvoi vers une section entière,
   utilise `lister_section` puis `lire_regle`.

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

Socle — articles toujours applicables :
{socle}
"""


def charger_socle() -> str:
    try:
        with connexion() as conn:
            lignes = conn.execute(
                """SELECT chemin, texte FROM articles
                   WHERE section = ANY(%(ids)s) OR code = ANY(%(ids)s)
                   ORDER BY ordre""",
                {"ids": SOCLE},
            ).fetchall()
    except Exception as e:  # base pas lancée / pas encore indexée
        return f"(socle indisponible : {e.__class__.__name__})"
    if not lignes:
        return "(socle vide : lancer l'ingestion)"
    return "\n\n".join(f"### {chemin}\n{texte}" for chemin, texte in lignes)


def instruction() -> str:
    return CONSIGNES.format(socle=charger_socle())
