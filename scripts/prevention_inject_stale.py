"""Injection test: the company replaces its annual report; the index is not rebuilt, then it is rebuilt incrementally.

Usage: python scripts/prevention_inject_stale.py [out.json]
The "new version" is made from the repo's synthetic ground truth (fixtures/financial-pdf/ground_truth.json) with key
numbers changed. Retrieval is the lexical ranker and the answer is the number found in the top-3 retrieved passages, so the
test needs no model and costs nothing. An answer is right when it carries the number of the CURRENT version.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import make_financial_pdfs as gen  # noqa: E402

from forgeflow.report_desk import ReportDesk  # noqa: E402

ZH, EN = "cc_annual_report_2025_zh", "cc_form10k_2025_en"
# (question, old number, new number): every one is a sentence of the report's management discussion.
CHANGES = [
    ("fiscal 2025 total revenue", "$176.5 million", "$142.0 million", EN),
    ("cash and cash equivalents December 31, 2025", "$63.4 million", "$41.2 million", EN),
    ("income from operations nearly doubled", "$14.6 million", "$9.8 million", EN),
    ("gross margin improved prior year freight costs", "42.6%", "39.1%", EN),
]
# The Chinese report changes too (so the rebuild has two changed documents), but is not scored: the lexical ranker
# does not segment Han text and the Han-bigram option is off by default, so Chinese questions retrieve nothing here.
ZH_ONLY = [("128,456.32", "98,123.45"), ("9,012.73", "7,654.32"), ("28,765.43", "31,200.10"), ("186项", "142项")]


def modified_truth(dst: Path) -> Path:
    text = (ROOT / "fixtures/financial-pdf/ground_truth.json").read_text(encoding="utf-8")
    for old, new in [(c[1], c[2]) for c in CHANGES] + ZH_ONLY:
        assert old in text, old
        text = text.replace(old, new)
    dst.write_text(text, encoding="utf-8")
    return dst


def write_sources(folder: Path, period: dict[str, str]) -> Path:
    entries = []
    for key, company, doc, lang, pages in ((EN, "Example Co.", "Form 10-K", "en", 2), (ZH, "示例公司", "年度报告", "zh", 4)):
        data = (folder / f"{key}.pdf").read_bytes()
        entries.append({"key": key, "company": company, "document": doc, "language": lang, "pages": pages,
                        "url": "-", "period": period[key], "sha256": hashlib.sha256(data).hexdigest()})
    path = folder / "sources.json"
    path.write_text(json.dumps({"reports": entries}))
    return path


def score(desk: ReportDesk, version: str) -> dict:
    """``version`` is the version that is CURRENT in the world: "old" (v1 numbers) or "new" (v2 numbers); the answer is read from the top-3 retrieved passages."""
    right = wrong_old = 0
    stale_flagged = 0
    for question, old, new, _doc in CHANGES:
        found = desk.evidence(question, top_k=3)
        hits = found["hits"]
        hit = hits[0] if hits else None
        text = "\n".join(h.content for h in hits)
        current, other = (new, old) if version == "new" else (old, new)
        right += current in text
        wrong_old += other in text
        citation = desk.citation(hit, question) if hit else {}
        stale_flagged += bool(citation.get("stale"))
    n = len(CHANGES)
    return {"questions": n, "answered_with_current_number": right, "answered_with_other_version_number": wrong_old,
            "wrong_rate": round(1 - right / n, 3), "answers_flagged_stale": stale_flagged}


def chunk_removed(tmp: Path, v1: Path, *, retire: bool) -> dict:
    """The new version of the English report drops its liquidity passage; is the old passage still retrievable?"""
    from forgeflow.evt_store import EVTBoundStore

    live = tmp / "live"
    live.mkdir(parents=True)
    for key in (EN, ZH):
        shutil.copy(v1 / f"{key}.pdf", live / f"{key}.pdf")
    desk = ReportDesk(live, tmp / "work", ollama_url="http://127.0.0.1:9", orchestration="single",
                      sources=write_sources(live, {EN: "FY2025", ZH: "2025"}))
    desk.load()
    truth = json.loads((ROOT / "fixtures/financial-pdf/ground_truth.json").read_text(encoding="utf-8"))
    for doc in truth["documents"]:
        if doc["file"] == f"{EN}.pdf":
            doc["pages"][1]["blocks"] = [b for b in doc["pages"][1]["blocks"] if b["type"] == "table"]
    (tmp / "truth_v3.json").write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
    gen.generate(tmp / "v3", tmp / "truth_v3.json")
    shutil.copy(tmp / "v3" / f"{EN}.pdf", live / f"{EN}.pdf")
    write_sources(live, {EN: "FY2025", ZH: "2025"})
    original = EVTBoundStore.retire_document
    if not retire:
        EVTBoundStore.retire_document = lambda self, *a, **k: None
    try:
        report = desk.load()
    finally:
        EVTBoundStore.retire_document = original
    hits = desk.evidence("cash and cash equivalents December 31, 2025", top_k=5)["hits"]
    report["removed_passage_still_retrievable"] = any("$63.4 million" in h.content for h in hits)
    return report


def main() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        v1, v2, live, work = tmp / "v1", tmp / "v2", tmp / "live", tmp / "work"
        gen.generate(v1)
        gen.generate(v2, modified_truth(tmp / "truth_v2.json"))
        # only the two documents that differ are really replaced; both keep their name (a new year's file)
        live.mkdir()
        for key in (EN, ZH):
            shutil.copy(v1 / f"{key}.pdf", live / f"{key}.pdf")
        desk = ReportDesk(live, work, ollama_url="http://127.0.0.1:9", orchestration="single",
                          sources=write_sources(live, {EN: "FY2025", ZH: "2025"}))
        first = desk.load()
        out: dict = {"initial_index": first, "v1_indexed_v1_current": score(desk, "old")}
        # --- the update arrives: v2 files replace v1, the verified-hash record is updated, nobody rebuilds
        for key in (EN, ZH):
            shutil.copy(v2 / f"{key}.pdf", live / f"{key}.pdf")
        write_sources(live, {EN: "FY2025", ZH: "2025"})
        desk.sources = live / "sources.json"
        out["after_update_without_rebuild"] = {**score(desk, "new"), "stale_detected": sorted(desk.stale())}
        # --- incremental rebuild
        out["rebuild"] = desk.load()
        out["after_rebuild"] = {**score(desk, "new"), "stale_detected": sorted(desk.stale())}
        out["rebuild_again_nothing_changed"] = desk.load()
        # --- only one of the two documents changes (the zh report is replaced by an unchanged copy of v1)
        shutil.copy(v1 / f"{ZH}.pdf", live / f"{ZH}.pdf")
        write_sources(live, {EN: "FY2025", ZH: "2025"})
        out["one_of_two_replaced_rebuild"] = desk.load()
        out["chunk_removed_with_retire"] = chunk_removed(tmp / "a", v1, retire=True)
        out["chunk_removed_without_retire"] = chunk_removed(tmp / "b", v1, retire=False)
        return out


if __name__ == "__main__":
    result = main()
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text + "\n")
    print(text)
