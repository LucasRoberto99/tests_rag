"""Évaluation de la RECHERCHE seule (sans LLM ni agent).

Usage :
    python eval/eval_recherche.py                 # k = 8, eval/cas_recherche.yaml
    python eval/eval_recherche.py --k 5 --detail  # affiche aussi les résultats de chaque cas
    python eval/eval_recherche.py --verifier      # contrôle le fichier de cas, sans base ni API

But : trancher si le filtre client est utile (docs/revue-rag.md, « Évaluation »).
Chaque cas est lancé deux fois, sur le MÊME embedding de question :
  - avec filtre  : client IS NULL OR client = <client du cas> ;
  - sans filtre  : aucun filtre, le nom du client n'est que dans le texte de la question.

Deux mesures, sur les k premiers résultats :
  - rappel        : part des codes attendus présents ;
  - contamination : nombre de résultats appartenant à un AUTRE client que celui du
                    cas (pour un cas sans client : tout article client).
Les codes interdits trouvés sont signalés à part.
"""

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE / "agents"))

CAS_PAR_DEFAUT = RACINE / "eval" / "cas_recherche.yaml"
ARTICLES = RACINE / "data" / "articles.jsonl"


@dataclass
class Cas:
    id: str
    question: str
    client: str | None
    attendus: list[str]
    interdits: list[str] = field(default_factory=list)
    commentaire: str = ""


def charger_cas(chemin: Path) -> list[Cas]:
    """Lit et valide le fichier YAML ; lève ValueError avec un message clair."""
    donnees = yaml.safe_load(chemin.read_text(encoding="utf-8"))
    if not isinstance(donnees, dict) or not isinstance(donnees.get("cas"), list):
        raise ValueError(f"{chemin} : clé racine « cas » (liste) attendue")
    cas, vus = [], set()
    for i, brut in enumerate(donnees["cas"], start=1):
        manquants = {"id", "question", "attendus"} - set(brut)
        if manquants:
            raise ValueError(f"cas n° {i} : champ(s) manquant(s) {sorted(manquants)}")
        inconnus = set(brut) - {"id", "question", "client", "attendus", "interdits", "commentaire"}
        if inconnus:
            raise ValueError(f"cas {brut['id']} : champ(s) inconnu(s) {sorted(inconnus)}")
        if brut["id"] in vus:
            raise ValueError(f"identifiant en double : {brut['id']}")
        vus.add(brut["id"])
        if not brut["attendus"]:
            raise ValueError(f"cas {brut['id']} : au moins un code attendu")
        cas.append(Cas(id=str(brut["id"]), question=str(brut["question"]),
                       client=brut.get("client") or None,
                       attendus=[str(c).strip().upper() for c in brut["attendus"]],
                       interdits=[str(c).strip().upper() for c in brut.get("interdits") or []],
                       commentaire=str(brut.get("commentaire") or "").strip()))
    return cas


def verifier_codes(cas: list[Cas], codes_connus: set[str], clients: list[str]) -> list[str]:
    """Codes attendus / interdits inexistants, clients inconnus, contradictions."""
    from politique_agent.db import normaliser_client
    problemes = []
    for c in cas:
        for code in c.attendus + c.interdits:
            if code not in codes_connus:
                problemes.append(f"{c.id} : code inconnu {code}")
        if set(c.attendus) & set(c.interdits):
            problemes.append(f"{c.id} : codes à la fois attendus et interdits "
                             f"{sorted(set(c.attendus) & set(c.interdits))}")
        try:
            normaliser_client(c.client, clients)
        except ValueError as e:
            problemes.append(f"{c.id} : {e}")
    return problemes


def mesurer(c: Cas, client: str | None, resultats: list[dict]) -> dict:
    codes = [r["code"] for r in resultats]
    trouves = [a for a in c.attendus if a in codes]
    return {
        "rappel": len(trouves) / len(c.attendus),
        "manquants": [a for a in c.attendus if a not in codes],
        "contamination": sum(1 for r in resultats if r["client"] is not None and r["client"] != client),
        "interdits": [x for x in c.interdits if x in codes],
        "resultats": resultats,
    }


def afficher(cas: list[Cas], mesures: dict[str, dict[str, dict]], k: int, detail: bool) -> None:
    modes = [("filtre", "avec filtre"), ("libre", "sans filtre")]
    print(f"\nk = {k}   rappel = part des codes attendus dans les k résultats   "
          f"contam. = résultats d'un autre client\n")
    entete = f"{'cas':34} {'client':13} | {'rappel':>7} {'contam.':>7} {'interd.':>7} | " \
             f"{'rappel':>7} {'contam.':>7} {'interd.':>7}"
    print(f"{'':48} | {'—— avec filtre client ——':^23} | {'—— sans filtre ——':^23}")
    print(entete)
    print("-" * len(entete))
    for c in cas:
        m = mesures[c.id]
        cellules = [f"{m[mo]['rappel']:>7.0%} {m[mo]['contamination']:>7} {len(m[mo]['interdits']):>7}"
                    for mo, _ in modes]
        print(f"{c.id[:34]:34} {(c.client or '—')[:13]:13} | {cellules[0]} | {cellules[1]}")
    print("-" * len(entete))
    n = len(cas)
    totaux = []
    for mo, _ in modes:
        rappel = sum(mesures[c.id][mo]["rappel"] for c in cas) / n
        contam = sum(mesures[c.id][mo]["contamination"] for c in cas)
        interd = sum(len(mesures[c.id][mo]["interdits"]) for c in cas)
        totaux.append(f"{rappel:>7.0%} {contam:>7} {interd:>7}")
    print(f"{'TOTAL (rappel moyen, sommes)':48} | {totaux[0]} | {totaux[1]}")
    for mo, nom in modes:
        complets = sum(1 for c in cas if mesures[c.id][mo]["rappel"] == 1)
        propres = sum(1 for c in cas if mesures[c.id][mo]["contamination"] == 0)
        print(f"  {nom:12} : {complets}/{n} cas avec rappel complet, {propres}/{n} cas sans contamination")

    print("\nCodes attendus manquants :")
    rien = True
    for c in cas:
        for mo, nom in modes:
            if mesures[c.id][mo]["manquants"]:
                rien = False
                print(f"  {c.id} ({nom}) : {', '.join(mesures[c.id][mo]['manquants'])}")
    if rien:
        print("  aucun")

    if detail:
        for c in cas:
            print(f"\n=== {c.id} — {c.question}  [client : {c.client or '—'}]")
            for mo, nom in modes:
                print(f"  {nom} :")
                for i, r in enumerate(mesures[c.id][mo]["resultats"], start=1):
                    marque = "✓" if r["code"] in c.attendus else ("✗" if r["code"] in c.interdits else " ")
                    rv = r["rang_vec"] if r["rang_vec"] is not None else "-"
                    rt = r["rang_txt"] if r["rang_txt"] is not None else "-"
                    print(f"    {i:>2}. {marque} {r['code']:13} {(r['client'] or ''):13} "
                          f"vec {rv!s:>2} txt {rt!s:>2} score {float(r['score']):.4f}  {r['titre']}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--cas", type=Path, default=CAS_PAR_DEFAUT, help="fichier YAML des cas")
    p.add_argument("--k", type=int, default=8, help="nombre de résultats évalués (défaut : 8)")
    p.add_argument("--detail", action="store_true", help="affiche les k résultats de chaque cas")
    p.add_argument("--verifier", action="store_true",
                   help="contrôle seulement le fichier de cas contre data/articles.jsonl (sans base ni API)")
    args = p.parse_args()

    try:
        cas = charger_cas(args.cas)
    except (ValueError, yaml.YAMLError) as e:
        sys.exit(f"Fichier de cas invalide : {e}")
    print(f"{len(cas)} cas chargés depuis {args.cas}")

    if args.verifier:
        if not ARTICLES.exists():
            sys.exit(f"{ARTICLES} introuvable : lancer ingestion/decouper.py")
        articles = [json.loads(l) for l in ARTICLES.read_text(encoding="utf-8").splitlines() if l.strip()]
        clients = list(dict.fromkeys(a["client"] for a in articles if a["client"]))
        problemes = verifier_codes(cas, {a["code"] for a in articles}, clients)
        for pb in problemes:
            print(f"  ✗ {pb}")
        if problemes:
            sys.exit(1)
        print("Fichier de cas valide (codes et clients connus).")
        return

    from politique_agent.db import clients_connus, connexion, embedder, normaliser_client, rechercher_articles

    with connexion() as conn:
        codes_connus = {c for (c,) in conn.execute("SELECT code FROM articles").fetchall()}
        clients = clients_connus(conn)
        if not codes_connus:
            sys.exit("Table articles vide : lancer l'ingestion (voir README).")
        problemes = verifier_codes(cas, codes_connus, clients)
        if problemes:
            for pb in problemes:
                print(f"  ✗ {pb}")
            sys.exit("Corriger le fichier de cas avant l'évaluation.")

        # Un seul appel d'embedding pour toutes les questions, réutilisé par les deux modes.
        vecteurs = embedder([c.question for c in cas], tache="RETRIEVAL_QUERY")
        mesures: dict[str, dict[str, dict]] = {}
        for c, emb in zip(cas, vecteurs):
            client = normaliser_client(c.client, clients)
            mesures[c.id] = {
                mode: mesurer(c, client, rechercher_articles(conn, c.question, client, k=args.k,
                                                             filtrer_client=filtrer, emb=emb))
                for mode, filtrer in (("filtre", True), ("libre", False))
            }
    afficher(cas, mesures, args.k, args.detail)


if __name__ == "__main__":
    main()
