import json
import os
import tempfile
import time
import unittest
from unittest import mock

from troupe.face import sessions

SID = "11111111-2222-3333-4444-555555555555"


def build(root, n=4000):
    folder = os.path.join(root, "projects", "-tmp-proj")
    os.makedirs(folder)
    with open(os.path.join(folder, SID + ".jsonl"), "w", encoding="utf-8") as fh:
        for k in range(n):
            role = "user" if k % 2 == 0 else "assistant"
            text = f"message {k} " + ("x" * 9000 if k == n - 1 else "")
            fh.write(json.dumps({"type": role, "timestamp": "2026-11-16T10:00:00Z", "message": {"content": text}}) + "\n")
    return root


class TranscriptPagingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        build(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": self.tmp.name})
        self.env.start()
        self.index = sessions.SessionIndex(lambda: {})

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_newest_page_default_with_cursor_and_totals(self):
        t0 = time.time()
        page = sessions.transcript_page(self.index, "claude", SID)
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(len(page["messages"]), 80)
        self.assertEqual((page["meta"]["total"], page["meta"]["has_more"], page["meta"]["next_before"]), (4000, True, 3920))
        self.assertEqual([page["messages"][0]["i"], page["messages"][-1]["i"]], [3920, 3999])

    def test_before_walks_back_to_the_start_without_gaps(self):
        seen, before = [], None
        while True:
            page = sessions.transcript_page(self.index, "claude", SID, limit=400, before=before)
            seen = [m["i"] for m in page["messages"]] + seen
            if not page["meta"]["has_more"]:
                break
            before = page["meta"]["next_before"]
        self.assertEqual(seen, list(range(4000)))

    def test_long_text_trimmed_and_expandable(self):
        page = sessions.transcript_page(self.index, "claude", SID)
        last = page["messages"][-1]
        self.assertTrue(last["truncated"])
        self.assertEqual(last["text_len"], len("message 3999 " + "x" * 9000))
        self.assertLessEqual(len(last["text"]), sessions.PAGE_TEXT + 1)
        full = sessions.transcript_page(self.index, "claude", SID, expand=3999)
        self.assertEqual(len(full["text"]), last["text_len"])   # nothing lost: the full text is one call away

    def test_missing_and_out_of_range(self):
        self.assertIsNone(sessions.transcript_page(self.index, "claude", "nope"))
        self.assertEqual(sessions.transcript_page(self.index, "claude", SID, expand=99999)["text"], "")
        self.assertEqual(sessions.transcript_page(self.index, "claude", SID, before=0)["messages"], [])


if __name__ == "__main__":
    unittest.main()
