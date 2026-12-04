"""List paired decisions with physical-page evidence for the frozen scoring rule.

Pass --before/--after indexes built with export_rows.py using each parser revision.
This diagnostics-only script never changes a frozen grade.
"""

import argparse
import gzip
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
S4 = ROOT / "preparation/s4/real-reports"
S6 = ROOT / "preparation/s6/multi-agent"
sys.path.insert(0, str(S4))
from run_qa import accept_match  # noqa: E402

BASE = {
    "original": S4 / "runs/qa-20261106T045713Z/report.json",
    "heldout": S6 / "runs/arms-20261126T100513Z/report.json",
    "confirm": S6 / "runs/arms-20261126T143150Z/report.json",
}


def read_index(path):
    with gzip.open(path, "rt") as stream:
        return dict(json.loads(line) for line in stream)


def assess(q, arm, which, index):
    gold = q.get("gold", {})
    result = q[which][arm]
    top = [h["id"] for h in q["retrieval"]["hits"]]
    if which == "arms":
        top = result["evidence"]["hits"]
    elif "gate" in result:
        top = [top[i] for i in result["gate"]["kept"]]
    citations = result["citations"]
    matches = []
    if q["kind"] == "answerable":
        for identifier in top:
            if identifier.split("#", 1)[0] != q["doc"]:
                continue
            for page, line in index[identifier]:
                matched = accept_match(line, gold["accept"])
                if matched:
                    matches.append({"id": identifier, "page": page, "accept": matched, "line": line,
                                    "gold_page": page in gold["pages"], "cited": identifier in citations})
    foreign = [i for i in citations if i.split("#", 1)[0] != q["doc"]]
    correct = result["score"]["correct"]
    category = None
    if not correct:
        if result["score"]["error"]:
            category = "runtime_or_output_error"
        elif q["kind"] == "absent":
            category = "answered_undisclosed_metric"
        elif result["score"]["right_figure_wrong_citation"]:
            category = "accepted_answer_without_gold_page_citation"
        elif foreign:
            category = "cited_other_company"
        elif result["status"] == "NEEDS_REVIEW":
            category = "verification_sent_to_review"
        elif not matches:
            category = "no_accepted_figure_in_supplied_evidence"
        elif not result["found"]:
            category = "withheld_with_accepted_figure_in_evidence"
        else:
            category = "wrong_answer_with_accepted_figure_in_evidence"
    return {"correct": correct, "status": result["status"], "answer": result["answer"], "cited": citations,
            "wrong_but_confident": result["score"]["wrong_but_confident"], "supplied": top,
            "printed_matches": matches, "diagnosis": category}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round_dir", type=Path)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    args = parser.parse_args()
    before, after = read_index(args.before), read_index(args.after)
    round_dir = args.round_dir
    new = {}
    for path in sorted(round_dir.glob("*/report.json")):
        report = json.loads(path.read_text())
        if "sets" in report:
            for name, spec in report["sets"].items():
                new[name] = spec["questions"]
        elif "modes" in report["summary"]:
            new["original"] = report["questions"]
    for name, questions in new.items():
        base = json.loads(BASE[name].read_text())
        previous = base["questions"] if name == "original" else base["sets"][name]["questions"]
        which = "modes" if name == "original" else "arms"
        assert len(questions) == len(previous) == 40
        categories = {}
        with (round_dir / f"pairs-{name}.jsonl").open("w") as stream:
            for old, q in zip(previous, questions, strict=True):
                assert (old["id"], old["query"], old.get("gold")) == (q["id"], q["query"], q.get("gold"))
                for arm in q[which]:
                    a, b = assess(old, arm, which, before), assess(q, arm, which, after)
                    row = {"id": q["id"], "kind": q["kind"], "question": q["query"], "gold": q.get("gold"),
                           "method": arm, "before": a, "after": b}
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    if b["diagnosis"]:
                        categories.setdefault(arm, Counter())[b["diagnosis"]] += 1
        print(name, categories)


if __name__ == "__main__":
    main()
