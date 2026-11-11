"""Étape 2 — texte Markdown -> règles + fragments (les "chunks" du RAG).

Usage : python ingestion/decouper.py
Entrée : data/extrait.md   Sortie : data/regles.jsonl (une règle JSON par ligne)

Stratégie : découpage STRUCTUREL. Chaque numéro ("42", "42.5", "42.5.1") ouvre
une nouvelle règle, qui s'étend jusqu'au numéro suivant. C'est bien meilleur
qu'un découpage en blocs de N caractères pour un texte réglementaire : un chunk
= une idée complète, avec un identifiant citable.

Les règles longues sont ensuite sous-découpées en FRAGMENTS pour la recherche
(parent-document retrieval). La recherche vectorielle porte sur les fragments,
le LLM reçoit la règle complète.

⚠ Les regex ci-dessous sont génériques : à ajuster après avoir lu extrait.md.
"""

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
ENTREE = RACINE / "data" / "extrait.md"
SORTIE = RACINE / "data" / "regles.jsonl"

# Ligne qui ouvre une règle : "## 42.5 Repas", "**42.5.** Repas", "42.5 Les repas..."
# groupe 1 = numéro, groupe 2 = reste de la ligne
DEBUT_REGLE = re.compile(r"^\s*(?:#{1,6}\s*)?(?:\*\*|__)?\s*(\d{1,3}(?:\.\d{1,3})*)\.?(?:\*\*|__)?\s+(.+)$")
MARQUEUR_PAGE = re.compile(r"^<!-- page (\d+) -->$")
# Renvois vers d'autres règles : "cf. 12.3", "voir section 5", "article 42.5.1"
RENVOI = re.compile(r"\b(?:cf\.?|voir|selon|section|règle|article|paragraphe|§)\s*(\d{1,3}(?:\.\d{1,3})*)", re.I)
# Client concerné : "Client : ACME", "client Airbus"  (hérité par les sous-règles)
CLIENT = re.compile(r"\b[Cc]lient\s*:?\s*([A-Z][\w&-]+)")

TAILLE_MAX_CONSEILLEE = 3500  # caractères (~800 tokens) : au-delà, on prévient
CIBLE_FRAGMENT = 2000         # ~400-500 tokens : taille cible d'un fragment
MIN_FRAGMENT = 400            # en dessous, on fusionne avec le suivant

# Sous-titre interne (ex: "###### **FIN-PLA-002 - Plafond journalier global**")
SOUS_TITRE = re.compile(r"^\s*#{1,6}\s+\*?\*?[A-Z]")
# Début de tableau Markdown
DEBUT_TABLEAU = re.compile(r"^\s*\|")
# Ligne de séparation de tableau Markdown
SEP_TABLEAU = re.compile(r"^\s*\|[-|: ]+\|\s*$")


@dataclass
class Regle:
    id: str
    section: str
    titre: str
    chemin: str = ""
    client: str | None = None
    texte: str = ""
    renvois: list[str] = field(default_factory=list)
    page: int | None = None
    ordre: int = 0
    fragments: list[dict] = field(default_factory=list)


def numero(id_: str) -> list[int]:
    return [int(x) for x in id_.split(".")]


def est_suivant(prec: list[int] | None, nouv: list[int], est_titre: bool) -> bool:
    """Garde-fou contre les faux positifs ("2 000 € par mois", listes "1. ...") :
    un numéro n'est accepté que s'il suit logiquement le précédent.
    42.5 -> 42.5.x (enfant), 42.6 (frère), 43 / 43.1 (section suivante)...
    Tolérance : saut de 3 entre frères (numérotation trouée), saut de 5 entre
    sections — ou n'importe quel saut si la ligne est un titre Markdown (#)."""
    if prec is None:
        return True
    if len(nouv) == len(prec) + 1 and nouv[:-1] == prec:
        return True  # premier enfant (42 -> 42.1, ou 42 -> 42.5)
    for i in range(min(len(prec), len(nouv))):
        if nouv[:i] == prec[:i] and nouv[i] > prec[i]:
            saut_max = (5 if i == 0 else 3) if not est_titre else 10**6
            return nouv[i] - prec[i] <= saut_max and all(x == 1 for x in nouv[i + 1:])
        if nouv[i] != prec[i]:
            return False
    return False


def separer_titre(reste: str, ligne: str) -> tuple[str, str]:
    """Titre si la ligne est un titre Markdown / en gras / courte sans point final."""
    m = re.match(r"^(?:\*\*|__)?(.{3,90}?)(?:\*\*|__)\s*(.*)$", reste.strip())  # "Repas** Le plafond..."
    if m:
        return m.group(1).strip(), m.group(2).strip()
    reste = reste.strip().strip("*_").strip()
    if ligne.lstrip().startswith("#") or (len(reste) < 90 and not reste.endswith((".", ":", ";"))):
        return reste, ""
    return "", reste


def decouper(markdown: str) -> list[Regle]:
    regles: list[Regle] = []
    page = None
    prec = None
    rejets = []
    for ligne in markdown.splitlines():
        if m := MARQUEUR_PAGE.match(ligne.strip()):
            page = int(m.group(1))
            continue
        m = DEBUT_REGLE.match(ligne)
        if m and est_suivant(prec, numero(m.group(1)), ligne.lstrip().startswith("#")):
            id_ = m.group(1)
            titre, debut = separer_titre(m.group(2), ligne)
            regles.append(Regle(id=id_, section=id_.split(".")[0], titre=titre,
                                texte=debut, page=page, ordre=len(regles)))
            prec = numero(id_)
        elif regles:
            if m:
                rejets.append(ligne.strip()[:70])
            regles[-1].texte += "\n" + ligne
        # le texte avant la première règle (page de garde, sommaire) est ignoré

    if rejets:
        print(f"{len(rejets)} ligne(s) numérotée(s) NON reconnues comme règles (vérifier) :")
        for r in rejets[:10]:
            print("   ", r)
    return regles


# ---------------------------------------------------------------------------
# Fragmentation : sous-découpage des règles longues pour le parent-document
# retrieval. Les règles courtes gardent un seul fragment = le texte complet.
# ---------------------------------------------------------------------------

def _est_dans_tableau(lignes: list[str], i: int) -> bool:
    """True si la ligne i fait partie d'un tableau Markdown."""
    return bool(DEBUT_TABLEAU.match(lignes[i]))


def _decouper_en_blocs(texte: str) -> list[str]:
    """Découpe un texte en blocs logiques : sous-titres, paragraphes, tableaux
    (gardés entiers avec leur phrase d'introduction)."""
    lignes = texte.split("\n")
    blocs: list[str] = []
    bloc_courant: list[str] = []

    i = 0
    while i < len(lignes):
        ligne = lignes[i]

        # Sous-titre interne → nouveau bloc
        if SOUS_TITRE.match(ligne) and bloc_courant:
            blocs.append("\n".join(bloc_courant))
            bloc_courant = []

        # Début de tableau : on prend aussi la ligne d'intro (dernière non-vide du bloc)
        if DEBUT_TABLEAU.match(ligne) and not SEP_TABLEAU.match(ligne):
            # Garder le tableau entier
            table_lines: list[str] = []
            while i < len(lignes) and (DEBUT_TABLEAU.match(lignes[i]) or not lignes[i].strip()):
                table_lines.append(lignes[i])
                i += 1
                if i < len(lignes) and not DEBUT_TABLEAU.match(lignes[i]) and lignes[i].strip():
                    break
            # La ligne d'intro (dernière ligne non-vide avant le tableau) reste dans le bloc courant
            bloc_courant.extend(table_lines)
            continue

        # Double saut de ligne → fin de paragraphe
        if not ligne.strip() and bloc_courant and not bloc_courant[-1].strip():
            blocs.append("\n".join(bloc_courant))
            bloc_courant = []
            i += 1
            continue

        bloc_courant.append(ligne)
        i += 1

    if bloc_courant:
        blocs.append("\n".join(bloc_courant))

    return [b.strip() for b in blocs if b.strip()]


def fragmenter(regle: Regle) -> list[dict]:
    """Produit les fragments d'une règle. Si la règle est courte, un seul fragment."""
    texte = regle.texte.strip()
    prefixe = f"[{regle.chemin}]\n"

    if len(texte) <= CIBLE_FRAGMENT:
        return [{"id": regle.id, "ordre": 0, "texte": prefixe + texte}]

    blocs = _decouper_en_blocs(texte)

    # Fusionner les blocs trop petits avec le suivant
    fusionne: list[str] = []
    tampon = ""
    for bloc in blocs:
        if tampon:
            candidat = tampon + "\n\n" + bloc
        else:
            candidat = bloc
        if len(candidat) < MIN_FRAGMENT:
            tampon = candidat
        else:
            if tampon and len(tampon) >= MIN_FRAGMENT:
                fusionne.append(tampon)
                tampon = bloc
            else:
                tampon = candidat
    if tampon:
        if fusionne and len(tampon) < MIN_FRAGMENT:
            fusionne[-1] = fusionne[-1] + "\n\n" + tampon
        else:
            fusionne.append(tampon)

    # Si on n'a pas pu découper utilement, un seul fragment
    if len(fusionne) <= 1:
        return [{"id": regle.id, "ordre": 0, "texte": prefixe + texte}]

    fragments = []
    for i, bloc in enumerate(fusionne):
        frag_id = f"{regle.id}#{i + 1}"
        fragments.append({"id": frag_id, "ordre": i, "texte": prefixe + bloc})
    return fragments


def enrichir(regles: list[Regle]) -> None:
    """Calcule chemin, client hérité, renvois, et fragments."""
    par_id = {r.id: r for r in regles}
    for r in regles:
        r.texte = re.sub(r"\n{3,}", "\n\n", r.texte).strip()
        parties = r.id.split(".")
        ancetres = [par_id[".".join(parties[:i])] for i in range(1, len(parties))
                    if ".".join(parties[:i]) in par_id]
        r.chemin = " › ".join(f"{a.id} {a.titre}".strip() for a in ancetres + [r])
        if m := CLIENT.search(f"{r.titre}\n{r.texte}"):
            r.client = m.group(1)
        else:
            r.client = next((a.client for a in reversed(ancetres) if a.client), None)
        r.renvois = sorted({x for x in RENVOI.findall(r.texte) if x != r.id and x in par_id},
                           key=numero)
        r.fragments = fragmenter(r)


def main() -> None:
    regles = decouper(ENTREE.read_text(encoding="utf-8"))
    enrichir(regles)
    vides = [r for r in regles if not r.texte]
    regles = [r for r in regles if r.texte]  # les simples titres restent dans les "chemins"
    with SORTIE.open("w", encoding="utf-8") as f:
        for r in regles:
            f.write(json.dumps(asdict(r), ensure_ascii=False) + "\n")

    n_frags = sum(len(r.fragments) for r in regles)
    print(f"{len(regles)} règles, {n_frags} fragments -> {SORTIE}  ({len(vides)} titres sans texte écartés)")
    print(f"Sections : {sorted({r.section for r in regles}, key=int)}")
    print(f"Avec client : {sum(1 for r in regles if r.client)}  |  avec renvois : {sum(1 for r in regles if r.renvois)}")
    multi = [r for r in regles if len(r.fragments) > 1]
    if multi:
        print(f"{len(multi)} règle(s) sous-découpée(s) : {[(r.id, len(r.fragments)) for r in multi]}")
    longues = [r for r in regles if len(r.texte) > TAILLE_MAX_CONSEILLEE]
    if longues:
        print(f"⚠ {len(longues)} règle(s) longues (> {TAILLE_MAX_CONSEILLEE} car.) : "
              f"{[r.id for r in longues]} — envisager un sous-découpage")


if __name__ == "__main__":
    main()
