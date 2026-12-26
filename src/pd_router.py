"""Single-owner PD router. All callbacks run on the same event loop."""

from dataclasses import dataclass
from itertools import count, islice


@dataclass(frozen=True)
class Ticket:
    request_id: str
    attempt: int
    prefill: int
    decode: int
    blocks: int


@dataclass
class _Active:
    ticket: Ticket
    prompt: int
    deadline_ms: int
    prefilled: bool = False
    cancelling: bool = False


class Router:
    """Per-decoder soft KV budgets, in whole blocks, after static safety margin."""

    def __init__(self, prefills: int, capacities: list[int], block_size: int,
                 policy: str = "kv", admission: bool = True):
        if prefills < 1 or not capacities or min(capacities) <= 0 or block_size <= 0:
            raise ValueError("invalid worker count, block capacity or block size")
        if policy not in ("round_robin", "shortest", "kv"):
            raise ValueError("unknown policy")
        self.capacity = tuple(capacities)
        self.block_size = block_size
        self.policy = policy
        self.admission = admission
        self._prompt_load = [0] * prefills
        self._used = [0] * len(capacities)
        self._requests = [0] * len(capacities)
        self._active: dict[str, _Active] = {}
        self._attempts = count(1)
        self._cursor = 0
        self._p_cursor = 0
        self._offline = set()

    @property
    def idle(self) -> bool:
        return not (self._active or any(self._used) or any(self._requests)
                    or any(self._prompt_load))

    def disconnect(self, decode: int) -> list[Ticket]:
        """Quarantine a D. In-flight reservations survive until cleanup is verified."""
        if not 0 <= decode < len(self.capacity):
            raise ValueError("unknown decoder")
        self._offline.add(decode)
        affected = [s.ticket for s in self._active.values() if s.ticket.decode == decode]
        for ticket in affected:
            self.cancel(ticket)
        return affected

    def restore(self, decode: int) -> None:
        """Only after external health and cleanup checks."""
        if decode not in self._offline or self._requests[decode]:
            raise RuntimeError("decoder is not quarantined or still holds requests")
        self._offline.remove(decode)

    @property
    def used(self) -> tuple[int, ...]:
        return tuple(self._used)

    def blocks_for(self, prompt, output):
        return (prompt + output + self.block_size - 1) // self.block_size

    def available(self, blocks):
        return {i: cap - self._used[i] for i, cap in enumerate(self.capacity)
                if i not in self._offline and cap >= blocks}

    def reserve(self, request_id: str, prompt: int, max_output: int,
                now_ms: int, deadline_ms: int, *, exclude=None) -> Ticket | None:
        """None means backpressure. Caller retries with the original deadline."""
        if not request_id or request_id in self._active or min(prompt, max_output) <= 0:
            raise ValueError("invalid request or duplicate active ID")
        if now_ms >= deadline_ms:
            raise TimeoutError(request_id)
        blocks = self.blocks_for(prompt, max_output)
        eligible = [d for d, cap in enumerate(self.capacity) if cap >= blocks]
        if not eligible:
            raise ValueError("request exceeds every decoder's budget")
        eligible = [d for d in eligible if d not in self._offline and d != exclude]
        if self.admission:
            eligible = [d for d in eligible if self._used[d] + blocks <= self.capacity[d]]
        if not eligible:
            return None

        def score(d):
            rotation = (d - self._cursor) % len(self.capacity)
            if self.policy == "round_robin":
                return (rotation,)
            if self.policy == "shortest":
                return (self._requests[d], rotation)
            return ((self._used[d] + blocks) / self.capacity[d], self._requests[d], rotation)

        d = min(eligible, key=score)
        # Rotate P ties independently of D, including low-load 3P1D.
        n = len(self._prompt_load)
        p = min(range(n), key=lambda j: (self._prompt_load[j], (j-self._p_cursor) % n))
        self._p_cursor = (p+1) % n
        t = Ticket(request_id, next(self._attempts), p, d, blocks)
        self._active[request_id] = _Active(t, prompt, deadline_ms)
        self._cursor = (d + 1) % len(self.capacity)
        self._used[d] += blocks
        self._requests[d] += 1
        self._prompt_load[p] += prompt
        return t

    def _lookup(self, t: Ticket) -> _Active | None:
        state = self._active.get(t.request_id)
        return state if state and state.ticket == t else None

    def prefill_done(self, t: Ticket) -> bool:
        state = self._lookup(t)
        if not state or state.prefilled or state.cancelling:
            return False
        self._prompt_load[t.prefill] -= state.prompt
        state.prefilled = True
        return True

    def cancel(self, t: Ticket) -> bool:
        """Request abort once. The backend may still be using KV blocks."""
        state = self._lookup(t)
        if not state or state.cancelling:
            return False
        state.cancelling = True
        return True

    def expire(self, now_ms: int) -> list[Ticket]:
        """Return newly expired tickets to send to the backend for cleanup."""
        return [s.ticket for s in self._active.values()
                if s.deadline_ms <= now_ms and self.cancel(s.ticket)]

    def confirm_released(self, t: Ticket) -> bool:
        """Call only after backend completion or verified cleanup."""
        state = self._lookup(t)
        if not state:
            return False
        if not state.prefilled:
            self._prompt_load[t.prefill] -= state.prompt
        self._used[t.decode] -= t.blocks
        self._requests[t.decode] -= 1
        del self._active[t.request_id]
        return True


@dataclass
class Pending:
    blocks: int
    entered: float
    expires: float
    blocked: float | None = None
    bypasses: int = 0
    target: int | None = None
    global_hold: bool = False


class AdmissionQueue:
    """Only the selected coroutine may reserve. No await between choice and commit."""
    def __init__(self, router, backfill=False, scan=8, bypass_limit=4, aging_ms=500,
                 global_protect=False):
        if global_protect and not backfill:
            raise ValueError("global protection requires backfill")
        self.global_protect = global_protect
        if min(scan, bypass_limit, aging_ms) <= 0 or (backfill and not router.admission):
            raise ValueError("backfill requires admission and positive limits")
        self.router, self.enabled = router, backfill
        self.scan, self.limit, self.age = scan, bypass_limit, aging_ms
        self.items = {}
        self.backfills = self.protections = 0
        self.blocked_ms = 0.

    def __len__(self):
        return len(self.items)

    def add(self, row, now, expires):
        self.items[row["id"]] = Pending(
            self.router.blocks_for(row["prompt"], row["output"]), now, expires)

    def remove(self, rid, now, result):
        entry = self.items.pop(rid, None)
        if entry is not None:
            delay = 0 if entry.blocked is None else now - entry.blocked
            self.blocked_ms += delay
            if entry.global_hold:
                result["global_hold"] = True
            result.update(hol_ms=delay, bypasses=entry.bypasses, protected_d=entry.target,
                          queue_wait_ms=now-entry.entered)

    def attempt(self, row, now, deadline, result):
        rid = row["id"]
        first = next(iter(self.items))
        head = self.items[first]
        if now >= head.expires:
            return None  # The owner's timeout will remove it and notify waiters.
        excluded = None
        if rid != first:
            if not self.enabled:
                return None
            free = self.router.available(head.blocks)
            if any(n >= head.blocks for n in free.values()):
                return None  # A newly freed worker goes to the head first.
            if free and (head.bypasses >= self.limit or now - head.entered >= self.age):
                if self.global_protect:
                    if not head.global_hold:
                        self.protections += 1
                        head.global_hold = True
                    return None
                if head.target not in free:
                    head.target = max(free, key=free.get)
                    self.protections += 1
                excluded = head.target
            # Prefer the oldest fitting, smaller request, never coroutine wake-up order.
            candidate = next((key for key in islice(self.items, 1, self.scan + 1)
                              if self.items[key].expires > now
                              and self.items[key].blocks < head.blocks
                              and any(d != excluded and n >= self.items[key].blocks
                                      for d, n in self.router.available(self.items[key].blocks).items())), None)
            if candidate != rid:
                return None
        ticket = self.router.reserve(rid, row["prompt"], row["output"], now, deadline,
                                     exclude=excluded)
        if ticket:
            if rid != first:
                head.bypasses += 1
                self.backfills += 1
                result.update(backfill_for=first, excluded_d=excluded)
            self.remove(rid, now, result)
        elif rid == first and head.blocked is None:
            head.blocked = now
        return ticket
