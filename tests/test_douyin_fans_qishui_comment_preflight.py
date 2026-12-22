"""Offline GET-only, exact-text comment preflight and pagination checks."""
from pathlib import Path
import sys
import unittest

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modules.douyin_fans import qishui_actions as actions
from modules.douyin_fans.qishui import API_HOST, TASK_HOST


TRACK = "424242"
TEXT = "这是一条经过确认的测试评论。"
SECRET = "offline-preflight-session-secret"
PRIVATE_ID = "private-user-id"


def service():
    return {"host": API_HOST, "headers": {"Cookie": "sessionid=" + SECRET},
            "cookies": [], "common_params": {}}


class QishuiCommentPreflightTests(unittest.TestCase):
    def scan(self, pages, *, max_pages=3, credentials=None, text=TEXT, track=TRACK):
        self.seen = []
        def handler(request):
            self.seen.append(request)
            page = pages[len(self.seen) - 1]
            if isinstance(page, Exception):
                raise page
            if isinstance(page, httpx.Response):
                return page
            return httpx.Response(200, json=page)
        return actions.preflight_comment_text(
            track_id=track, text=text, service=service() if credentials is None else credentials,
            max_pages=max_pages, transport=httpx.MockTransport(handler))

    def test_exact_text_is_found_with_one_get_without_author_claims_or_private_data(self):
        out = self.scan([{"comments": [{"content": TEXT, "id": PRIVATE_ID,
                                           "user": {"id": PRIVATE_ID}}],
                          "cursor": "private-next-cursor", "has_more": True}])
        self.assertTrue(out["exact_text_exists"])
        self.assertFalse(out["scan_complete"])
        self.assertEqual(out["pages_read"], 1)
        self.assertEqual(out["availability"], "text_found")
        self.assertEqual(len(self.seen), 1)
        request = self.seen[0]
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.path, actions.COMMENTS_PATH)
        self.assertEqual(request.url.params["group_id"], TRACK)
        self.assertEqual(request.url.params["count"], "20")
        self.assertEqual(request.url.params["sort_type"], "time")
        self.assertEqual(request.url.params["cursor"], "")
        self.assertEqual(request.content, b"")
        for private in (TEXT, PRIVATE_ID, SECRET, "private-next-cursor"):
            self.assertNotIn(private, str(out))
        self.assertNotIn("identity_verified", out)

    def test_exact_comparison_does_not_trim_or_normalize_text(self):
        out = self.scan([{"comments": [{"content": " " + TEXT}, {"content": TEXT + "\n"}],
                          "has_more": False}])
        self.assertFalse(out["exact_text_exists"])
        self.assertTrue(out["scan_complete"])
        self.assertEqual(out["availability"], "complete")

    def test_cursor_pagination_finds_later_match_and_never_posts(self):
        out = self.scan([
            {"comments": [{"content": "another"}], "has_more": True, "cursor": "cursor-one"},
            {"comments": [], "has_more": True, "cursor": "cursor-two"},
            {"comments": [{"content": TEXT}], "has_more": False},
        ])
        self.assertTrue(out["exact_text_exists"])
        self.assertTrue(out["scan_complete"])
        self.assertEqual(out["pages_read"], 3)
        self.assertEqual([r.url.params["cursor"] for r in self.seen], ["", "cursor-one", "cursor-two"])
        self.assertTrue(all(r.method == "GET" for r in self.seen))
        self.assertNotIn("cursor-one", str(out))
        self.assertNotIn("cursor-two", str(out))

    def test_only_valid_terminal_page_proves_no_exact_text_in_listing(self):
        out = self.scan([
            {"comments": [{"content": "another"}], "has_more": True, "cursor": "cursor-one"},
            {"comments": [], "has_more": False},
        ])
        self.assertFalse(out["exact_text_exists"])
        self.assertTrue(out["scan_complete"])
        self.assertEqual(out["pages_read"], 2)
        self.assertEqual(len(self.seen), 2)

    def test_page_limit_stays_unknown(self):
        out = self.scan([
            {"comments": [], "has_more": True, "cursor": "cursor-one"},
            {"comments": [], "has_more": True, "cursor": "cursor-two"},
        ], max_pages=2)
        self.assertIsNone(out["exact_text_exists"])
        self.assertFalse(out["scan_complete"])
        self.assertEqual(out["availability"], "page_limit")
        self.assertEqual(out["pages_read"], 2)
        self.assertEqual(len(self.seen), 2)

    def test_repeated_or_unsafe_cursor_stops_before_extra_get(self):
        for cursor in ("", None, True, 1, "x" * 4097, "bad\nvalue", SECRET):
            with self.subTest(cursor_type=type(cursor).__name__):
                out = self.scan([{"comments": [], "has_more": True, "cursor": cursor}])
                self.assertIsNone(out["exact_text_exists"])
                self.assertEqual(out["availability"], "invalid_pagination")
                self.assertEqual(len(self.seen), 1)
                self.assertNotIn(SECRET, str(out))
        out = self.scan([
            {"comments": [], "has_more": True, "cursor": "cursor-one"},
            {"comments": [], "has_more": True, "cursor": "cursor-one"},
        ])
        self.assertIsNone(out["exact_text_exists"])
        self.assertEqual(out["availability"], "invalid_pagination")
        self.assertEqual(len(self.seen), 2)

    def test_missing_or_wrong_pagination_flag_is_unknown(self):
        for has_more in (None, "false", 0, 1):
            with self.subTest(has_more=has_more):
                out = self.scan([{"comments": [], "has_more": has_more}])
                self.assertIsNone(out["exact_text_exists"])
                self.assertEqual(out["availability"], "invalid_pagination")
                self.assertFalse(out["scan_complete"])

    def test_invalid_comment_shapes_do_not_become_absence(self):
        for comments in (None, {}, [None], [{}], [{"content": None}], [{"text": TEXT}],
                         [{"content": "another"}] * 201):
            with self.subTest(comments_type=type(comments).__name__):
                out = self.scan([{"comments": comments, "has_more": False}])
                self.assertIsNone(out["exact_text_exists"])
                self.assertEqual(out["availability"], "invalid")
                self.assertFalse(out["scan_complete"])

    def test_bad_responses_are_safe_and_never_retried(self):
        for page in (
            {"status_code": 8, "comments": [], "has_more": False},
            {"status_code": False, "comments": [], "has_more": False},
            httpx.Response(200, content=b""),
            httpx.Response(200, text="<html>" + SECRET),
            httpx.Response(500, json={"comments": [], "has_more": False}),
            httpx.Response(302, headers={"Location": "https://evil.example/" + SECRET}),
            httpx.ReadTimeout(SECRET),
        ):
            with self.subTest(page_type=type(page).__name__):
                out = self.scan([page])
                self.assertIsNone(out["exact_text_exists"])
                self.assertFalse(out["scan_complete"])
                self.assertEqual(len(self.seen), 1)
                self.assertEqual(self.seen[0].method, "GET")
                self.assertNotIn(SECRET, str(out))
                self.assertNotIn("evil.example", str(out))

    def test_invalid_inputs_and_hard_page_bound_do_not_request(self):
        for max_pages in (0, -1, actions.MAX_COMMENT_PREFLIGHT_PAGES + 1, True, 1.0, None):
            with self.subTest(max_pages=max_pages):
                out = self.scan([], max_pages=max_pages)
                self.assertIsNone(out["exact_text_exists"])
                self.assertEqual(self.seen, [])
        for credentials, track, text in (({**service(), "host": TASK_HOST}, TRACK, TEXT),
                                         ({}, TRACK, TEXT), (service(), "0", TEXT),
                                         (service(), TRACK, ""), (service(), TRACK, TEXT + SECRET)):
            out = self.scan([], credentials=credentials, track=track, text=text)
            self.assertIsNone(out["exact_text_exists"])
            self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
