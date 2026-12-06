"""Injection test for a deploy that interrupts a running dispatch: real processes, real SIGTERM, SQLite store."""

import pytest

import deploy_interrupt_harness as inject


@pytest.fixture(scope="module")
def results():
    return {"guard": inject.scenario(True), "none": inject.scenario(False),
            "short": inject.scenario(True, task_s=2.5)}


def versions(result, kind):
    return [(v, r) for k, v, r in result["events"] if k == kind]


def test_sigterm_hands_the_lease_back_and_v2_finishes_the_job_once(results):
    r = results["guard"]
    assert r["v1_exit"] == 0 and '"RELEASED"' in r["v1_stdout"] and '"DISPATCHED"' in r["v2_stdout"]
    assert r["side_effects"] == 1
    assert versions(r, "DISPATCH_RELEASED")[0] == ("v1", "SIGTERM_GRACE_EXPIRED")
    assert [v for v, _ in versions(r, "STEP_CLAIMED") if v] == ["v1", "v2"]
    assert not versions(r, "LEASE_REVOKED")  # nobody had to wait for the lease to expire


def test_without_the_guard_v2_waits_for_the_lease_to_expire(results):
    r = results["none"]
    assert r["v1_exit"] != 0 and r["side_effects"] == 1
    assert versions(r, "LEASE_REVOKED")
    assert all(reason != "SIGTERM_GRACE_EXPIRED" for _, reason in versions(r, "DISPATCH_RELEASED"))
    assert r["takeover_s_after_sigterm"] > results["guard"]["takeover_s_after_sigterm"]


def test_a_task_that_ends_within_the_grace_period_is_dispatched_by_v1_and_not_repeated(results):
    r = results["short"]
    assert r["side_effects"] == 1 and '"DISPATCHED"' in r["v1_stdout"]
    assert '"replayed": true' in r["v2_stdout"]
