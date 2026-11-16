"""Évaluation de l'AGENT complet (recherche + raisonnement + réponse).

eval_recherche.py mesure la recherche seule. Ce script pose chaque question des cas
à l'agent ADK réel (vrais appels Gemini) et mesure ce qu'il en fait :

  - citations    : part des codes attendus cités dans la réponse (ligne « Sources : ») ;
  - consultés    : part des codes attendus dont l'agent a eu le TEXTE sous les yeux
                   (renvoyés par rechercher_regles ou lire_regle). Consultés mais non
                   cités = problème de raisonnement ; non consultés = problème de recherche ;
  - verdict      : la réponse contient l'une des formulations du champ `verdict` du cas
                   (montant, « suspendu »…). Seulement pour les cas qui en ont un ;
  - contamination: codes cités qui appartiennent à un autre client que celui du cas ;
  - appels d'outils, tokens d'entrée / de sortie, durée.

Usage :
    python eval/eval_agent.py                          # l'agent tel qu'il est (aucun article injecté)
    python eval/eval_agent.py --socle 3,5,42.5         # compare avec ces articles injectés d'office
    python eval/eval_agent.py --ids taxi-nuit,minibar --detail
    python eval/eval_agent.py --repetitions 3          # le LLM varie : moyenne sur 3 passages

Chaque passage coûte des appels Gemini (environ 20 cas x 2 à 5 appels par variante).
Les résultats bruts sont enregistrés dans eval/resultats/agent-<date>.json.
"""

import argparse
import asyncio
import json
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "agents"))
sys.path.insert(0, str(RACINE / "eval"))
sys.path.insert(0, str(RACINE / "ingestion"))

from eval_recherche import CAS_PAR_DEFAUT, Cas, charger_cas  # noqa: E402

DOSSIER_RESULTATS = RACINE / "eval" / "resultats"
APP = "eval_agent"


# ---------------------------------------------------------------------------
# Lecture de la réponse
# ---------------------------------------------------------------------------

def codes_cites(texte: str, motif_code: str) -> list[str]:
    """Codes cités dans la réponse : tous les codes d'article, plus les numéros de
    bloc (« 12.3 ») de la ligne « Sources : ». Les pages (« p. 12 ») sont ignorées."""
    codes = re.findall(rf"\b{motif_code}\b", texte)
    sources = re.search(r"(?im)^\s*sources?\s*:(.*)$", texte)
    if sources:
        sans_pages = re.sub(r"p\.\s*\d+", "", sources.group(1))
        codes += re.findall(r"\b\d{1,3}\.\d{1,3}\b", sans_pages)
    return list(dict.fromkeys(codes))


def normaliser(s: str) -> str:
    """Pour comparer un verdict : minuscules, sans accents ni espaces, « , » -> « . »,
    « euros » -> « € ». « 155 euros », « 155 € » et « 155€ » donnent « 155€ »."""
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s+", "", s).replace(",", ".")
    return re.sub(r"euros?", "€", s)


def verdict_ok(c: Cas, reponse: str) -> bool | None:
    if not c.verdict:
        return None
    r = normaliser(reponse)
    return any(normaliser(v) in r for v in c.verdict)


# ---------------------------------------------------------------------------
# Exécution d'un cas
# ---------------------------------------------------------------------------

async def interroger(agent, question: str) -> dict:
    """Une question, une session neuve. Renvoie la réponse et la trace des outils."""
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    runner = InMemoryRunner(agent=agent, app_name=APP)
    session = await runner.session_service.create_session(app_name=APP, user_id="eval")
    message = types.Content(role="user", parts=[types.Part(text=question)])

    appels, vus, textes = [], [], []
    entree = sortie = 0
    debut = time.perf_counter()
    async for ev in runner.run_async(user_id="eval", session_id=session.id, new_message=message):
        if ev.usage_metadata:
            entree += ev.usage_metadata.prompt_token_count or 0
            sortie += (ev.usage_metadata.candidates_token_count or 0) + \
                      (ev.usage_metadata.thoughts_token_count or 0)
        for fc in ev.get_function_calls():
            appels.append({"outil": fc.name, "args": dict(fc.args or {})})
        for fr in ev.get_function_responses():
            rep = fr.response or {}
            for cle in ("resultats", "articles"):          # rechercher_regles / lire_regle
                if fr.name != "lister_section":            # lister_section : titres seulement
                    vus += [a["code"] for a in rep.get(cle) or [] if isinstance(a, dict) and "code" in a]
        if ev.is_final_response() and ev.content and ev.content.parts:
            textes += [p.text for p in ev.content.parts if p.text]
    return {"reponse": "\n".join(textes).strip(), "appels": appels,
            "vus": list(dict.fromkeys(vus)), "tokens_entree": entree, "tokens_sortie": sortie,
            "duree": time.perf_counter() - debut}


def mesurer(c: Cas, client: str | None, trace: dict, clients_par_code: dict, motif: str) -> dict:
    cites = [x for x in codes_cites(trace["reponse"], motif) if x in clients_par_code]
    return {
        **trace,
        "cites": cites,
        "citations": sum(a in cites for a in c.attendus) / len(c.attendus),
        "consultes": sum(a in trace["vus"] for a in c.attendus) / len(c.attendus),
        "manquants_cites": [a for a in c.attendus if a not in cites],
        "manquants_vus": [a for a in c.attendus if a not in trace["vus"]],
        "verdict": verdict_ok(c, trace["reponse"]),
        "contamination": [x for x in cites
                          if clients_par_code[x] is not None and clients_par_code[x] != client],
        "interdits": [x for x in c.interdits if x in cites],
    }


# ---------------------------------------------------------------------------
# Affichage
# ---------------------------------------------------------------------------

def moyenne(valeurs):
    valeurs = [v for v in valeurs if v is not None]
    return sum(valeurs) / len(valeurs) if valeurs else None


def afficher(cas: list[Cas], res: dict[str, dict[str, list[dict]]], noms: list[str], detail: bool) -> None:
    """res[variante][cas.id] -> liste des mesures (une par répétition)."""
    print()
    entete = (f"{'':3} {'variante':26} | {'citations':>9} {'consultés':>9} {'verdict':>9} "
              f"{'contam.':>7} {'outils':>6} {'tok. entrée':>11} {'tok. sortie':>11} {'durée':>6} {'err.':>4}")
    print(entete)
    print("-" * len(entete))
    for i, nom in enumerate(noms, start=1):
        m = [x for c in cas for x in res[nom][c.id] if "erreur" not in x]
        err = sum(1 for c in cas for x in res[nom][c.id] if "erreur" in x)
        verdicts = [x["verdict"] for x in m if x["verdict"] is not None]
        v = f"{sum(verdicts)}/{len(verdicts)}" if verdicts else "—"
        if not m:
            print(f"{i:>2}. {nom:26} | aucune mesure ({err} erreur(s))")
            continue
        print(f"{i:>2}. {nom:26} | {moyenne([x['citations'] for x in m]):>9.0%} "
              f"{moyenne([x['consultes'] for x in m]):>9.0%} {v:>9} "
              f"{sum(len(x['contamination']) for x in m):>7} "
              f"{moyenne([len(x['appels']) for x in m]):>6.1f} "
              f"{moyenne([x['tokens_entree'] for x in m]):>11.0f} "
              f"{moyenne([x['tokens_sortie'] for x in m]):>11.0f} "
              f"{moyenne([x['duree'] for x in m]):>5.1f}s {err:>4}")

    print(f"\nPar cas : citations (verdict ✓/✗) — colonnes = variantes 1 à {len(noms)}")
    for c in cas:
        cellules = []
        for nom in noms:
            m = [x for x in res[nom][c.id] if "erreur" not in x]
            if not m:
                cellules.append(f"{'erreur':>12}")
                continue
            ok = [x["verdict"] for x in m if x["verdict"] is not None]
            v = "" if not ok else (" ✓" if all(ok) else " ✗" if not any(ok) else " ~")
            cellules.append(f"{moyenne([x['citations'] for x in m]):>10.0%}{v:2}")
        print(f"{c.id[:34]:34} " + " ".join(cellules))

    if detail:
        for c in cas:
            print(f"\n=== {c.id} — {c.question}  [client : {c.client or '—'}]")
            print(f"    attendus : {', '.join(c.attendus)}" +
                  (f"   verdict : {' | '.join(c.verdict)}" if c.verdict else ""))
            for nom in noms:
                for k, x in enumerate(res[nom][c.id], start=1):
                    rep = f" (passage {k})" if len(res[nom][c.id]) > 1 else ""
                    print(f"  --- {nom}{rep}")
                    if "erreur" in x:
                        print(f"      ERREUR : {x['erreur']}")
                        continue
                    for a in x["appels"]:
                        print(f"      → {a['outil']}({json.dumps(a['args'], ensure_ascii=False)})")
                    print(f"      non consultés : {x['manquants_vus'] or 'aucun'}   "
                          f"non cités : {x['manquants_cites'] or 'aucun'}   "
                          f"contamination : {x['contamination'] or 'aucune'}")
                    for ligne in x["reponse"].splitlines():
                        print(f"      | {ligne}")


# ---------------------------------------------------------------------------

async def principal(args) -> None:
    from decouper import MOTIF_CODE
    from politique_agent.agent import MODELE, creer_agent
    from politique_agent.db import clients_connus, connexion, normaliser_client

    cas = charger_cas(args.cas)
    if args.ids:
        voulus = [x.strip() for x in args.ids.split(",") if x.strip()]
        inconnus = set(voulus) - {c.id for c in cas}
        if inconnus:
            sys.exit(f"cas inconnus : {sorted(inconnus)}")
        cas = [c for c in cas if c.id in voulus]

    with connexion() as conn:
        clients_par_code = dict(conn.execute("SELECT code, client FROM articles").fetchall())
        clients = clients_connus(conn)
    if not clients_par_code:
        sys.exit("Base vide : lancer l'ingestion (extraire, decouper, indexer).")

    variantes = [("agent (aucun extrait)", ())]
    if args.socle:
        ids = tuple(x.strip() for x in args.socle.split(",") if x.strip())
        variantes.append((f"extraits {','.join(ids)}", ids))

    print(f"{len(cas)} cas, {len(variantes)} variante(s), {args.repetitions} passage(s) — modèle {MODELE}")
    res: dict[str, dict[str, list[dict]]] = {nom: {c.id: [] for c in cas} for nom, _ in variantes}
    for nom, ids in variantes:
        agent = creer_agent(extraits=ids, nom="politique_agent")
        for c in cas:
            client = normaliser_client(c.client, clients)
            for _ in range(args.repetitions):
                print(f"  {nom} · {c.id}", end="", flush=True)
                try:
                    trace = await interroger(agent, c.question)
                    m = mesurer(c, client, trace, clients_par_code, MOTIF_CODE)
                    print(f"  {m['citations']:.0%}")
                except Exception as e:  # une erreur d'API ne doit pas perdre tout le passage
                    m = {"erreur": f"{e.__class__.__name__}: {e}"}
                    print(f"  ERREUR {m['erreur'][:80]}")
                res[nom][c.id].append(m)

    noms = [nom for nom, _ in variantes]
    afficher(cas, res, noms, args.detail)

    DOSSIER_RESULTATS.mkdir(exist_ok=True)
    fichier = DOSSIER_RESULTATS / f"agent-{datetime.now():%Y%m%d-%H%M%S}.json"
    fichier.write_text(json.dumps({"modele": str(MODELE), "variantes": dict(variantes),
                                   "resultats": res}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
    print(f"\nRésultats bruts : {fichier.relative_to(RACINE)}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cas", type=Path, default=CAS_PAR_DEFAUT, help="fichier YAML des cas")
    p.add_argument("--ids", "--seulement", dest="ids",
                   help="ne lancer que ces cas (identifiants séparés par des virgules)")
    p.add_argument("--socle", help="ajoute une variante où ces sections / codes / blocs sont "
                                   "injectés d'office dans le prompt, ex. 3,5,42.5")
    p.add_argument("--repetitions", type=int, default=1, help="passages par cas (défaut : 1)")
    p.add_argument("--detail", action="store_true",
                   help="affiche, pour chaque cas, les appels d'outils et la réponse")
    asyncio.run(principal(p.parse_args()))


if __name__ == "__main__":
    main()
