#!/usr/bin/env python3
"""Fetch recent dissertation-related literature from OpenAlex.

The script is intentionally dependency-free so it can run in GitHub Actions or a
local shell without Python package installation. It queries OpenAlex for the four
literature-tracking themes in the dissertation plan, ranks results by citation
count and recency, then writes both Markdown and CSV reports.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OPENALEX_API = "https://api.openalex.org/works"
DEFAULT_FROM_YEAR = 2023
DEFAULT_PER_QUERY = 25
DEFAULT_MAX_ITEMS = 20
REPORT_DIR = Path("literature_reports")

THEMES: dict[str, list[str]] = {
    "A_Global_Competence": [
        '"Global Competence"',
        '"Global Competence Development"',
        '"University Students Global Competence"',
        '"Global Citizenship Education"',
    ],
    "B_Higher_Education_Management": [
        '"University Management Model"',
        '"Higher Education Governance"',
        '"Educational Management"',
        '"University Organizational Effectiveness"',
    ],
    "C_Operational_Effectiveness": [
        '"Operational Effectiveness" education',
        '"Education System Effectiveness"',
        '"Quality Assurance" "Higher Education"',
        '"Continuous Improvement" "Higher Education"',
    ],
    "D_Yunnan_China_Context": [
        '"Chinese Higher Education" internationalization',
        '"Public Universities in China"',
        '"Yunnan Universities"',
        '"Internationalization of Higher Education" China',
    ],
}


@dataclass(frozen=True)
class Work:
    id: str
    title: str
    authors: str
    year: str
    journal: str
    doi: str
    url: str
    cited_by_count: int
    publication_date: str
    theme: str
    query: str
    abstract: str


def clean_text(value: str | None) -> str:
    if not value:
        return "N/A"
    return re.sub(r"\s+", " ", value).strip()


def reconstruct_abstract(index: dict[str, list[int]] | None) -> str:
    if not index:
        return "N/A"
    words: list[tuple[int, str]] = []
    for word, positions in index.items():
        for position in positions:
            words.append((position, word))
    return clean_text(" ".join(word for _, word in sorted(words)))


def extract_authors(authorships: list[dict[str, Any]]) -> str:
    names = [a.get("author", {}).get("display_name") for a in authorships]
    names = [n for n in names if n]
    if not names:
        return "N/A"
    if len(names) <= 6:
        return "; ".join(names)
    return "; ".join(names[:6]) + "; et al."


def extract_journal(work: dict[str, Any]) -> str:
    primary = work.get("primary_location") or {}
    source = primary.get("source") or {}
    return clean_text(source.get("display_name") or work.get("host_venue", {}).get("display_name"))


def normalize_doi(raw: str | None) -> str:
    if not raw:
        return "N/A"
    return raw.replace("https://doi.org/", "").strip()


def openalex_url(query: str, from_year: int, per_query: int, mailto: str | None) -> str:
    filters = f"from_publication_date:{from_year}-01-01,type:article"
    params = {
        "search": query,
        "filter": filters,
        "per-page": str(per_query),
        "sort": "cited_by_count:desc",
    }
    if mailto:
        params["mailto"] = mailto
    return f"{OPENALEX_API}?{urllib.parse.urlencode(params)}"


def fetch_json(url: str, timeout: int = 30) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "doctoral-literature-fetcher/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310: public scholarly API endpoint
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        print(f"Warning: failed to fetch {url}: {exc}", file=sys.stderr)
        return {"results": []}


def work_from_openalex(raw: dict[str, Any], theme: str, query: str) -> Work:
    return Work(
        id=raw.get("id", "N/A"),
        title=clean_text(raw.get("title") or raw.get("display_name")),
        authors=extract_authors(raw.get("authorships") or []),
        year=str(raw.get("publication_year") or "N/A"),
        journal=extract_journal(raw),
        doi=normalize_doi(raw.get("doi")),
        url=raw.get("doi") or raw.get("id") or "N/A",
        cited_by_count=int(raw.get("cited_by_count") or 0),
        publication_date=str(raw.get("publication_date") or "N/A"),
        theme=theme,
        query=query,
        abstract=reconstruct_abstract(raw.get("abstract_inverted_index")),
    )


def fetch_works(from_year: int, per_query: int, mailto: str | None, sleep_seconds: float) -> list[Work]:
    collected: dict[str, Work] = {}
    for theme, queries in THEMES.items():
        for query in queries:
            url = openalex_url(query, from_year, per_query, mailto)
            print(f"Fetching {theme}: {query}", file=sys.stderr)
            data = fetch_json(url)
            for raw in data.get("results", []):
                work = work_from_openalex(raw, theme, query)
                key = work.doi if work.doi != "N/A" else work.id
                existing = collected.get(key)
                if existing is None or work.cited_by_count > existing.cited_by_count:
                    collected[key] = work
            time.sleep(sleep_seconds)
    return list(collected.values())


def rank_works(works: list[Work], max_items: int) -> list[Work]:
    return sorted(
        works,
        key=lambda w: (w.year != "N/A", int(w.year) if w.year.isdigit() else 0, w.cited_by_count),
        reverse=True,
    )[:max_items]


def infer_purpose(work: Work) -> str:
    return first_sentence(work.abstract)


def first_sentence(text: str) -> str:
    if text == "N/A":
        return "To be completed through full-text review."
    match = re.split(r"(?<=[.!?])\s+", text)
    return clean_text(match[0]) if match else "To be completed through full-text review."


def relation_to_dissertation(work: Work) -> str:
    theme_map = {
        "A_Global_Competence": "Directly informs the dependent variable and dimensions of university students' global competence.",
        "B_Higher_Education_Management": "Supports the independent variable and the design of university management model dimensions.",
        "C_Operational_Effectiveness": "Supports operationalization of the mediating variable and quality assurance mechanisms.",
        "D_Yunnan_China_Context": "Provides contextual evidence for Chinese higher education, internationalization, or Yunnan-related framing.",
    }
    return theme_map.get(work.theme, "Relevant to the dissertation's literature review.")


def write_markdown(works: list[Work], output_path: Path, from_year: int) -> None:
    today = dt.date.today().isoformat()
    lines = [
        f"# Weekly Literature Report — {today}",
        "",
        f"Source: OpenAlex API; publication window: {from_year}-present.",
        "",
        "Note: Research purpose is inferred from available abstracts when present. Research method, findings, contributions, and implications require full-text verification before dissertation citation.",
        "",
    ]
    for index, work in enumerate(works, start=1):
        lines.extend(
            [
                f"## {index}. {work.title}",
                "",
                f"- **Title:** {work.title}",
                f"- **Author:** {work.authors}",
                f"- **Year:** {work.year}",
                f"- **Journal:** {work.journal}",
                f"- **DOI:** {work.doi}",
                f"- **Theme:** {work.theme}",
                f"- **Search Query:** {work.query}",
                f"- **URL:** {work.url}",
                f"- **Citation Count:** {work.cited_by_count}",
                f"- **Research Purpose:** {infer_purpose(work)}",
                "- **Research Method:** To be completed through full-text review.",
                "- **Main Findings:** To be completed through full-text review.",
                "- **Theoretical Contribution:** To be completed through full-text review.",
                "- **Practical Implication:** To be completed through full-text review.",
                f"- **Relation to My Dissertation:** {relation_to_dissertation(work)}",
                "",
            ]
        )
    output_path.write_text("\n".join(lines), encoding="utf-8")


def write_csv(works: list[Work], output_path: Path) -> None:
    fieldnames = [
        "Title",
        "Author",
        "Year",
        "Journal",
        "DOI",
        "Theme",
        "Search Query",
        "URL",
        "Citation Count",
        "Research Purpose",
        "Research Method",
        "Main Findings",
        "Theoretical Contribution",
        "Practical Implication",
        "Relation to My Dissertation",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for work in works:
            writer.writerow(
                {
                    "Title": work.title,
                    "Author": work.authors,
                    "Year": work.year,
                    "Journal": work.journal,
                    "DOI": work.doi,
                    "Theme": work.theme,
                    "Search Query": work.query,
                    "URL": work.url,
                    "Citation Count": work.cited_by_count,
                    "Research Purpose": infer_purpose(work),
                    "Research Method": "To be completed through full-text review.",
                    "Main Findings": "To be completed through full-text review.",
                    "Theoretical Contribution": "To be completed through full-text review.",
                    "Practical Implication": "To be completed through full-text review.",
                    "Relation to My Dissertation": relation_to_dissertation(work),
                }
            )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch recent dissertation literature from OpenAlex.")
    parser.add_argument("--from-year", type=int, default=DEFAULT_FROM_YEAR, help="First publication year to include.")
    parser.add_argument("--per-query", type=int, default=DEFAULT_PER_QUERY, help="OpenAlex records requested per query.")
    parser.add_argument("--max-items", type=int, default=DEFAULT_MAX_ITEMS, help="Maximum records written to each report.")
    parser.add_argument("--mailto", default=None, help="Optional email address for OpenAlex polite pool.")
    parser.add_argument("--sleep", type=float, default=0.2, help="Delay between API calls in seconds.")
    parser.add_argument("--output-dir", type=Path, default=REPORT_DIR, help="Directory for generated reports.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    works = fetch_works(args.from_year, args.per_query, args.mailto, args.sleep)
    ranked = rank_works(works, args.max_items)
    if not ranked:
        print("Warning: no records were fetched. Reports will contain only the header.", file=sys.stderr)
    today = dt.date.today().isoformat()
    markdown_path = args.output_dir / f"weekly_literature_report_{today}.md"
    csv_path = args.output_dir / f"weekly_literature_report_{today}.csv"
    write_markdown(ranked, markdown_path, args.from_year)
    write_csv(ranked, csv_path)
    print(f"Wrote {markdown_path}")
    print(f"Wrote {csv_path}")
    print(f"Records: {len(ranked)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
