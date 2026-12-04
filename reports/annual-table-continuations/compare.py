"""Recompute the registered decisions and list source paths using finished, real run reports."""

import argparse
import json
from pathlib import Path

from paired_audit import BASE, HERE, ROOT


def read(path):
    return json.loads(path.read_text())


def only(paths):
    [path] = list(paths)
    return path


def methods(report, dataset):
    if dataset == "original":
        return report["summary"]["modes"]
    return report["sets"][dataset]["summary"]["arms"]


def counts(summary):
    return {"answerable": summary["answerable_correct"]["all"]["n"],
            "absent": summary["absent_correct"]["all"]["n"],
            "confident_errors": summary["wrong_but_confident"]["total"]}


def compare(out, retrieval_path):
    prior = {key: read(path) for key, path in BASE.items()}
    new_qa = only(out.glob("qa-*/report.json"))
    new_arms = only(out.glob("arms-*/report.json"))
    new = {"original": read(new_qa), "heldout": read(new_arms), "confirm": read(new_arms)}
    rows, sources = {}, {}
    for name, first in prior.items():
        second = new[name]
        assert second["status"] == first["status"] == "REAL"
        for key in ["llm_settings", "embedder_cache_key", "inputs_verified"]:
            assert second[key] == first[key], key
        assert second["inputs_unchanged_after"] is True
        if name == "original":
            assert second["prompt_sha256"] == first["prompt_sha256"]
        else:
            assert second["registration"]["pins_sha256"] == first["registration"]["pins_sha256"]
            assert second["sets"][name]["questions_file"] == first["sets"][name]["questions_file"]
        rows[name] = {arm: {"before": counts(old), "after": counts(methods(second, name)[arm])}
                      for arm, old in methods(first, name).items()}
        sources[name] = [str(BASE[name].relative_to(ROOT)),
                         str((new_qa if name == "original" else new_arms).resolve().relative_to(ROOT))]
    qa = rows["original"]["hybrid"]["after"]
    baseline_path = ROOT / "preparation/s2/evaluation/hybrid/runs/20261103T153335-real-hybrid-930f8d99/report.json"
    old, guard = read(baseline_path), read(retrieval_path)
    assert guard["status"] == old["status"] == "REAL_HYBRID_SYNTHETIC"
    # s1_changed_since_seal lists repository files edited after the S1 seal (pyproject.toml joined it after the
    # baseline run); it is information, not a benchmark input.
    def pinned(report):
        return {k: v for k, v in report["inputs_verified"].items() if k != "s1_changed_since_seal"}

    assert pinned(guard) == pinned(old) and guard["benchmark_and_present_s1_unchanged_after"]
    assert guard["embedder_model_detail"]["digest"] == old["embedder_model_detail"]["digest"]
    assert [q["id"] for q in guard["questions"]] == [q["id"] for q in old["questions"]]
    rank_changes = [q["id"] for q, p in zip(guard["questions"], old["questions"], strict=True)
                    if [h["id"] for h in q["hits"]] != [h["id"] for h in p["hits"]]]
    m = guard["metrics"]
    structural = read(HERE / "structure-after.json")
    probes = [v for d in structural.values() for v in d["boundary_checks"]]
    cells = read(HERE / "cell-probes.json")["sets"]
    gates = {"known_boundaries": len(probes) == 4 and all(v["joined"] for v in probes),
             "cells": cells["table_probe"]["counts"].get("OK", 0) >= 26
                      and cells["table_probe_heldout"]["counts"].get("OK", 0) >= 13,
             "original": qa["answerable"] >= 16 and qa["absent"] >= 7 and qa["confident_errors"] <= 14
                         and new["original"]["permissions"]["passed"],
             "synthetic": m["macro_recall_at_5"] >= 35 / 37 and m["core_content_recall_at_5"] >= 28 / 30
                          and m["all_query_leak"]["numerator"] == 0 and m["unanswerable_nonempty_context"]["numerator"] <= 1}
    for name in ["heldout", "confirm"]:
        v = rows[name]["plan_verify"]
        gates[name] = (v["after"]["answerable"] >= v["before"]["answerable"]
                       and v["after"]["absent"] >= v["before"]["absent"] and new[name]["permissions"]["passed"])
    sources["synthetic"] = [str(baseline_path.relative_to(ROOT)), str(retrieval_path.resolve().relative_to(ROOT))]
    return {"sources": sources, "methods": rows, "page_recall_original": [
        d["summary"]["page_recall_at_5"]["all"]["n"] for d in (prior["original"], new["original"])],
        "leak_counts": {name: [prior[name]["permissions"]["leak_total"], new[name]["permissions"]["leak_total"]]
                        for name in prior}, "guard_rank_changes": rank_changes, "gates": gates,
        "overall_passed": all(gates.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round", type=Path)
    parser.add_argument("guardrail", type=Path)
    args = parser.parse_args()
    result = compare(args.round, args.guardrail)
    (args.round / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result["gates"])
