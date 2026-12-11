import unittest
from unittest.mock import Mock, patch

import main as monitor


class TwitterMonitorTests(unittest.TestCase):
    def test_pagination_ignores_old_pins_and_uses_numeric_author_id(self):
        def post(post_id, author="55"):
            return {"id": str(post_id), "author": {"id": author},
                    "media": {"all": [{"type": "photo"}]}}

        session = Mock()
        first = Mock(status_code=200)
        first.json.return_value = {"code": 200, "results": [post(5), post(22), post(21)],
                                   "cursor": {"bottom": "next"}}
        second = Mock(status_code=200)
        second.json.return_value = {"code": 200, "results": [post(21), post(20), post(10)]}
        session.get.side_effect = [first, second]
        posts = monitor.fetch_media(session, "55", 10)
        self.assertEqual([int(p["id"]) for p in posts], [20, 21, 22])
        self.assertIn("/profile/id:55/media", session.get.call_args.args[0])

    def test_delivery_failure_keeps_failed_route_pending(self):
        posts = [{"id": "20", "author": {"id": "55"}, "media": {"all": [{"type": "photo"}]}}]
        routes = [("a", "one", "any"), ("b", "two", "any")]
        state = {"artist": "10"}
        with patch.object(monitor, "send_post", side_effect=[("111","222"), RuntimeError("HTTP 403")]), \
             patch.object(monitor, "save_state"):
            with self.assertRaises(RuntimeError):
                monitor.deliver("artist", routes, posts, state)
        with patch.object(monitor, "send_post", return_value=("333","444")) as send, \
             patch.object(monitor, "save_state"):
            monitor.deliver("artist", routes, posts, state)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[0], "two")
        self.assertEqual(state["artist"], "20")

    def test_missing_or_empty_source_cannot_report_success(self):
        session = Mock()
        response = Mock(status_code=404)
        response.json.return_value = {"code":404, "results":[]}
        session.get.return_value = response
        with self.assertRaises(RuntimeError):
            monitor.fetch_media(session, "55", 10)

    def test_preserves_media_and_author_filters(self):
        post = {"id":"20", "author":{"id":"55"}, "media":{"all":[{"type":"photo"}]}}
        self.assertTrue(monitor.matches_media(post, "any"))
        self.assertFalse(monitor.matches_media(post, "video"))
        self.assertFalse(monitor.matches_media({**post, "reposted_by":{"id":"55"}}, "any"))
        self.assertFalse(monitor.matches_media({**post, "replying_to":{"screen_name":"other"}}, "any"))

    def test_discord_requires_confirmation_of_the_same_link(self):
        response = Mock(status_code=200)
        response.json.return_value = {"id": "123", "channel_id": "456", "content": "wrong"}
        with patch.object(monitor.requests, "post", return_value=response) as send:
            with self.assertRaises(RuntimeError):
                monitor.send_post("https://example.invalid", "expected")
            self.assertEqual(send.call_args.kwargs["params"], {"wait": "true"})

    def test_complete_source_outage_returns_failure(self):
        channel = {"name": "art", "webhook_env": "TEST_HOOK", "accounts": ["artist"]}
        with patch.object(monitor, "CHANNELS", [channel]), \
             patch.dict(monitor.os.environ, {"TEST_HOOK": "https://example.invalid"}), \
             patch.object(monitor, "load_state", return_value={"artist": "10"}), \
             patch.object(monitor, "fetch_media", side_effect=RuntimeError("HTTP 500")), \
             patch.object(monitor.time, "sleep"):
            self.assertEqual(monitor.main(), 1)
