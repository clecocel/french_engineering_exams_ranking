"""Build a wide pivot table from the long CSV.

For each (year, school) pick a single "headline" row by stripping minor
sub-cursus (étranger, apprenti, CI, cycle international, Sophia/Bretagne…).
When several remain, keep the row with the largest rank (closest to the cutoff)."""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path

OUT = Path(__file__).parent / "out"

EXCLUDE = re.compile(
    r"etranger|étranger|apprenti|cycle\s+international|\bci\b|\bcursus\s+sophia\b|"
    r"sophia\s+antipolis|imt\s+atlantique|bretagne|brest|handicap|metz|rennes|"
    r"saint[\s-]?etienne|nancy|cybers|electron|énergie|systèmes\s+num|spécialité",
    re.I,
)

# Polytechnique recruits MP candidates via two distinct voies:
#  - Info  (option informatique)
#  - P&SI  (physique–sciences de l'ingénieur, also written "S.I." in 2002-2007)
# These have very different cutoffs so we keep them as separate columns.
X_INFO = re.compile(r"\binfo(rmatique|\.)?\b", re.I)
X_PSI = re.compile(r"\bp&si\b|\bs\.i\.|\bs\.i\b|\bsi\s+fran[çc]ais|\bsi\s+etranger", re.I)

ALL_SCHOOLS = [
    "Polytechnique Info",
    "Polytechnique P&SI",
    "ENS Ulm",
    "Centrale Paris / CentraleSupélec",
    "Centrale Lyon",
    "Mines Paris",
    "Ponts et Chaussées",
    "ENSTA Paris",
    "Télécom Paris",
    "ISAE-SUPAERO",
    "ENSAE Paris",
]


def classify_x_voie(row_school: str) -> str | None:
    """Return 'Info' or 'P&SI' for a Polytechnique row, else None.
    'ECOLE POLYTECHNIQUE' alone (no Info/SI suffix) refers to the
    interfilière étranger row from 2010-2012 and is not a MP voie."""
    if X_INFO.search(row_school):
        return "Info"
    if X_PSI.search(row_school):
        return "P&SI"
    return None


def main() -> None:
    rows = list(csv.DictReader((OUT / "scei_mp_ranks.csv").open(encoding="utf-8")))

    # group by (year, school) — Polytechnique is split into Info and P&SI keys.
    by_key: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        if not r["row_school"]:
            continue
        if r["school"] == "Polytechnique":
            voie = classify_x_voie(r["row_school"])
            if voie is None:
                continue  # skip the interfilière étranger row
            by_key[(r["year"], f"Polytechnique {voie}")].append(r)
        else:
            by_key[(r["year"], r["school"])].append(r)

    headline_last: dict[tuple[str, str], int | None] = {}
    headline_med: dict[tuple[str, str], int | None] = {}
    headline_label: dict[tuple[str, str], str] = {}

    for key, group in by_key.items():
        # Prefer rows whose label does NOT match EXCLUDE
        primary = [g for g in group if not EXCLUDE.search(g["row_school"] or "")]
        if not primary:
            primary = group

        def to_int(v: str) -> int:
            return int(v) if v else -1

        best_last = max(primary, key=lambda g: to_int(g["last_called"]))
        best_med = max(primary, key=lambda g: to_int(g["rg_median"]))
        last_called = best_last["last_called"] or None
        rg_median = best_med["rg_median"] or None
        headline_last[key] = int(last_called) if last_called else None
        headline_med[key] = int(rg_median) if rg_median else None
        # store the label of the more-relevant cell
        if last_called:
            headline_label[key] = best_last["row_school"]
        elif rg_median:
            headline_label[key] = best_med["row_school"]
        else:
            headline_label[key] = best_last["row_school"]

    years = sorted({r["year"] for r in rows}, reverse=True)

    # CSV pivot: rang du dernier appelé (2002-2017 only)
    p1 = OUT / "summary_dernier_appele.csv"
    with p1.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["year"] + ALL_SCHOOLS)
        for y in years:
            w.writerow([y] + [headline_last.get((y, s)) or "" for s in ALL_SCHOOLS])

    # CSV pivot: rang médian (2018+ data)
    p2 = OUT / "summary_rang_median.csv"
    with p2.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["year"] + ALL_SCHOOLS)
        for y in years:
            w.writerow([y] + [headline_med.get((y, s)) or "" for s in ALL_SCHOOLS])

    # Combined: pick last_called when available, else rg_median, with marker
    p3 = OUT / "summary_combined.csv"
    with p3.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        cols = []
        for s in ALL_SCHOOLS:
            cols.extend([s, f"{s} (metric)"])
        w.writerow(["year"] + cols)
        for y in years:
            line: list = [y]
            for s in ALL_SCHOOLS:
                lc = headline_last.get((y, s))
                med = headline_med.get((y, s))
                if lc is not None:
                    line += [lc, "dernier appelé"]
                elif med is not None:
                    line += [med, "rg médian"]
                else:
                    line += ["", ""]
            w.writerow(line)
    print(f"Wrote {p1.name}, {p2.name}, {p3.name}")


if __name__ == "__main__":
    main()
