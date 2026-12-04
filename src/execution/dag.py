"""DAG ديناميكي: توازي محدود، أقفال لكل عقدة، إعادة تخطيط عند التعثر، وقاطع دائرة ضد الحلقات."""
import threading
import time
import uuid

from .breaker import CircuitOpen


class Node:
    def __init__(self, node_id, agent, task, depends_on=None, risk="LOW", payload=None):
        self.id = node_id
        self.agent = agent
        self.task = task
        self.depends_on = list(depends_on or [])
        self.risk = risk
        self.payload = payload or {}
        self.status = "pending"
        self.proof = None
        self.attempts = 0


class DynamicDAGOrchestrator:
    """بينفذ عقد DAG بالتوازي، بيقفل كل عقدة (منع تكرار بين وكيلين)، وبعيد التخطيط عند الفشل."""

    def __init__(self, executor, locks=None, breaker=None, max_parallel=3,
                 max_replans=2, replanner=None, clock=None):
        self.executor = executor
        self.locks = locks
        self.breaker = breaker
        self.max_parallel = int(max_parallel)
        self.max_replans = int(max_replans)
        self.replanner = replanner
        self._clock = clock or time.time
        self.replans = 0
        self.runs = 0

    def plan(self, goal, steps):
        nodes = []
        for i, (agent, task, deps, risk) in enumerate(steps):
            nid = "n%d" % (i + 1)
            nodes.append(Node(nid, agent, task, [str(d) for d in (deps or [])], risk))
        return nodes

    def _ready(self, nodes):
        done = {n.id for n in nodes if n.status in ("done", "failed", "skipped")}
        return [n for n in nodes if n.status == "pending" and all(d in done for d in n.depends_on)]

    def _run_node(self, node, goal):
        node.attempts += 1
        lock = None
        if self.locks is not None:
            lock = self.locks("node:%s" % node.id)
            if not lock.acquire(wait_ms=1000):
                node.status = "skipped"
                node.proof = {"ok": False, "error": "locked", "node": node.id}
                return node
        try:
            if self.breaker is not None:
                self.breaker.guard()
            proof = self.executor(node.agent, node.task, node.payload)
            node.proof = proof
            ok = bool(proof and proof.get("ok"))
            node.status = "done" if ok else "failed"
            if self.breaker is not None:
                (self.breaker.record_success if ok else self.breaker.record_failure)()
        except CircuitOpen:
            node.status = "failed"
            node.proof = {"ok": False, "error": "circuit_open", "node": node.id}
            raise
        except Exception as e:  # noqa: BLE001
            node.status = "failed"
            node.proof = {"ok": False, "error": type(e).__name__, "node": node.id}
            if self.breaker is not None:
                self.breaker.record_failure()
        finally:
            if lock is not None:
                lock.release()
        return node

    def run(self, goal, nodes=None):
        self.runs += 1
        nodes = nodes or self.plan(goal, [])
        ids = {n.id for n in nodes}
        for n in nodes:  # وصلة تبعية لخطوة مش موجودة بتخلي الخلية معلقة للأبد
            n.depends_on = [d for d in (n.depends_on or []) if d in ids]
        started = self._clock()
        while True:
            ready = self._ready(nodes)
            if not ready:
                break
            batch = ready[: self.max_parallel]
            threads = []
            for node in batch:
                node.status = "running"
                t = threading.Thread(target=self._run_node, args=(node, goal), daemon=True)
                t.start()
                threads.append(t)
            for t in threads:
                t.join()
            failed = [n for n in nodes if n.status == "failed" and n.proof and n.proof.get("error") != "circuit_open"]
            if failed and self.replanner and self.replans < self.max_replans:
                added = []
                for node in failed:
                    added.extend(self.replanner(node, node.proof) or [])
                if added:
                    self.replans += 1
                    for n in added:
                        n.id = "%s-r%d" % (n.id, self.replans)
                        n.status = "pending"
                    nodes.extend(added)
                    for node in failed:
                        node.status = "pending"
                        node.attempts = 0
            if self.breaker is not None and not self.breaker.allow():
                break
        for n in nodes:
            if n.status == "pending":
                n.status = "skipped"
                n.skip_reason = "dependency_not_met"
        ok = bool(nodes) and any(n.status == "done" for n in nodes) and not any(
            n.status == "failed" for n in nodes)
        return {
            "goal": goal,
            "ok": ok,
            "elapsed_ms": int((self._clock() - started) * 1000),
            "replans": self.replans,
            "nodes": [{"id": n.id, "agent": n.agent, "status": n.status, "attempts": n.attempts,
                       "risk": n.risk, "proof": n.proof, "skip_reason": getattr(n, "skip_reason", None)}
                      for n in nodes],
            "breaker": self.breaker.snapshot() if self.breaker is not None else None,
        }


def new_task_id():
    return "task-" + uuid.uuid4().hex[:12]
