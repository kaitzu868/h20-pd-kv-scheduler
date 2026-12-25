"""CPU-only discrete-event fault injection. Times are artificial, never GPU results."""
import heapq
import itertools
from collections import Counter, deque
from pd_router import Router
from workload import validate


def simulate(trace, prefills=2, capacities=(600, 600), max_wait_ms=300, faults=True):
    validate(trace)
    router = Router(prefills, list(capacities), 16)
    events, history, queue = [], [], deque()
    outcomes, fault_by_id = {}, {}
    serial = itertools.count()
    cases = ["normal", "duplicate", "cancel", "timeout", "restart", "late", "normal"]

    def push(ms, event, data):
        heapq.heappush(events, (ms, next(serial), event, data))

    for i, row in enumerate(trace["requests"]):
        push(row["at_ms"], "incoming", row)
        fault_by_id[row["id"]] = cases[i % len(cases)] if faults else "normal"

    def log(event, rid, t=None):
        history.append(dict(ms=now, event=event, id=rid, used=router.used,
                            p=t.prefill if t else None, d=t.decode if t else None))

    def schedule(row, t):
        rid = row["id"]
        fault = fault_by_id[rid]
        log("reserve", rid, t)
        push(now + 5, "prefill", t)
        if fault == "timeout":
            push(now + 200, "expire", t)
        elif fault == "cancel":
            push(now + 3, "cancel", t)
        elif fault == "restart":
            push(now + 8, "restart", t)
        else:
            push(now + 80, "complete", t)
            if fault in ("duplicate", "late"):
                push(now + (81 if fault == "duplicate" else 350), "complete", t)

    while events:
        now, _, event, item = heapq.heappop(events)
        if event == "incoming":
            queue.append(item)
            log("arrival", item["id"])
            push(now + max_wait_ms, "wake", None)
        elif event == "restore":
            router.restore(item)
            log("restored", f"d{item}")
        elif event == "restart":
            t = item
            if t.request_id not in outcomes:
                for affected in router.disconnect(t.decode):
                    outcomes[affected.request_id] = "restart"
                    log("quarantine", affected.request_id, affected)
                    push(now + 12, "ack", affected)
                push(now + 15, "restore", t.decode)
        elif event == "expire":
            for t in router.expire(now):
                outcomes[t.request_id] = "timeout"
                log("timeout", t.request_id, t)
                push(now + 12, "ack", t)
        elif event != "wake":
            t = item
            rid = t.request_id
            if event == "cancel":
                if router.cancel(t):
                    outcomes[rid] = "cancel"
                    log(event, rid, t)
                    push(now + 12, "ack", t)
            elif event == "prefill":
                log(event if router.prefill_done(t) else "ignored", rid, t)
            elif event == "complete" and rid in outcomes:
                # Only a cleanup ack may release a quarantined request in this mock.
                if outcomes[rid] == "ok" and router.confirm_released(t):
                    raise AssertionError("duplicate callback debited twice")
                log("ignored", rid, t)
            elif router.confirm_released(t):
                outcomes.setdefault(rid, "ok")
                log(event, rid, t)
            else:
                log("ignored", rid, t)
        while queue:
            r = queue[0]
            if now >= r["at_ms"] + max_wait_ms:
                outcomes[r["id"]] = "queue_timeout"
                log("queue_timeout", r["id"])
            else:
                t = router.reserve(r["id"], r["prompt"], r["output"], now, now + 200)
                if t is None:
                    break
                schedule(r, t)
            queue.popleft()
        if not all(0 <= u <= c for u, c in zip(router.used, capacities)):
            raise AssertionError("KV budget invariant violated")
    if not router.idle or queue or len(outcomes) != len(trace["requests"]):
        raise AssertionError("undrained work or lost request")
    stats = dict(mode="CPU simulation", requests=len(outcomes), states=dict(Counter(outcomes.values())),
                 remaining_blocks=router.used, events=len(history))
    return stats, history
