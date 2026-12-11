import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from processing.review_campaigns import Reviewer, review_queue


CAMPAIGN = {
    "campaign_id": "test-campaign", "brand": "Test Brand", "pattern": "{brand}-verify",
    "site_count": 15, "suffix_count": 3, "date": "2026-11-22",
    "first_seen": "2026-11-22T10:01:00Z", "last_seen": "2026-11-22T10:43:00Z",
    "history_start": "2026-11-15", "history_days": 7,
    "history": [{"date": "2026-11-21", "daily_sites": 2, "peak_hourly_sites": 1}],
}


def verdict(evidence_ids):
    content = {"verdict": "likely_coordinated", "evidence_ids": evidence_ids,
               "reason": "Shared naming pattern in a burst", "uncertainty": "CT evidence only"}
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]}


class CampaignReviewTests(unittest.TestCase):
    def test_history_is_available_only_through_one_tool_call(self):
        send = Mock(side_effect=[
            {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "id": "call_1",
                "function": {"name": "get_pattern_history", "arguments": "{}"},
            }]}}]},
            verdict(["E1", "E4"]),
        ])
        reviewer = Reviewer("test-model", 2, send)
        result = reviewer.review(CAMPAIGN)
        first, second = [call.args[0] for call in send.call_args_list]
        self.assertNotIn("nonzero_days", first["messages"][-1]["content"])
        self.assertEqual(first["tools"][0]["function"]["name"], "get_pattern_history")
        self.assertNotIn("response_format", first)
        self.assertNotIn("tools", second)
        self.assertEqual(second["response_format"]["type"], "json_schema")
        history = json.loads(second["messages"][-1]["content"])["evidence"][-1]
        self.assertEqual(history["id"], "E4")
        self.assertEqual(history["nonzero_days"], CAMPAIGN["history"])
        self.assertEqual(result["model_calls"], 2)

    def test_budget_and_cache_prevent_additional_calls(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            queue = root / "queue.jsonl"
            rows = [CAMPAIGN, {**CAMPAIGN, "campaign_id": "another-campaign"}]
            queue.write_text("\n".join(map(json.dumps, rows)))
            send = Mock(return_value=verdict(["E1"]))
            first = review_queue(queue, root / "out", Reviewer("test-model", 1, send))
            self.assertNotIn("tools", send.call_args.args[0])
            second = review_queue(queue, root / "out", Reviewer("test-model", 1, send))
            self.assertEqual(first, {"new_verdicts": 1, "cached_verdicts": 0, "model_calls": 1})
            self.assertEqual(second, {"new_verdicts": 1, "cached_verdicts": 1, "model_calls": 1})

    def test_rejects_evidence_that_was_never_retrieved(self):
        reviewer = Reviewer("test-model", 1, Mock(return_value=verdict(["E4"])))
        with self.assertRaisesRegex(RuntimeError, "invalid evidence"):
            reviewer.review(CAMPAIGN)


if __name__ == "__main__":
    unittest.main()
