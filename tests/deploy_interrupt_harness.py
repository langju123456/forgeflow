"""Injection test: a deploy (SIGTERM + new version) arrives while v1 holds a lease on a long dispatch.

Usage: python tests/deploy_interrupt_harness.py [out.json]
Compares the graceful worker (forgeflow.dispatch_worker) with the same worker without a SIGTERM handler.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def make_store(db):
    return Store(db)

from forgeflow.contracts import Principal, RunRequest, Scope  # noqa: E402
from forgeflow.store import Event, Receipt, Store, filters  # noqa: E402

TTL, WORK_S, GRACE_S = 3, 6.0, 1.0


def make_run(db: str):
    store = Store(db)
    store.create_schema()
    scope = Scope(tenant_id="t" + uuid4().hex[:12], workspace_id="w", project_id="aurora")
    human = Principal(subject_id="reviewer", kind="user", scopes=(scope,), clearance=3,
                      roles=frozenset({"admin", "reviewer", "submitter", "hardware", "memory_writer"}))
    worker = Principal(subject_id="runtime", kind="service", scopes=(scope,), clearance=3,
                       roles=frozenset({"worker", "hardware", "memory_writer"}))
    run = store.submit(human, RunRequest(scope=scope, fixture_id="aurora-pass"), "k")
    claim = store.claim(worker, scope, run["id"], "check")
    snapshot = {"policy_version": "1", "skill_version": "1", "rule_version": "1", "classification": 0,
                "input_hash": "a" * 64, "documents": []}
    run = store.complete_check(worker, scope, run["id"], claim["token"], claim["epoch"],
                               {"status": "SUCCEEDED", "cleanup": "REMOVED", "artifacts": [], "stdout": "x"},
                               {"status": "PASS", "evidence": []}, snapshot)
    for approval in run["approvals"]:
        latest = store.get_run(human, scope, run["id"])
        store.decide(human, scope, approval["id"], approval["proposal_hash"], latest["revision"], "APPROVED")
    run = store.get_run(human, scope, run["id"])
    return store, scope, run["id"], run["actions"][0]["id"]


def spawn(db, scope, run_id, action_id, version, *, work_s, graceful):
    cmd = [sys.executable, "-m", "forgeflow.dispatch_worker", "--db", db, "--scope", scope.model_dump_json(),
           "--run", run_id, "--action", action_id, "--version", version, "--store-factory", "deploy_interrupt_harness:make_store", "--work-s", str(work_s),
           "--ttl", str(TTL), "--grace-s", str(GRACE_S), "--wait-s", "60"]
    if not graceful:
        cmd.append("--no-graceful")
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, env={"PYTHONPATH": f"{ROOT / 'src'}:{ROOT / 'tests'}",
                                                                           "PATH": "/usr/bin:/bin"})


def scenario(graceful: bool, task_s: float = WORK_S) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db = f"sqlite:///{tmp}/state.sqlite"
        store, scope, run_id, action_id = make_run(db)
        v1 = spawn(db, scope, run_id, action_id, "v1", work_s=task_s, graceful=graceful)
        time.sleep(2.0)  # v1 holds the lease and is mid-task
        t_term = time.monotonic()
        v1.send_signal(signal.SIGTERM)
        v2 = spawn(db, scope, run_id, action_id, "v2", work_s=0.2, graceful=True)
        out2, _ = v2.communicate(timeout=90)
        takeover_s = time.monotonic() - t_term
        out1, _ = v1.communicate(timeout=30)
        with Session(store.engine) as s:
            effects = s.scalar(select(func.count()).select_from(Receipt).where(*filters(Receipt, scope)))
            events = list(s.scalars(select(Event).where(*filters(Event, scope), Event.run_id == run_id)
                                    .order_by(Event.sequence)))
        final = store.get_run(Principal(subject_id="r", kind="user", scopes=(scope,), clearance=3,
                                        roles=frozenset({"admin", "reviewer", "submitter"})), scope, run_id)
        kinds = [(e.kind, e.payload.get("code_version"), e.payload.get("reason")) for e in events
                 if e.kind in {"STEP_CLAIMED", "DISPATCH_RELEASED", "LEASE_REVOKED", "ACTION_SUCCEEDED"}]
        return {"graceful": graceful, "v1_exit": v1.returncode, "v1_stdout": out1.strip(),
                "v2_stdout": out2.strip(), "final_state": final["state"], "side_effects": effects,
                "takeover_s_after_sigterm": round(takeover_s, 2), "events": kinds,
                "config": {"lease_ttl_s": TTL, "task_s": task_s, "grace_s": GRACE_S}}


if __name__ == "__main__":
    results = {"with_guard": scenario(True), "without_guard": scenario(False),
               "with_guard_task_finishes_in_grace": scenario(True, task_s=2.5)}
    text = json.dumps(results, indent=2, ensure_ascii=False)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text + "\n")
    print(text)
