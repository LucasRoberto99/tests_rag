"""Étape 2 — texte Markdown -> articles (les unités du RAG).

Usage : python ingestion/decouper.py
Entrée : data/extrait.md   Sortie : data/articles.jsonl (un article JSON par ligne)

Stratégie (voir docs/revue-rag.md, §1) : UNE unité = UN ARTICLE.
- Chaque article codé ("###### **FIN-PLA-002 - Titre**") devient une ligne,
  identifiée par son code. Pas de sous-découpage par taille, pas de fusion des
  petits articles, pas de parent plus gros : les articles sont courts.
- Le texte situé dans une section mais hors de tout article (introduction de
  section, matrices, tableaux) devient un BLOC, unité à part entière identifiée
  par son numéro ("12" pour l'introduction de la section 12, "12.3" pour un bloc).
- Ce qui suit la fin du corps normatif (premier titre NON numéroté de même niveau
  qu'une section : journal, historique…) est informatif : il n'est PAS indexé.
- Le texte indexé (embedding et plein texte) est préfixé de son chemin :
  "[<section> <titre de section> › <code> <titre de l'article>]".

AUCUN contenu de la politique n'est écrit dans ce fichier (pas de numéro de
section, de code ou de nom de client) : seulement le FORMAT attendu, regroupé
plus bas sous « Contrat de format » et décrit dans docs/contrat-format.md.
Un administrateur peut remplacer le PDF : si le nouveau respecte le contrat,
l'ingestion fonctionne ; sinon elle s'arrête avec un rapport.

L'ingestion affiche un rapport et s'arrête (code de sortie 1) sur les
incohérences bloquantes : contrat de format non respecté (aucune section, aucun
article codé, aucune section client), code en double, article vide, code
réparable de plusieurs façons.
"""

import json
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
ENTREE = RACINE / "data" / "extrait.md"
SORTIE = RACINE / "data" / "articles.jsonl"

# ---------------------------------------------------------------------------
# Contrat de format (docs/contrat-format.md)
# Toutes les hypothèses sur la FORME du document sont ici, et seulement ici.
# ---------------------------------------------------------------------------

# Motif d'un code d'article : FIN-PLA-002, CLI-AUTH-004, CLI-LVMH-014…
MOTIF_CODE = r"[A-Z]{2,4}-[A-Z]{2,4}-\d{3}"
CODE = re.compile(rf"\b{MOTIF_CODE}\b")

MARQUEUR_PAGE = re.compile(r"^<!-- page (\d+) -->$")
# Titre de section numéroté : "### **12. Repas en déplacement**"
TITRE_SECTION = re.compile(r"^(#{1,4})\s*\*\*(\d{1,3})\.\s+(.+?)\*\*\s*$")
# Bloc numéroté sans code (matrice, tableau) : "##### **12.3 Titre**"
TITRE_BLOC = re.compile(r"^#{1,6}\s*\*\*(\d{1,3}\.\d{1,3})\.?\s+(.+?)\*\*\s*$")
# Titre d'article : "###### **ABC-DEF-001 - Titre de l'article**"
TITRE_ARTICLE = re.compile(rf"^#{{1,6}}\s*\*\*({MOTIF_CODE})\s+[-–]\s+(.+?)\*\*\s*$")
# Fin du corps normatif : premier titre NON numéroté d'un niveau égal ou
# supérieur à celui des titres de section (journal, historique…). Un titre non
# numéroté plus petit (sous-titre dans une section) reste dans la section.
TITRE = re.compile(r"^(#{1,6})\s+\S")

# Section client : son titre suit cette formulation, avec le nom du client à la
# fin. Les articles de cette section ont client = ce nom ; les autres sont
# généraux. Le document doit en contenir au moins une.
SECTION_CLIENT = re.compile(r"^Règles applicables aux missions (.+)$")

# ---------------------------------------------------------------------------

# Mot qui RESSEMBLE à un code, y compris abîmé par l'extraction :
#   "FIN-HIE-007" (intact), "FINHIE-007" (tiret supprimé par pymupdf4llm),
#   "FIN- DEF-013" (tiret suivi d'une espace), "TRP-<br>TAX-002" (cellule de tableau).
# (?<![\w-]) : jamais au milieu d'un code ("AUTH-004" dans "CLI-AUTH-004").
RESSEMBLE_CODE = re.compile(r"(?<![\w-])(?:[A-Z]{2,4}-(?:\s+|<br>)?[A-Z]{2,4}|[A-Z]{4,8})-\d{3}\b")

# Renvois vers une section entière ou un bloc :
#   "conformément à la section 13", "sections 34 à 39", "section 42.5",
#   "l'ordre de calcul 42.5", "matrice 42.1".
RENVOI_SECTION = re.compile(r"\bsections?\s+(\d{1,3}(?:\.\d{1,3})?)(?:\s+(?:à|et)\s+(\d{1,3}))?", re.I)
RENVOI_BLOC = re.compile(r"\b(?:matrices?|ordre de calcul)\s+(\d{1,3}\.\d{1,3})", re.I)
PLAGE_MAX = 10  # "sections 1 à 44" désigne tout le document : ce n'est pas un renvoi
PREFIXE_SECTION = "section "  # forme stockée d'un renvoi de section : "section 13"


@dataclass
class Article:
    code: str            # "FIN-HIE-007", ou numéro du bloc sans code ("42.1")
    nature: str          # "article" ou "bloc"
    section: str         # "3", "42"
    section_titre: str   # "Hiérarchie des règles"
    titre: str           # "Priorité des plafonds client"
    chemin: str = ""     # "3 Hiérarchie des règles › FIN-HIE-007 Priorité des plafonds client"
    client: str | None = None
    texte: str = ""      # texte de l'article, sans titre ni préfixe
    texte_indexe: str = ""  # "[chemin]\ntexte" : ce qui est embeddé et indexé en plein texte
    page: int | None = None
    ordre: int = 0
    renvois: list[str] = field(default_factory=list)


@dataclass
class Rapport:
    codes_repares: list[tuple[str, str, str]] = field(default_factory=list)   # (unité, lu, réparé)
    codes_inconnus: list[tuple[str, str]] = field(default_factory=list)       # (unité, mot)
    titres_repares: list[tuple[str, str]] = field(default_factory=list)       # (code, mot)
    hors_corps: list[str] = field(default_factory=list)                       # titres ignorés
    erreurs: list[str] = field(default_factory=list)                          # bloquantes


# ---------------------------------------------------------------------------
# 1. Découpage structurel
# ---------------------------------------------------------------------------

def decouper(markdown: str, rapport: Rapport) -> list[Article]:
    unites: list[Article] = []
    section = section_titre = None
    courant: Article | None = None   # unité qui reçoit les lignes de texte
    page = None
    hors_corps = False
    niveau_section = None  # nombre de "#" des titres de section (fixé par le premier)

    def nouvelle(code, nature, titre) -> Article:
        a = Article(code=code, nature=nature, section=section, section_titre=section_titre,
                    titre=titre, page=page, ordre=len(unites))
        unites.append(a)
        return a

    for ligne in markdown.splitlines():
        s = ligne.strip()
        if m := MARQUEUR_PAGE.match(s):
            page = int(m.group(1))
            continue
        if m := TITRE_SECTION.match(s):
            section, section_titre = m.group(2), m.group(3).strip()
            niveau = len(m.group(1))
            niveau_section = niveau if niveau_section is None else min(niveau_section, niveau)
            hors_corps = False
            # bloc d'introduction de la section ; écarté plus bas s'il reste vide
            courant = nouvelle(section, "bloc", section_titre)
            continue
        if section is None:
            continue  # page de garde, note de version, sommaire : non indexés
        if ((m := TITRE.match(s)) and len(m.group(1)) <= niveau_section
                and not TITRE_ARTICLE.match(s) and not TITRE_BLOC.match(s)):
            rapport.hors_corps.append(s.strip("#* "))
            hors_corps, courant = True, None
            continue
        if hors_corps:
            continue
        if m := TITRE_ARTICLE.match(s):
            courant = nouvelle(m.group(1), "article", m.group(2).strip())
            continue
        if (m := TITRE_BLOC.match(s)) and m.group(1).split(".")[0] == section:
            courant = nouvelle(m.group(1), "bloc", m.group(2).strip())
            continue
        if courant is not None:
            courant.texte += ligne + "\n"

    for a in unites:
        a.texte = re.sub(r"\n{3,}", "\n\n", a.texte).strip()
    # Les introductions de section vides (cas général : la section commence
    # directement par un article) ne sont pas des unités.
    unites = [a for a in unites if a.texte or a.nature == "article"]
    for i, a in enumerate(unites):
        a.ordre = i
    return unites


def reparer_titres_debordants(unites: list[Article], rapport: Rapport) -> None:
    """Défaut du PDF lui-même : deux titres d'articles débordent sur le corps, en
    police normale ("Plafond inférieur au montant minimal" / "facturé Le fait…").
    Si le corps commence par un mot en minuscule suivi d'une majuscule, ce mot
    est la fin du titre : on l'y rattache (s'il n'y est pas déjà) et on le retire du corps."""
    for a in unites:
        m = re.match(r"^([a-zà-ÿ][\w’'-]*) (?=[A-ZÀ-Ý])", a.texte)
        if a.nature == "article" and m:
            mot = m.group(1)
            if not a.titre.endswith(mot):
                a.titre = f"{a.titre} {mot}"
            a.texte = a.texte[m.end():]
            rapport.titres_repares.append((a.code, mot))


# ---------------------------------------------------------------------------
# 2. Réparation des codes abîmés (docs/revue-rag.md, §3)
# ---------------------------------------------------------------------------

def cle_code(mot: str) -> str:
    """"FIN- DEF-013", "FINDEF-013", "FIN-<br>DEF-013" -> "FINDEF013"."""
    return re.sub(r"<br>|[^A-Z0-9]", "", mot)


def reparer_codes(unites: list[Article], rapport: Rapport) -> set[str]:
    """Le dictionnaire des codes valides vient des TITRES d'articles, intacts
    (ils commencent une ligne). Dans les textes, toute variante d'un code connu
    (tiret manquant, tiret suivi d'une espace ou d'un <br>) est remplacée ; tout
    mot ressemblant à un code sans correspondre à aucun article est signalé."""
    codes = [a.code for a in unites if a.nature == "article"]
    for code, n in Counter(codes).items():
        if n > 1:
            rapport.erreurs.append(f"code en double : {code} ({n} articles)")
    par_cle: dict[str, set[str]] = {}
    for code in codes:
        par_cle.setdefault(cle_code(code), set()).add(code)
    for cle, possibles in par_cle.items():
        if len(possibles) > 1:
            rapport.erreurs.append(f"réparation ambiguë pour {cle} : {sorted(possibles)}")

    valides = set(codes)

    def remplacer(m: re.Match, unite: Article) -> str:
        mot = m.group(0)
        if mot in valides:
            return mot
        possibles = par_cle.get(cle_code(mot))
        if possibles and len(possibles) == 1:
            [code] = possibles
            rapport.codes_repares.append((unite.code, mot, code))
            return code
        rapport.codes_inconnus.append((unite.code, mot))
        return mot

    for a in unites:
        a.texte = RESSEMBLE_CODE.sub(lambda m: remplacer(m, a), a.texte)
    return valides


# ---------------------------------------------------------------------------
# 3. Enrichissement : chemin, client, renvois, texte indexé
# ---------------------------------------------------------------------------

def renvois_sections(texte: str, sections: set[str], blocs: set[str]) -> list[str]:
    """Renvois vers une section entière ("section 13") ou vers un bloc ("42.5")."""
    trouves: list[str] = []
    for m in RENVOI_SECTION.finditer(texte):
        debut, fin = m.group(1), m.group(2)
        if fin and "." not in debut:
            nums = range(int(debut), int(fin) + 1)
            if len(nums) > PLAGE_MAX:
                continue
            trouves += [PREFIXE_SECTION + str(n) for n in nums]
        elif "." in debut:
            trouves.append(debut)  # "section 42.5" désigne le bloc 42.5
        else:
            trouves.append(PREFIXE_SECTION + debut)
    trouves += [m.group(1) for m in RENVOI_BLOC.finditer(texte)]
    return [r for r in trouves
            if (r.startswith(PREFIXE_SECTION) and r.removeprefix(PREFIXE_SECTION) in sections)
            or r in blocs]


def enrichir(unites: list[Article], valides: set[str]) -> None:
    ordre_unite = {a.code: a.ordre for a in unites}
    sections = {a.section for a in unites}
    blocs = {a.code for a in unites if a.nature == "bloc"}
    for a in unites:
        sec = f"{a.section} {a.section_titre}"
        if a.code == a.section:            # bloc d'introduction de section : "42 Matrices…"
            a.chemin = sec
        else:
            a.chemin = f"{sec} › {a.code} {a.titre}"
        if m := SECTION_CLIENT.match(a.section_titre):
            a.client = m.group(1).strip()
        a.texte_indexe = f"[{a.chemin}]\n{a.texte}"

        cites = [c for c in CODE.findall(a.texte) if c in valides]
        cites = sorted(set(cites) - {a.code}, key=ordre_unite.get)
        secs = renvois_sections(a.texte, sections, blocs)
        secs = [r for r in dict.fromkeys(secs) if r != a.code]  # dédoublonné, ordre conservé
        a.renvois = cites + secs


# ---------------------------------------------------------------------------
# 4. Rapport
# ---------------------------------------------------------------------------

def sans_accent(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def afficher_rapport(unites: list[Article], rapport: Rapport) -> None:
    articles = [a for a in unites if a.nature == "article"]
    blocs = [a for a in unites if a.nature == "bloc"]
    print("=" * 70)
    print("RAPPORT D'INGESTION")
    print("=" * 70)
    print(f"Sections            : {len({a.section for a in unites})}")
    print(f"Articles codés      : {len(articles)}")
    print(f"Blocs sans code     : {len(blocs)}  {[b.code for b in blocs]}")
    for t in rapport.hors_corps:
        print(f"Hors corps normatif, non indexé : « {t} »")

    print(f"Codes réparés       : {len(rapport.codes_repares)}")
    for unite, lu, code in rapport.codes_repares:
        print(f"    {lu!r:22} -> {code:13} (dans {unite})")
    print(f"Codes inconnus      : {len(rapport.codes_inconnus)}")
    for unite, mot in rapport.codes_inconnus:
        print(f"    ⚠ {mot!r} (dans {unite}) ne correspond à aucun article")
    if rapport.titres_repares:
        print(f"Titres débordants   : {len(rapport.titres_repares)}  "
              f"{[f'{c} +« {m} »' for c, m in rapport.titres_repares]}")

    print("Articles par client :")
    par_client = Counter(a.client for a in unites)
    for client, n in sorted(par_client.items(), key=lambda x: (x[0] is not None, sans_accent(x[0] or ""))):
        print(f"    {client or '(général)':15} {n}")

    avec = [a for a in unites if a.renvois]
    tous = [r for a in unites for r in a.renvois]
    n_codes = sum(1 for r in tous if CODE.fullmatch(r))
    n_secs = sum(1 for r in tous if r.startswith(PREFIXE_SECTION))
    n_blocs = len(tous) - n_codes - n_secs
    print(f"Renvois             : {len(tous)} dans {len(avec)} unités "
          f"({n_codes} vers des articles, {n_blocs} vers des blocs, {n_secs} vers des sections)")

    tailles = sorted(len(a.texte) for a in articles)
    if tailles:
        print(f"Taille des articles : médiane {tailles[len(tailles) // 2]}, "
              f"max {tailles[-1]} caractères")
    for e in rapport.erreurs:
        print(f"✗ ERREUR : {e}")


def verifier_contrat(unites: list[Article], rapport: Rapport) -> None:
    """Le document respecte-t-il le contrat de format ? Sinon l'index serait
    faux sans que rien ne le signale : on s'arrête (docs/contrat-format.md)."""
    if not unites:
        rapport.erreurs.append("contrat de format : aucune section numérotée trouvée "
                               "(titre attendu : « N. Titre »)")
        return
    if not any(a.nature == "article" for a in unites):
        rapport.erreurs.append("contrat de format : aucun article codé trouvé "
                               f"(titre attendu : « CODE - Titre », CODE au format {MOTIF_CODE})")
    if not any(a.client for a in unites):
        rapport.erreurs.append("contrat de format : aucune section client trouvée "
                               f"(titre attendu : « {SECTION_CLIENT.pattern.strip('^$').replace('(.+)', '<Client>')} »)")


def main() -> None:
    rapport = Rapport()
    unites = decouper(ENTREE.read_text(encoding="utf-8"), rapport)
    reparer_titres_debordants(unites, rapport)
    valides = reparer_codes(unites, rapport)
    enrichir(unites, valides)
    for a in unites:
        if not a.texte:
            rapport.erreurs.append(f"unité sans texte : {a.code}")
    verifier_contrat(unites, rapport)

    afficher_rapport(unites, rapport)
    if rapport.erreurs:
        sys.exit(f"{len(rapport.erreurs)} incohérence(s) : {SORTIE.name} n'est pas écrit.")
    with SORTIE.open("w", encoding="utf-8") as f:
        for a in unites:
            f.write(json.dumps(asdict(a), ensure_ascii=False) + "\n")
    print(f"{len(unites)} unités -> {SORTIE}")


if __name__ == "__main__":
    main()
