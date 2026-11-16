import os
from collections.abc import Sequence

from google.adk.agents import Agent

from .prompts import instruction
from .tools import lire_regle, lister_section, rechercher_regles

MODELE = os.environ.get("AGENT_MODEL", "gemini-3.8-flash")


def creer_agent(extraits: Sequence[str] = (), nom: str = "politique_agent") -> Agent:
    """L'agent. `extraits` : articles injectés d'office, pour l'évaluation seulement
    (eval/eval_agent.py --socle) ; l'agent réel n'en reçoit aucun."""
    return Agent(
        name=nom,
        model=MODELE,
        description="Répond aux questions sur la politique de frais en vigueur.",
        # Une FONCTION plutôt qu'une chaîne : ADK n'essaie pas d'interpréter les
        # accolades {…} du texte comme des variables de session, et les extraits
        # éventuels sont relus en base à chaque tour.
        instruction=lambda contexte: instruction(extraits),
        tools=[rechercher_regles, lire_regle, lister_section],
    )


root_agent = creer_agent()
