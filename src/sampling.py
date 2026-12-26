"""Best-effort metrics stream. No references to request clients, tickets or stop flags."""
import asyncio
import json
import math
import threading
import httpx
from audit import GAUGES, PREEMPT, parse


async def fetch(client, url, timeout):
    async def scrape():
        response = await client.get(url + "/metrics")
        response.raise_for_status()
        values = await asyncio.to_thread(parse, response.text)
        result = {key: values[key] for key in GAUGES}
        if PREEMPT in values:
            result[PREEMPT] = values[PREEMPT]
        return result
    try:
        return await asyncio.wait_for(scrape(), timeout)
    except Exception as exc:
        return {"error": type(exc).__name__, "reason": str(exc)[:160]}


def append(path, rows):
    with path.open("a", encoding="utf8") as out:
        for record in rows:
            print(json.dumps(record, allow_nan=False), file=out)


class Sampler:
    def __init__(self, path, params, transport=None):
        self.path, self.params, self.transport = path, params, transport
        self.done = threading.Event()
        self.stats = dict(ticks=0, skipped_ticks=0, errors=0, workers={})
        self.period = params.get("sample_ms", 0)
        self.timeout = params.get("sample_timeout_ms", 300) / 1000

    async def run(self, clock, snapshot):
        if not self.period:
            return
        try:
            await asyncio.to_thread(self.collect, clock, snapshot)
        except Exception as exc:
            self.stats["failure"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    def collect(self, clock, snapshot):
        # The only shared reads are an immutable block tuple and queue length.
        # Separate event loop isolates client setup, text parsing and file I/O.
        asyncio.run(self._collect(clock, snapshot))

    async def _collect(self, clock, snapshot):
        try:
            endpoints = [(role, i, url) for role, urls in
                         (("P", self.params["prefills"]),
                          ("D" if self.params["prefills"] else "M", self.params["decoders"]))
                         for i, url in enumerate(urls)]
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False,
                                         transport=self.transport) as client:
                due = 0
                while not self.done.is_set():
                    start = clock()
                    blocks, queued = snapshot()
                    async def one(role, i, url):
                        worker = role + str(i)
                        record = dict(worker=worker, at_ms=start, due_ms=due, queue=queued)
                        if role != "P":
                            physical = self.params["kv_tokens"][i] // self.params["block_size"]
                            record.update(reserved_blocks=blocks[i], budget_blocks=self.params["capacities"][i],
                                          physical_blocks=physical, reserved_fraction=blocks[i]/physical)
                        values = await fetch(client, url, self.timeout)
                        record.update(values, end_ms=clock())
                        stats = self.stats["workers"].setdefault(worker, dict(valid=0, errors=0))
                        if "error" in values:
                            stats["errors"] += 1
                            self.stats["errors"] += 1
                            return record
                        usage = values[GAUGES[2]]
                        stats["valid"] += 1
                        stats["peak_kv"] = max(stats.get("peak_kv", 0), usage)
                        if role != "P":
                            diff = record["reserved_fraction"] - usage
                            record["gap_pp"] = 100 * diff
                            stats["mean_abs_gap_pp"] = stats.get("mean_abs_gap_pp", 0) + (
                                abs(100 * diff) - stats.get("mean_abs_gap_pp", 0)) / stats["valid"]
                        if PREEMPT not in values:
                            record["missing_preemptions"] = True
                            stats["missing_preemptions"] = stats.get("missing_preemptions", 0) + 1
                            return record
                        previous = stats.get("last_counter")
                        if previous is not None:
                            delta = values[PREEMPT] - previous
                            if delta < 0:
                                record["counter_reset"] = True
                                stats["counter_reset"] = True
                            else:
                                record["preemptions_since_valid"] = delta
                        stats["last_counter"] = values[PREEMPT]
                        return record
                    rows = await asyncio.gather(*(one(*args) for args in endpoints))
                    append(self.path, rows)
                    self.stats["ticks"] += 1
                    intervals = max(1, math.ceil((clock()-due)/self.period))
                    self.stats["skipped_ticks"] += intervals-1
                    due += intervals*self.period
                    self.done.wait(max(0, due-clock())/1000)
        except Exception as exc:
            # Even an unwritable metrics file must not abort the request stream.
            self.stats["failure"] = f"{type(exc).__name__}: {str(exc)[:160]}"
