"""Étape 1 — PDF -> texte Markdown nettoyé.

Usage : python ingestion/extraire.py [chemin/vers/politique.pdf]
        (sans argument : l'unique PDF du dossier data/, quel que soit son nom)
Sortie : data/extrait.md  (à OUVRIR et LIRE : la qualité du RAG commence ici)

Le fichier contient des marqueurs <!-- page N --> pour que decouper.py sache
sur quelle page commence chaque article.
"""

import re
import sys
from collections import Counter
from pathlib import Path

import pymupdf4llm

RACINE = Path(__file__).resolve().parent.parent
DOSSIER_DATA = RACINE / "data"
SORTIE = RACINE / "data" / "extrait.md"

# Marges ignorées (en points, 72 pt = 1 pouce) : (gauche, haut, droite, bas).
# Ça coupe la plupart des en-têtes / pieds de page. À ajuster selon le PDF.
MARGES = (0, 40, 0, 40)

# Lignes à supprimer quoi qu'il arrive (numéros de page, etc.)
BRUIT = [
    re.compile(r"^\s*(page\s*)?\d+\s*(/|sur)\s*\d+\s*$", re.I),  # "Page 3 / 40"
    re.compile(r"^\s*page\s+\d+\s*$", re.I),                     # "Page 3" (pied de page)
    re.compile(r"^\s*-?\s*\d+\s*-?\s*$"),                        # "- 3 -" ou "3"
]
# Le pied "Page N" n'est pas une ligne répétée (N change à chaque page). Laissé
# dans le texte, il polluait les articles et empêchait le recollage des phrases
# coupées par un saut de page ("Les frais Page 7 obligatoires…", FIN-DAT-007).

# Pas de recollage des césures ici : pymupdf4llm supprime déjà lui-même les
# tirets de fin de ligne (helpers/document_layout.py, sans option pour le
# désactiver), ce qui abîme des codes ("FIN-↵HIE-007" -> "FINHIE-007").
# La réparation se fait dans decouper.py, à partir des codes des titres d'articles.


def extraire_pages(pdf: Path) -> list[tuple[int, str]]:
    """Retourne [(numero_page, markdown), ...]."""
    morceaux = pymupdf4llm.to_markdown(str(pdf), page_chunks=True, margins=MARGES)
    pages = []
    for i, m in enumerate(morceaux, start=1):
        meta = m.get("metadata", {})
        num = meta.get("page") or meta.get("page_number") or i
        pages.append((int(num), m["text"]))
    return pages


def lignes_repetees(pages: list[tuple[int, str]]) -> set[str]:
    """Lignes présentes sur plus de la moitié des pages = en-têtes/pieds résiduels."""
    compteur = Counter()
    for _, texte in pages:
        compteur.update({l.strip() for l in texte.splitlines() if l.strip()})
    seuil = max(3, len(pages) // 2)
    return {l for l, n in compteur.items() if n >= seuil}


def nettoyer_page(texte: str, repetees: set[str]) -> str:
    lignes = []
    for l in texte.splitlines():
        s = l.strip()
        if s in repetees or any(r.match(s) for r in BRUIT):
            continue
        lignes.append(l.rstrip())
    texte = "\n".join(lignes)
    texte = re.sub(r"\n{3,}", "\n\n", texte)
    return texte.strip()


def recoller(pages: list[tuple[int, str]]) -> str:
    """Assemble les pages ; si une phrase est coupée par un saut de page
    (pas de ponctuation finale + page suivante qui commence en minuscule),
    on recolle sans saut de paragraphe."""
    morceaux = []
    for num, texte in pages:
        marqueur = f"<!-- page {num} -->"
        if morceaux and texte and texte[0].islower() and not re.search(r"[.:;!?|]\s*$", morceaux[-1]):
            # phrase coupée : le marqueur va APRÈS la fin de la phrase recollée
            premiere, _, reste = texte.partition("\n")
            morceaux[-1] = morceaux[-1] + " " + premiere
            texte = reste
        morceaux.append(f"\n{marqueur}\n{texte}")
    return "\n".join(morceaux).strip() + "\n"


def pdf_par_defaut() -> Path:
    """L'unique PDF de data/ : remplacer la politique = remplacer ce fichier."""
    pdfs = sorted(DOSSIER_DATA.glob("*.pdf"))
    if len(pdfs) != 1:
        noms = ", ".join(p.name for p in pdfs) or "aucun"
        sys.exit(f"{len(pdfs)} PDF dans {DOSSIER_DATA} ({noms}) : n'en laisser qu'un, "
                 "ou passer le chemin en argument.")
    return pdfs[0]


def main() -> None:
    pdf = Path(sys.argv[1]) if len(sys.argv) > 1 else pdf_par_defaut()
    if not pdf.exists():
        sys.exit(f"PDF introuvable : {pdf}")
    pages = extraire_pages(pdf)
    repetees = lignes_repetees(pages)
    if repetees:
        print(f"{len(repetees)} ligne(s) répétée(s) supprimée(s), ex. : {sorted(repetees)[:3]}")
    pages = [(n, nettoyer_page(t, repetees)) for n, t in pages]
    SORTIE.write_text(recoller(pages), encoding="utf-8")
    print(f"{len(pages)} pages -> {SORTIE}")


if __name__ == "__main__":
    main()
