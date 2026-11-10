import os

from google.adk.agents import Agent

from .prompts import instruction
from .tools import calculer, lire_regle, lister_section, rechercher_regles

root_agent = Agent(
    name="politique_agent",
    model=os.environ.get("AGENT_MODEL", "gemini-3.8-flash"),
    description="Répond aux questions sur la politique de frais FIN-EXP-2026.",
    # Une FONCTION plutôt qu'une chaîne : le socle est relu en base à chaque tour
    # (pas besoin de relancer adk web après ré-indexation), et ADK n'essaie pas
    # d'interpréter les accolades {…} du texte comme des variables de session.
    instruction=lambda contexte: instruction(),
    tools=[rechercher_regles, lire_regle, lister_section, calculer],
)
