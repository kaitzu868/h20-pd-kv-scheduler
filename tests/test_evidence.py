"""Reject broken per-request joins and traces that invalidate the copy-time calculation."""
import unittest

from scripts.tools.check_results import burst_events, profile_events, rows


class EvidenceTests(unittest.TestCase):
    def test_duplicate_request(self):
        events = rows(3, "burst_requests")
        events[1] = events[0]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            burst_events(rows(3), events)

    def test_unmatched_arrival(self):
        events = rows(3, "burst_requests")
        event = next(r for r in events if r["layout"] == "2p2d" and float(r["planned_ms"]) > 1)
        event["planned_ms"] = str(float(event["planned_ms"]) - 1)
        event["ttft_ms"] = str(float(event["ttft_ms"]) + 1)
        with self.assertRaisesRegex(ValueError, "Unmatched burst"):
            burst_events(rows(3), events)

    def test_impossible_prefill(self):
        events = rows(3, "burst_requests")
        event = next(r for r in events if r["layout"] == "2p2d")
        event["prefill_end_ms"] = str(float(event["first_ms"]) + 1)
        with self.assertRaisesRegex(ValueError, "outside request"):
            burst_events(rows(3), events)

    def test_concurrent_copies_require_union(self):
        events = rows(5, "graph_p2p")
        copies = [r for r in events if r["event"] == "copy"]
        copies[1]["start_ns"] = str(int(copies[0]["end_ns"]) - 1)
        with self.assertRaisesRegex(ValueError, "overlapping copies"):
            profile_events(events)
