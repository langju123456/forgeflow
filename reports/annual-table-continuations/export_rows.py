"""Write the physical page and printed text for each parsed row into a temporary audit index."""

import argparse
import gzip
import json
from pathlib import Path

from forgeflow.contracts import Scope
from forgeflow.pdf_ingest import ingest_pdf

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with gzip.open(args.output, "wt") as out:
        for file in sorted(args.reports.glob("*.pdf")):
            result = ingest_pdf(file, scope=Scope(tenant_id="local", workspace_id="local", project_id="finance"),
                                roles=["finance"], classification=1)
            for row in result.rows:
                if row["kind"] == "table":
                    lines = [(r["page"], " | ".join([r["label"], *(c["raw"] for c in r["cells"])]))
                             for r in row["table"]["rows"]]
                else:
                    lines = [(row["citation"]["page"], line) for line in row["content"].splitlines()[1:]]
                out.write(json.dumps([row["id"], lines], ensure_ascii=False) + "\n")
