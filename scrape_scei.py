"""Scrape SCEI MP statistics: rank of the last admitted student per school per year.

Strategy
- 2002-2017: column "Rg du dernier appelé" (or "appelés") is present.
- 2018-2025: that column was removed; "Rg médian" / "Rg moyen" replace it. We
  capture both as a fallback.

Notes
- The HTML format evolved several times. We parse with BeautifulSoup, identify
  the column index from the header text of each per-concours table, then read
  the corresponding cell in each school's row.
- Encodings: 2002-2007 pages are ISO-8859-1; later pages are UTF-8.
"""

from __future__ import annotations

import csv
import json
import re
import sys
import unicodedata
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from bs4 import BeautifulSoup, Tag

CACHE_DIR = Path("/tmp/scei/mp_pages")
OUT_DIR = Path(__file__).parent / "out"

# year -> URL for MP page
MP_URLS: dict[int, str] = {
    2025: "https://www.scei-concours.fr/stat2025/mp.html",
    2024: "https://www.scei-concours.fr/stat2024/mp.html",
    2023: "https://www.scei-concours.fr/stat2023/mp.html",
    2022: "https://www.scei-concours.fr/stat2022/mp.html",
    2021: "https://www.scei-concours.fr/stat2021/mp.html",
    2020: "https://www.scei-concours.fr/stat2020/mp.html",
    2019: "https://www.scei-concours.fr/stat2019/mp.html",
    2018: "https://www.scei-concours.fr/stat2018/mp.html",
    2017: "https://www.scei-concours.fr/statistiques/stat2017/mp.html",
    2016: "https://www.scei-concours.fr/statistiques/stat2016/mp.html",
    2015: "https://www.scei-concours.fr/statistiques/stat2015/mp.html",
    2014: "https://www.scei-concours.fr/statistiques/stat2014/mp.html",
    2013: "https://www.scei-concours.fr/statistiques/stat2013/mp.html",
    2012: "https://www.scei-concours.fr/statistiques/stat2012/AfficheStatGenerale.mp.html",
    2011: "https://www.scei-concours.fr/statistiques/stat2011/AfficheStatGenerale.mp.html",
    2010: "https://www.scei-concours.fr/statistiques/stat2010/mp.html",
    2009: "https://www.scei-concours.fr/statistiques/stat2009/mp.html",
    2008: "https://www.scei-concours.fr/statistiques/stat2008/mp.html",
    2007: "https://www.scei-concours.fr/statistiques/stat2007/StatSession2007-MP.htm",
    2006: "https://www.scei-concours.fr/statistiques/stat2006/mp.htm",
    2005: "https://www.scei-concours.fr/statistiques/stat2005/recap_concours_mp.htm",
    2004: "https://www.scei-concours.fr/statistiques/stat2004/recap_concours_MP2004.html",
    2003: "https://www.scei-concours.fr/statistiques/stat2003/recap_concours_MP2003.html",
    2002: "https://www.scei-concours.fr/statistiques/stat2002/recap_concours_MP.html",
}

# Schools we want, with display labels and matchers (regex applied to the
# normalized first cell of a row). Some labels share a regex when SCEI splits
# the school across multiple sub-rows (Polytechnique Info / P&SI / Etr.) — we
# return all matched rows so the user can see each filière.
@dataclass
class SchoolMatcher:
    label: str          # canonical display name
    section: re.Pattern  # regex over the section title (concours name)
    row: re.Pattern     # regex over the row's school label

SCHOOLS: list[SchoolMatcher] = [
    SchoolMatcher(
        label="Polytechnique",
        section=re.compile(r"polytechnique", re.I),
        row=re.compile(r"\b(ecole\s+polytechnique|polytechnique)\b", re.I),
    ),
    SchoolMatcher(
        label="ENS Ulm",
        # 2002-2017: section is "BANQUE ENS"; 2018+: ENS Ulm rows live in
        # "Banque ECOLE POLYTECHNIQUE - interENS". Match either.
        section=re.compile(r"\bens\b|interENS|ecoles?\s+normales?", re.I),
        # 2002-2003 the row label was "ENS (Paris)"; from 2005 onward it is
        # "ENS Ulm". We reject "ENS Cachan" / "Paris-Saclay" / "Lyon" / "Rennes".
        row=re.compile(r"\bens\s+ulm\b|\bens\s*\(paris\)", re.I),
    ),
    SchoolMatcher(
        label="Centrale Paris / CentraleSupélec",
        section=re.compile(r"centrale[\s\-]*sup", re.I),
        row=re.compile(r"\bcentrale\s*paris\b|\bcentralesup", re.I),
    ),
    SchoolMatcher(
        label="Centrale Lyon",
        section=re.compile(r"centrale[\s\-]*sup", re.I),
        row=re.compile(r"\bcentrale\s*lyon\b", re.I),
    ),
    SchoolMatcher(
        label="Mines Paris",
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        row=re.compile(r"\bmines\s+paris(tech)?\b", re.I),
    ),
    SchoolMatcher(
        label="Ponts et Chaussées",
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        row=re.compile(r"\bponts\s+(paris(tech)?|et\s+chauss)", re.I),
    ),
    SchoolMatcher(
        label="ENSTA Paris",
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        # 2002-2008 the school was listed as "Techniques avancées" (its full
        # historical name "Ecole Nationale Supérieure de Techniques Avancées").
        row=re.compile(r"\bensta\s+paris|\btechniques\s+avanc", re.I),
    ),
    SchoolMatcher(
        label="Télécom Paris",
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        # 2002-2008 the Paris cursus was named "ENST cursus Paris". Reject
        # Sophia / Bretagne / Brest / Atlantique sub-cursus.
        row=re.compile(
            r"(\bt[eé]l[eé]com\s+paris(tech)?\b|\benst\s+cursus\s+paris\b)"
            r"(?!.*(sophia|bretagne|brest|atlantique))",
            re.I,
        ),
    ),
    SchoolMatcher(
        label="ISAE-SUPAERO",
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        row=re.compile(r"\bisae[\s\-]*supaero|\bsupaero\b", re.I),
    ),
    SchoolMatcher(
        label="ENSAE Paris",
        # ENSAE joined the Mines-Ponts banque in 2010. Before that the school
        # recruited via its own "CONCOURS ENSAE STATISTIQUE" — those rows are
        # not comparable (different concours, different ranking) and we drop
        # them by restricting the section match to Mines-Ponts.
        section=re.compile(r"mines[\s\-]*ponts", re.I),
        row=re.compile(r"\bensae\b", re.I),
    ),
]


def fetch(year: int, url: str) -> str:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached = CACHE_DIR / f"mp_{year}.html"
    if not cached.exists():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            cached.write_bytes(resp.read())
    raw = cached.read_bytes()
    # Try utf-8, fall back to iso-8859-1 (older pages).
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("iso-8859-1")


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"\s+", " ", s).strip()
    return s


def cell_text(cell: Tag) -> str:
    # Drop interfilière marker links etc.
    txt = cell.get_text(separator=" ", strip=True)
    # Strip trailing asterisks (interfilière markers)
    txt = txt.replace("*", "").strip()
    return txt


def parse_int(s: str) -> int | None:
    s = s.strip()
    if not s:
        return None
    m = re.match(r"^-?\d+", s)
    if not m:
        return None
    return int(m.group(0))


# Header keywords (normalized, lowercase) we look for in header rows.
HEADER_LAST = re.compile(
    r"(rg du.*dernier.*appel|rang du.*dernier.*appel|^appel[eé]?s?$|"
    r"dernier.*appel|^rg.*dernier)",
    re.I,
)
HEADER_MEDIAN = re.compile(r"rg\s*m[eé]dian|rang\s*m[eé]dian", re.I)
HEADER_MOYEN = re.compile(r"rg\s*moyen|rang\s*moyen", re.I)


def expand_row_cells(row: Tag) -> list[Tag]:
    """Return the list of cells in a row, expanding colspan into duplicates so
    that header columns line up with data columns. Some pages use <th> for the
    school cell, so we accept both."""
    cells = row.find_all(["td", "th"], recursive=False)
    out: list[Tag] = []
    for c in cells:
        try:
            span = int(c.get("colspan", "1"))
        except ValueError:
            span = 1
        # Older HTML uses colspan only on header rows; for data rows we expand
        # only if the row genuinely has fewer cells than expected. We always
        # add `span` placeholders for the header so column indices match.
        out.extend([c] * max(1, span))
    return out


@dataclass
class TableSchema:
    # Column indices (in expanded cell list) for the metrics we care about.
    last_called: int | None = None
    rg_median: int | None = None
    rg_mean: int | None = None
    n_columns: int = 0


def detect_schema(header_rows: list[Tag]) -> TableSchema:
    """Walk header rows top-to-bottom, materialise a grid that respects both
    colspan AND rowspan, then collect the text per column. This is required
    because SCEI header rows mix `rowspan=2` cells (e.g. "Ecole - Concours",
    "Rg du dernier appelé", "Places") with `colspan=N` group headers."""
    # grid[r][c] = text or None. We grow grid as we encounter cells.
    grid: list[list[str | None]] = []
    occupied: dict[tuple[int, int], bool] = {}

    for r_idx, row in enumerate(header_rows):
        cells = row.find_all(["td", "th"], recursive=False)
        # ensure row exists
        while len(grid) <= r_idx:
            grid.append([])
        c = 0
        for cell in cells:
            try:
                cs = max(1, int(cell.get("colspan", "1")))
            except ValueError:
                cs = 1
            try:
                rs = max(1, int(cell.get("rowspan", "1")))
            except ValueError:
                rs = 1
            # advance past columns already occupied by a rowspan from above
            while occupied.get((r_idx, c)):
                c += 1
            txt = normalize(cell_text(cell))
            for dr in range(rs):
                rr = r_idx + dr
                while len(grid) <= rr:
                    grid.append([])
                row_list = grid[rr]
                # extend row to accommodate
                end = c + cs
                while len(row_list) < end:
                    row_list.append(None)
                for dc in range(cs):
                    row_list[c + dc] = txt
                    occupied[(rr, c + dc)] = True
            c += cs

    # Collapse to column texts by joining everything in each column.
    n_cols = max((len(r) for r in grid), default=0)
    columns: list[list[str]] = [[] for _ in range(n_cols)]
    for row in grid:
        for c, val in enumerate(row):
            if val:
                columns[c].append(val)

    # Deduplicate per column (rowspan replicates the same text per row).
    schema = TableSchema(n_columns=n_cols)
    for i, parts in enumerate(columns):
        unique_parts = list(dict.fromkeys(parts))
        for piece in unique_parts:
            if schema.last_called is None and HEADER_LAST.search(piece):
                schema.last_called = i
            if schema.rg_median is None and HEADER_MEDIAN.search(piece):
                schema.rg_median = i
            if schema.rg_mean is None and HEADER_MOYEN.search(piece):
                schema.rg_mean = i
    return schema


@dataclass
class Row:
    section: str
    school: str
    last_called: int | None
    rg_median: int | None
    rg_mean: int | None


def parse_year(year: int, html: str) -> list[Row]:
    soup = BeautifulSoup(html, "lxml")
    out: list[Row] = []

    # The pages often nest everything in one big <table>. We traverse all
    # <tr> elements in document order, tracking the current section title and
    # the current header schema. A "section" is a row whose only cell is a
    # <th colspan=N> containing the concours name (often inside <h3>).
    # When we encounter the next row(s) which look like header rows
    # (containing "Inscrits", "Admissibles", "Classés"), we recompute the
    # schema. Then subsequent data rows are parsed using that schema.

    section = ""
    schema = TableSchema()
    pending_header_rows: list[Tag] = []

    def looks_like_header(row: Tag) -> bool:
        txt = normalize(row.get_text(" ", strip=True)).lower()
        return ("inscrits" in txt and "admissibles" in txt) or "rg median" in txt or "rg moyen" in txt or HEADER_LAST.search(txt) is not None

    def looks_like_section_title(row: Tag) -> str | None:
        # Section rows usually have one cell with colspan and contain h3 text.
        cells = row.find_all(["td", "th"], recursive=False)
        if len(cells) != 1:
            return None
        cell = cells[0]
        # colspan should be > 1 (many pages: 15 or 16)
        try:
            cs = int(cell.get("colspan", "1"))
        except ValueError:
            cs = 1
        if cs <= 1:
            return None
        h3 = cell.find(["h3", "h2", "h4"])
        text = (h3.get_text(" ", strip=True) if h3 else cell.get_text(" ", strip=True))
        text = normalize(text)
        if not text:
            return None
        # Heuristic: section titles are usually uppercase or contain
        # "concours"/"banque"/"conc." (abbreviated in 2004) or are short and
        # all-caps. "CONC. COMM. MINES-PONTS" has only "CONC." not "CONCOURS".
        if re.search(r"concours|conc\.|banque|ens(am|ais|aits)?\b|polytechnique"
                     r"|mines|telecom|ensam|ensae|polytech|cesi|epita|insa|"
                     r"intel\.|inter[\s\-]*fili|reseau|autres|fesic|"
                     r"avenir|puissance|ingeni|e3a", text, re.I):
            return text
        return None

    rows = soup.find_all("tr")
    last_was_header = False
    for tr in rows:
        title = looks_like_section_title(tr)
        if title is not None:
            section = title
            # Older pages (2002-2004) declare the column header ONCE at the
            # top of the document, then repeat the section title for each
            # concours without re-emitting headers. So we keep `schema`
            # untouched here, and only reset the pending header buffer.
            pending_header_rows = []
            last_was_header = False
            continue
        if looks_like_header(tr):
            # Start fresh if the previous tr wasn't also a header row (so we
            # treat consecutive header rows as one logical multi-row header).
            if not last_was_header:
                pending_header_rows = []
            pending_header_rows.append(tr)
            schema = detect_schema(pending_header_rows)
            last_was_header = True
            continue
        last_was_header = False

        # Skip rows that appear before we know what columns mean.
        if schema.last_called is None and schema.rg_median is None and schema.rg_mean is None:
            continue
        if not section:
            continue
        cells = expand_row_cells(tr)
        if not cells:
            continue
        school = cell_text(cells[0])
        if not school or len(school) < 3:
            continue
        # Skip aggregate rows (bold totals etc.)
        if re.search(r"concours\s+commun.*mp\b", school, re.I) and "<b>" in str(tr).lower():
            # Aggregate row, still keep — but the rank cell is usually empty.
            pass

        def get(idx: int | None) -> int | None:
            if idx is None:
                return None
            if idx >= len(cells):
                return None
            return parse_int(cell_text(cells[idx]))

        last_called = get(schema.last_called)
        rg_median = get(schema.rg_median)
        rg_mean = get(schema.rg_mean)
        # If nothing detected, skip
        if last_called is None and rg_median is None and rg_mean is None:
            continue
        out.append(Row(section=section, school=school, last_called=last_called,
                       rg_median=rg_median, rg_mean=rg_mean))
    return out


def select_for_schools(rows: list[Row]) -> dict[str, list[Row]]:
    """For each requested school, return matching parsed rows."""
    selected: dict[str, list[Row]] = {s.label: [] for s in SCHOOLS}
    for r in rows:
        sec_n = normalize(r.section)
        sch_n = normalize(r.school)
        for s in SCHOOLS:
            if not s.section.search(sec_n):
                continue
            if not s.row.search(sch_n):
                continue
            selected[s.label].append(r)
    return selected


def main() -> int:
    OUT_DIR.mkdir(exist_ok=True)
    all_data: dict[int, list[dict]] = {}
    long_rows: list[dict] = []
    for year in sorted(MP_URLS, reverse=True):
        url = MP_URLS[year]
        try:
            html = fetch(year, url)
        except Exception as exc:
            print(f"[{year}] fetch failed: {exc}", file=sys.stderr)
            continue
        try:
            parsed = parse_year(year, html)
        except Exception as exc:
            print(f"[{year}] parse failed: {exc}", file=sys.stderr)
            continue
        selection = select_for_schools(parsed)
        year_dump = []
        for label, matched in selection.items():
            if not matched:
                long_rows.append({
                    "year": year, "school": label, "row_school": None,
                    "section": None, "last_called": None,
                    "rg_median": None, "rg_mean": None, "url": url,
                })
                year_dump.append({"school": label, "matches": []})
                continue
            entries = []
            for r in matched:
                entries.append({
                    "row_school": r.school,
                    "section": r.section,
                    "last_called": r.last_called,
                    "rg_median": r.rg_median,
                    "rg_mean": r.rg_mean,
                })
                long_rows.append({
                    "year": year, "school": label, "row_school": r.school,
                    "section": r.section, "last_called": r.last_called,
                    "rg_median": r.rg_median, "rg_mean": r.rg_mean, "url": url,
                })
            year_dump.append({"school": label, "matches": entries})
        all_data[year] = year_dump

    (OUT_DIR / "scei_mp_ranks.json").write_text(json.dumps(all_data, indent=2, ensure_ascii=False))

    with (OUT_DIR / "scei_mp_ranks.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "year", "school", "row_school", "section",
            "last_called", "rg_median", "rg_mean", "url",
        ])
        writer.writeheader()
        for r in long_rows:
            writer.writerow(r)

    print(f"Wrote {OUT_DIR / 'scei_mp_ranks.json'} and scei_mp_ranks.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
