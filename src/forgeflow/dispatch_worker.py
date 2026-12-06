"""A dispatch worker that survives a deploy: it records its code version and stops cleanly on SIGTERM.

Rolling a new version out sends SIGTERM to the old worker while it may hold a lease. Kubernetes' contract for that
(SIGTERM, stop taking work, finish or hand back what is running within the grace period, exit) is the same idea
as the rainbow deployment Anthropic describes for its research system and the worker versioning Temporal offers:
the old version drains, the new one picks up what is handed back.

Here, on SIGTERM the worker

1. takes no new run;
2. gives the work in hand ``grace_s`` seconds to finish and then dispatches as usual;
3. otherwise hands the lease back with ``Store.release_dispatch(reason="SIGTERM_GRACE_EXPIRED")`` so a worker of
   the new version can claim at once, instead of waiting for the lease to expire and then going through
   recover / cleanup review.

The store is given by the caller. The production store (forgeflow.local.load_store) blocks the legacy hardware
approval that this dispatch consumes, so the injection test supplies the plain Store on a throwaway SQLite file.

The lease epoch, the approval being consumed once and the receipt being unique per action (Store.dispatch_local)
are what keep the side effect at one however the hand-over goes; a lease that already ran out is refused as
STALE_LEASE. The code version is written into the STEP_CLAIMED / DISPATCH_RELEASED events of the run.
"""

from __future__ import annotations

import argparse
import importlib
import json
import signal
import sys
import threading
import time

from .contracts import DomainError, Principal, Scope


class DispatchWorker:
    def __init__(self, store, principal: Principal, scope: Scope, *, version: str, owner: str,
                 ttl: int = 30, grace_s: float = 20.0, graceful: bool = True, poll_s: float = 0.1):
        self.store, self.principal, self.scope = store, principal, scope
        self.version, self.owner, self.ttl, self.grace_s = version, owner, ttl, grace_s
        self.graceful, self.poll_s = graceful, poll_s
        self.draining = threading.Event()
        self.drain_started: float | None = None

    def install_signal_handlers(self) -> None:
        if self.graceful:
            signal.signal(signal.SIGTERM, lambda *_: self.drain())

    def drain(self) -> None:
        self.drain_started = time.monotonic()
        self.draining.set()

    def _claim(self, run_id: str, deadline: float) -> dict | None:
        """Claim the run's dispatch step; a lease left behind by a dead worker is recovered once it has expired."""
        while not self.draining.is_set() and time.monotonic() < deadline:
            try:
                return self.store.claim(self.principal, self.scope, run_id, self.owner, ttl=self.ttl,
                                        version=self.version)
            except DomainError as exc:
                if exc.code == "RECOVERY_REQUIRED":
                    self.store.recover(self.principal, self.scope, run_id)
                elif exc.code == "CLEANUP_REQUIRED":
                    self.store.acknowledge_recovery(self.principal, self.scope, run_id, "NOT_STARTED")
                elif exc.code != "LEASE_BUSY":
                    raise
                time.sleep(self.poll_s)
        return None

    def _heartbeats(self, lease: dict, stop: threading.Event) -> threading.Thread:
        def beat():
            while not stop.wait(self.ttl / 3):
                try:
                    self.store.heartbeat(self.principal, self.scope, lease["run_id"], lease["token"],
                                         lease["epoch"], ttl=self.ttl)
                except DomainError:
                    return

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        return thread

    def run(self, run_id: str, action_id: str, work_s: float, wait_s: float = 120.0) -> dict:
        """Claim, do ``work_s`` seconds of preparation (a model call, a sandbox), then dispatch the action."""
        lease = self._claim(run_id, time.monotonic() + wait_s)
        if lease is None:
            return {"outcome": "NOT_CLAIMED", "version": self.version}
        stop = threading.Event()
        self._heartbeats(lease, stop)
        try:
            finish = time.monotonic() + work_s
            while time.monotonic() < finish:
                if self.draining.is_set() and time.monotonic() - self.drain_started > self.grace_s:
                    self.store.release_dispatch(self.principal, self.scope, run_id, lease["token"],
                                                lease["epoch"], reason="SIGTERM_GRACE_EXPIRED",
                                                version=self.version)
                    return {"outcome": "RELEASED", "reason": "SIGTERM_GRACE_EXPIRED", "version": self.version}
                time.sleep(min(self.poll_s, max(0.0, finish - time.monotonic())))
            result = self.store.dispatch_local(self.principal, self.scope, run_id, action_id, self.owner,
                                               lease_token=lease["token"], epoch=lease["epoch"])
            if result.get("state") != "COMPLETED":
                self.store.release_dispatch(self.principal, self.scope, run_id, lease["token"], lease["epoch"],
                                            reason="NEXT_ACTION", version=self.version)
            return {"outcome": "DISPATCHED", "replayed": result["replayed"], "version": self.version}
        finally:
            stop.set()


def _factory(spec: str):
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--store-factory", required=True, help="module:callable(db_url) returning the Store to use")
    ap.add_argument("--scope", required=True, help="Scope as JSON")
    ap.add_argument("--run", required=True)
    ap.add_argument("--action", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--work-s", type=float, default=0)
    ap.add_argument("--ttl", type=int, default=30)
    ap.add_argument("--grace-s", type=float, default=20)
    ap.add_argument("--wait-s", type=float, default=120)
    ap.add_argument("--no-graceful", action="store_true")
    args = ap.parse_args(argv)
    scope = Scope(**json.loads(args.scope))
    principal = Principal(subject_id=f"worker-{args.version}", kind="service", scopes=(scope,), clearance=3,
                          roles=frozenset({"worker"}))
    worker = DispatchWorker(_factory(args.store_factory)(args.db), principal, scope, version=args.version,
                            owner=f"{args.version}-{id(args) % 10000}", ttl=args.ttl, grace_s=args.grace_s,
                            graceful=not args.no_graceful)
    worker.install_signal_handlers()
    print(json.dumps(worker.run(args.run, args.action, args.work_s, args.wait_s)), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
