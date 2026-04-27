"""Generate viewer/index.html with embedded data from the 4 source CSVs.

For each (school, year) pair we resolve two metrics:
- rdi      = rang du dernier intégré (or "rang du dernier appelé" pre-2018,
             which is the same concept)
- median   = rang médian (2018+ only, from SCEI)

Source priority for RDI:
- 2002-2017 : SCEI summary_dernier_appele.csv (= rang du dernier appelé)
- 2018-2025 :
    Mines/Ponts/ISAE/Télécom/ENSTA/ENSAE → ccmp_bilans_mp.csv  (gaps 2018-2020)
    Centrale Lyon, CentraleSupélec       → ccs_centrale_mp.csv (gaps 2018, 2023)
    Polytechnique Info, P&SI, ENS Ulm    → x_ulm_loic_mp.csv

For rang médian we always use SCEI summary_rang_median.csv (2018-2025 only).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT / "out"

# Display order is also legend order. Colors chosen to be distinguishable;
# X Info / P&SI use a related blue pair; the two Centrales share a green pair.
SCHOOLS: list[tuple[str, str]] = [
    ("Polytechnique Info",  "#1f77b4"),
    ("Polytechnique P&SI",  "#6baed6"),
    ("ENS Ulm",             "#ff7f0e"),
    ("CentraleSupélec",     "#2ca02c"),
    ("Centrale Lyon",       "#98df8a"),
    ("Mines Paris",         "#d62728"),
    ("Ponts et Chaussées",  "#ff9896"),
    ("ENSTA Paris",         "#9467bd"),
    ("Télécom Paris",       "#c5b0d5"),
    ("ISAE-SUPAERO",        "#8c564b"),
    ("ENSAE Paris",         "#e377c2"),
]

# Mapping from canonical name (used in the chart) to the column name in the
# SCEI summary CSVs (which uses "Centrale Paris / CentraleSupélec").
SCEI_COL = {n: n for n, _ in SCHOOLS}
SCEI_COL["CentraleSupélec"] = "Centrale Paris / CentraleSupélec"


def read_csv(path: Path) -> list[dict[str, str]]:
    return list(csv.DictReader(path.open(encoding="utf-8")))


def to_int(v: str | None) -> int | None:
    if not v:
        return None
    try:
        return int(v.replace(" ", "").replace("\xa0", ""))
    except ValueError:
        return None


def build_dataset() -> dict:
    # year -> school -> {rdi, median, source_rdi, source_median}
    out: dict[int, dict[str, dict]] = {}

    def put(year: int, school: str, **kwargs):
        out.setdefault(year, {}).setdefault(school, {}).update(kwargs)

    # --- SCEI: rang médian (2018+) for all schools ---
    for row in read_csv(OUT / "summary_rang_median.csv"):
        year = int(row["year"])
        for school, _ in SCHOOLS:
            v = to_int(row.get(SCEI_COL[school]))
            if v is not None:
                put(year, school, median=v, source_median="SCEI rang médian")

    # --- SCEI: rang du dernier appelé (2002-2017), used as RDI ---
    for row in read_csv(OUT / "summary_dernier_appele.csv"):
        year = int(row["year"])
        for school, _ in SCHOOLS:
            v = to_int(row.get(SCEI_COL[school]))
            if v is not None:
                put(year, school, rdi=v, source_rdi="SCEI rang du dernier appelé")

    # --- CCMP bilans (2021-2025) — overrides 2018+ for Mines-Ponts schools ---
    ccmp_schools = {  # raw label in CCMP CSV → canonical
        "Mines Paris": "Mines Paris",
        "Ponts et Chaussées": "Ponts et Chaussées",
        "ISAE-SUPAERO": "ISAE-SUPAERO",
        "Télécom Paris": "Télécom Paris",
        "ENSTA Paris": "ENSTA Paris",
        "ENSAE Paris": "ENSAE Paris",
    }
    for row in read_csv(OUT / "ccmp_bilans_mp.csv"):
        canon = ccmp_schools.get(row["school"])
        if not canon or not row["rdi"]:
            continue
        put(int(row["year"]), canon, rdi=int(row["rdi"]),
            source_rdi=f"Bilan CCMP {row['source_pdf']} ({row['source_table']})")

    # --- CCS Centrale (2018-2025) ---
    for row in read_csv(OUT / "ccs_centrale_mp.csv"):
        canon = row["school"]  # "Centrale Lyon" or "CentraleSupélec"
        if canon not in SCEI_COL or not row["rdi"]:
            continue
        put(int(row["year"]), canon, rdi=int(row["rdi"]),
            source_rdi="loic.website (rapports CentraleSupélec)")

    # --- X / Ulm via loic (2018-2025) ---
    for row in read_csv(OUT / "x_ulm_loic_mp.csv"):
        if not row["rdi"]:
            continue
        rdi = int(row["rdi"])
        year = int(row["year"])
        voie = row["filiere_voie"]
        if voie == "MP - voie Info":
            put(year, "Polytechnique Info", rdi=rdi,
                source_rdi="loic.website (rapports Polytechnique)")
        elif voie == "MP - voie P&SI":
            put(year, "Polytechnique P&SI", rdi=rdi,
                source_rdi="loic.website (rapports Polytechnique)")
        elif row["school"] == "ENS Ulm":
            # Multiple sub-rows possible for ENS Ulm (Info, MPI, merged) —
            # keep the largest RDI which is the MPI / merged headline cursus.
            existing = out.get(year, {}).get("ENS Ulm", {}).get("rdi")
            if existing is None or rdi > existing:
                put(year, "ENS Ulm", rdi=rdi,
                    source_rdi="loic.website (rapports concours)")

    return out


def main() -> None:
    raw = build_dataset()
    # Reshape into per-school traces: school → list of {year, rdi, median, ...}
    series = {}
    for name, color in SCHOOLS:
        points = []
        for year in sorted(raw.keys()):
            entry = raw[year].get(name)
            if not entry:
                continue
            points.append({
                "year": year,
                "rdi": entry.get("rdi"),
                "median": entry.get("median"),
                "source_rdi": entry.get("source_rdi"),
                "source_median": entry.get("source_median"),
            })
        series[name] = {"color": color, "points": points}

    template = (ROOT / "viewer" / "_template.html").read_text(encoding="utf-8")
    html = template.replace(
        "/*__DATA__*/null",
        json.dumps(series, ensure_ascii=False),
    ).replace(
        "/*__SCHOOLS__*/null",
        json.dumps([n for n, _ in SCHOOLS], ensure_ascii=False),
    )
    out_path = ROOT / "viewer" / "index.html"
    out_path.write_text(html, encoding="utf-8")
    print(f"Wrote {out_path} ({out_path.stat().st_size} bytes, "
          f"{sum(len(s['points']) for s in series.values())} data points)")


if __name__ == "__main__":
    main()
