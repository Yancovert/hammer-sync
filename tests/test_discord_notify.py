import unittest

from scripts import notify_discord


class TestDiscordNotify(unittest.TestCase):
    def test_with_components_url(self):
        u1 = notify_discord.with_components_url("https://discord.com/api/webhooks/123/abc")
        self.assertEqual(u1, "https://discord.com/api/webhooks/123/abc?with_components=true")
        u2 = notify_discord.with_components_url("https://discord.com/api/webhooks/123/abc?wait=true&with_components=false")
        self.assertIn("wait=true", u2)
        self.assertIn("with_components=true", u2)
        self.assertNotIn("with_components=false", u2)

    def test_push_pr_ci_release_use_components_v2(self):
        env = {
            "GITHUB_REPOSITORY": "ruthHS/hammer-porter",
            "GITHUB_SERVER_URL": "https://github.com",
            "GITHUB_SHA": "abcdef1234567",
            "GITHUB_REF": "refs/heads/development",
            "GITHUB_ACTOR": "Yancovert",
            "GITHUB_RUN_ID": "999",
        }
        push_payload = notify_discord.build_event_payload(
            "push",
            {
                "ref": "refs/heads/development",
                "pusher": {"name": "Yancovert"},
                "compare": "https://github.com/ruthHS/hammer-porter/compare/a...b",
                "commits": [{"id": "1234567890", "message": "feat: add live bridge"}],
            },
            env,
        )
        pr_payload = notify_discord.build_event_payload(
            "pull_request",
            {
                "action": "closed",
                "pull_request": {
                    "number": 1,
                    "merged": True,
                    "title": "Add live Wine bridge and FGD UI",
                    "head": {"ref": "development"},
                    "base": {"ref": "main"},
                    "user": {"login": "Yancovert"},
                    "html_url": "https://github.com/ruthHS/hammer-porter/pull/1",
                },
            },
            env,
        )
        ci_payload = notify_discord.build_event_payload("workflow_run", {}, env, kind="ci", status="success")
        rel_payload = notify_discord.build_event_payload(
            "release", {}, env, kind="release", tag="v0.7.0", version="0.7.0", zip_name="hammer_link-0.7.0.zip", release_notes="- Initial modular release"
        )

        for payload in (push_payload, pr_payload, ci_payload, rel_payload):
            self.assertEqual(payload["flags"], 32768)
            self.assertNotIn("embeds", payload)
            self.assertNotIn("content", payload)
            container = payload["components"][0]
            self.assertEqual(container["type"], 17)
            self.assertEqual(container["components"][0]["type"], 10)
            self.assertEqual(container["components"][1]["type"], 1)
            self.assertEqual(container["components"][1]["components"][0]["type"], 2)
            self.assertEqual(container["components"][1]["components"][0]["style"], 5)

        self.assertIn("PR #1 merged", pr_payload["components"][0]["components"][0]["content"])
        self.assertEqual(ci_payload["components"][0]["accent_color"], notify_discord.COLOR_GREEN)
        self.assertIn("hammer_link-0.7.0.zip", rel_payload["components"][0]["components"][0]["content"])


if __name__ == "__main__":
    unittest.main()
