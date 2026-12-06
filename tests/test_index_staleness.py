"""Injection test: a replaced annual report must be flagged stale until the index is rebuilt, and rebuilt incrementally."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("pdfplumber")
pytest.importorskip("reportlab")

SPEC = importlib.util.spec_from_file_location(
    "prevention_inject_stale", Path(__file__).resolve().parents[1] / "scripts/prevention_inject_stale.py")
inject = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inject)


@pytest.fixture(scope="module")
def result():
    return inject.main()


def test_answers_come_from_the_old_version_until_rebuilt_but_are_flagged_stale(result):
    assert result["v1_indexed_v1_current"]["wrong_rate"] == 0
    stale = result["after_update_without_rebuild"]
    assert stale["wrong_rate"] == 1.0 and stale["answers_flagged_stale"] == stale["questions"]
    assert stale["stale_detected"] == sorted([inject.EN, inject.ZH])


def test_incremental_rebuild_restores_answers_and_clears_the_flag(result):
    assert result["after_rebuild"]["wrong_rate"] == 0
    assert result["after_rebuild"]["answers_flagged_stale"] == 0 and result["after_rebuild"]["stale_detected"] == []


def test_only_changed_documents_are_rebuilt(result):
    assert result["rebuild_again_nothing_changed"]["rebuilt"] == []
    assert result["rebuild_again_nothing_changed"]["chunks_written"] == 0
    one = result["one_of_two_replaced_rebuild"]
    assert one["rebuilt"] == [inject.ZH] and one["unchanged"] == [inject.EN]
    assert one["chunks_written"] < result["initial_index"]["chunks_written"]


def test_chunks_a_new_version_dropped_are_retired(result):
    assert result["chunk_removed_with_retire"]["removed_passage_still_retrievable"] is False
    assert result["chunk_removed_without_retire"]["removed_passage_still_retrievable"] is True
