"""Inspect the four registered PDF boundaries and retain all cross-page table IDs for audit."""

import argparse
import hashlib
import json
from pathlib import Path

from forgeflow.contracts import Scope
from forgeflow.pdf_ingest import ingest_pdf

ROOT = Path(__file__).resolve().parents[2]
S4 = ROOT / "preparation/s4/real-reports"
PAIRS = {
    "moutai_2025_annual_zh": [(42, 43, "175,774,971.68")],
    "catl_2025_annual_zh": [(11, 12, "140,629,847"), (26, 27, "748"), (221, 222, "25,504")],
}


def inspect(reports):
    sources = json.loads((S4 / "sources.json").read_text())["reports"]
    documents = {}
    for source in sources:
        key = source["key"]
        path = reports / f"{key}.pdf"
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError(f"Unexpected PDF {key}")
        result = ingest_pdf(path, scope=Scope(tenant_id="local", workspace_id="local", project_id="finance"),
                            roles=["finance"], classification=1)
        spans = [{
            "id": t["id"], "pages": [s["page"] for s in t["segments"]], "title": t["title"],
            "columns": [c["key"] for c in t["columns"]], "rows": len(t["rows"]),
        } for t in result.tables if t["continued"]]
        probes = []
        for start, end, value in PAIRS.get(key, []):
            matches = []
            for t in result.tables:
                pages = [s["page"] for s in t["segments"]]
                for r in t["rows"]:
                    for cell in r["cells"]:
                        if cell["raw"] == value and r["page"] == end:
                            matches.append({"table": t["id"], "pages": pages, "title": t["title"],
                                            "header": t["header_rows"], "unit": t["unit"], "row": r,
                                            "source_line": result.row(t["id"])["content"].splitlines()[0]})
            probes.append({"pages": [start, end], "printed_value": value, "matches": matches,
                           "joined": any(start in m["pages"] and end in m["pages"] for m in matches)})
        documents[key] = {"sha256": result.file_sha256, "pages": len(result.pages), "rows": len(result.rows),
                          "tables": len(result.tables), "continued_tables": spans, "boundary_checks": probes,
                          "warnings": result.warnings}
    return documents


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(inspect(args.reports), indent=1, ensure_ascii=False) + "\n")
