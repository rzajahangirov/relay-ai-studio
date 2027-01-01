from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from relay_ai_studio import orchestrator as orch
from relay_ai_studio.processes import WorkerError
from relay_ai_studio.providers import Clients, Model, agy_quota, codex_quota
from relay_ai_studio.usage_cache import has_fresh_capacity, merge_probe, quota_view, refresh_due, routing_quotas


NOW = 1800000000
CONFIG = {"quota_cache_seconds": 300}


class Probe:
    def __init__(self):
        self.calls = []
        self.error = None

    def discover_codex(self, usage):
        self.calls.append(("codex", usage))
        if self.error:
            raise WorkerError(self.error)
        return [Model("codex", "gpt-6-luna", "low")], {"codex": {"5h": {"remaining": 75, "reset": NOW + 500}}}

    def discover_agy(self, usage):
        self.calls.append(("agy", usage))
        return [Model("agy", "gemini-helium-low", "low")], {
            "agy-gemini": {"weekly": {"remaining": 60, "reset": NOW + 1500}},
            "agy-claude": {"5h": {"remaining": 40, "reset": None}},
        }


class UsageTests(unittest.TestCase):
    def test_current_expired_reset_and_unavailable_windows(self):
        cache = {}
        merge_probe(cache, "codex", {"codex": {"5h": {"remaining": 65, "reset": NOW + 100}}}, now=NOW)
        view, groups = quota_view(cache, CONFIG, NOW + 1)
        self.assertEqual((view["codex"]["5h"]["used"], view["codex"]["5h"]["remaining"]), (35, 65))
        self.assertEqual(view["codex"]["5h"]["status"], "CURRENT")
        self.assertEqual(view["codex"]["weekly"]["status"], "UNAVAILABLE")
        self.assertEqual(groups["codex"]["status"], "CURRENT")
        self.assertTrue(groups["codex"]["last_updated"].endswith("+04:00"))
        self.assertTrue(view["codex"]["5h"]["reset"].endswith("+04:00"))
        self.assertEqual(quota_view(cache, CONFIG, NOW + 100)[0]["codex"]["5h"]["status"], "STALE")
        self.assertTrue(refresh_due(cache, "codex", 300, False, NOW + 100))

    def test_partial_refresh_does_not_retimestamp_other_providers(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(orch, "RUNTIME", Path(directory)), \
                patch.object(orch.time, "time", return_value=NOW) as clock:
            probe = Probe()
            first = orch.collect_catalog(CONFIG, probe, refresh=True, providers=("codex",))
            self.assertEqual(first["usage"]["codex"]["observed_at"], NOW)
            clock.return_value = NOW + 35
            second = orch.collect_catalog(CONFIG, probe, refresh=True, providers=("agy",))
            self.assertEqual(second["usage"]["codex"]["observed_at"], NOW)
            self.assertEqual(second["usage"]["agy-claude"]["observed_at"], NOW + 35)
            orch.collect_catalog(CONFIG, probe, refresh=True, providers=("agy",))
            self.assertEqual(probe.calls, [("codex", True), ("agy", True)])

    def test_rate_limit_preserves_last_good_sample_and_backs_off(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(orch, "RUNTIME", Path(directory)), \
                patch.object(orch.time, "time", return_value=NOW) as clock:
            probe = Probe()
            orch.collect_catalog(CONFIG, probe, refresh=True, providers=("codex",))
            probe.error = "429 Too Many Requests"
            clock.return_value = NOW + 20
            cache = orch.collect_catalog(CONFIG, probe, refresh=True, providers=("codex",))
            view, statuses = quota_view(cache, CONFIG)
            self.assertEqual(view["codex"]["5h"]["remaining"], 75)
            self.assertEqual(view["codex"]["5h"]["status"], "STALE")
            self.assertEqual(statuses["codex"]["error"], "rate_limited")
            self.assertEqual(routing_quotas(cache, CONFIG)["codex"], {})
            clock.return_value = NOW + 100
            orch.collect_catalog(CONFIG, probe, refresh=True, providers=("codex",))
            self.assertEqual(len(probe.calls), 2)
            clock.return_value = NOW + 150
            probe.error = None
            fresh = orch.collect_catalog(CONFIG, probe, refresh=True, providers=("codex",))
            self.assertEqual(quota_view(fresh, CONFIG)[0]["codex"]["5h"]["status"], "CURRENT")

    def test_legacy_single_timestamp_is_never_a_fresh_measurement(self):
        cache = {"fetched": NOW, "quotas": {"codex": {"5h": {"remaining": 91}}}}
        view, _ = quota_view(cache, CONFIG, NOW + 1)
        self.assertEqual(view["codex"]["5h"]["status"], "STALE")
        self.assertIsNone(view["codex"]["5h"]["last_updated"])
        self.assertEqual(view["agy-claude"]["weekly"]["status"], "UNAVAILABLE")

    def test_notification_retains_other_groups_and_other_windows(self):
        cache = {}
        merge_probe(cache, "agy", {"agy-gemini": {"5h": {"remaining": 80}}}, now=NOW)
        merge_probe(cache, "codex", {"codex": {"5h": {"remaining": 75}, "weekly": {"remaining": 50}}}, now=NOW)
        merge_probe(cache, "codex", {"codex": {"5h": {"remaining": 74}}}, now=NOW + 45, passive=True)
        self.assertEqual(cache["quotas"]["codex"]["5h"]["observed_at"], NOW + 45)
        self.assertEqual(cache["quotas"]["codex"]["weekly"]["observed_at"], NOW)
        self.assertEqual(cache["quotas"]["agy-gemini"]["5h"]["observed_at"], NOW)
        self.assertEqual(cache["usage"]["codex"]["attempted_at"], NOW)

    def test_quota_recovery_requires_new_windows_for_the_affected_group(self):
        with patch.object(orch.time, "time", return_value=NOW + 30):
            cache = {}
            good = {"5h": {"remaining": 90}, "weekly": {"remaining": 70}}
            merge_probe(cache, "codex", {"codex": good}, now=NOW)
            merge_probe(cache, "agy", {"agy-gemini": good}, now=NOW + 20)
            self.assertFalse(has_fresh_capacity(cache, CONFIG, "codex", NOW + 1))
            self.assertTrue(has_fresh_capacity(cache, CONFIG, "agy-gemini", NOW + 1))
            merge_probe(cache, "codex", {"codex": good}, now=NOW + 20)
            self.assertTrue(has_fresh_capacity(cache, CONFIG, "codex", NOW + 1))

    def test_official_payload_parser_does_not_invent_nonstandard_windows(self):
        payload = {"rateLimitsByLimitId": {
            "codex": {"primary": {"usedPercent": 31, "windowDurationMins": 300}},
            "other-meter": {"secondary": {"usedPercent": 12, "windowDurationMins": 60}},
        }}
        parsed = codex_quota(payload)["codex"]
        self.assertEqual(parsed["5h"]["remaining"], 69)
        self.assertEqual(parsed["other-meter:60m"]["remaining"], 88)
        self.assertNotIn("weekly", parsed)
        agy = agy_quota({"status": "SUCCESS", "command": {"data": {"groups": [
            {"name": "Claude and GPT models", "buckets": [{"window": "weekly", "remaining_fraction": 0}]},
            {"name": "Gemini Models", "buckets": [{"window": "5h", "remaining_fraction": 0.9}]},
        ]}}})
        self.assertEqual(agy["agy-claude"]["weekly"]["remaining"], 0)
        self.assertEqual(agy["agy-gemini"]["5h"]["remaining"], 90)
        self.assertNotIn("5h", agy["agy-claude"])

    def test_managed_clients_preserve_agy_and_codex_quotas_within_ttl_and_on_invalidation(self):
        class ManagedClients(Clients):
            def __init__(self, home):
                super().__init__({"codex": "C:/fake/codex.exe", "agy": "C:/fake/agy.exe"}, home)
                self.calls = []

            def discover_codex(self, usage):
                self.calls.append("codex")
                self.accounts["codex"] = {"fingerprint": "c" * 32, "observation": "obs-codex"}
                return [Model("codex", "gpt-6-luna", "low")], {
                    "codex": {"5h": {"remaining": 0, "reset": NOW + 900}, "weekly": {"remaining": 69, "reset": NOW + 9000}},
                }

            def discover_agy(self, usage):
                self.calls.append("agy")
                # Antigravity CLI 1.6.6 has no structured account ID (fingerprint=None)
                self.accounts["agy"] = {"fingerprint": None, "observation": "obs-agy"}
                return [
                    Model("agy", "gemini-helium-low", "low"),
                    Model("agy", "claude-sonnet-5-5-low", "low"),
                ], {
                    "agy-gemini": {"5h": {"remaining": 71.5, "reset": NOW + 900}, "weekly": {"remaining": 88.0, "reset": NOW + 9000}},
                    "agy-claude": {"5h": {"remaining": 85.0, "reset": NOW + 900}, "weekly": {"remaining": 92.5, "reset": NOW + 9000}},
                }

        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / "runtime"
            runtime.mkdir(parents=True)
            with patch.object(orch, "RUNTIME", runtime), \
                 patch.dict(orch.ACCOUNT_VIEWS, {}, clear=True), \
                 patch.object(orch.time, "time", return_value=NOW) as clock:
                client = ManagedClients(Path(directory))
                # 1. Routing catalog preserves BOTH codex (0% 5h) and agy (fingerprint=None, 71.5% / 85% 5h)
                routed = orch.collect_catalog(CONFIG, client, refresh=True)
                view, summary = quota_view(routed, CONFIG, now=NOW + 1)
                self.assertEqual(view["codex"]["5h"]["remaining"], 0)
                self.assertEqual(view["agy-gemini"]["5h"]["remaining"], 71.5)
                self.assertEqual(view["agy-gemini"]["5h"]["status"], "CURRENT")
                self.assertEqual(view["agy-claude"]["5h"]["remaining"], 85.0)
                self.assertEqual(view["agy-claude"]["5h"]["status"], "CURRENT")
                self.assertEqual(summary["agy-gemini"]["status"], "CURRENT")
                self.assertEqual(summary["agy-claude"]["status"], "CURRENT")
                # Codex identity is verified; Antigravity identity remains unverified (no fake ID)
                self.assertTrue(routed["accounts"]["codex"]["verified_in_process"])
                self.assertFalse(routed["accounts"]["agy"]["verified_in_process"])

                # 2. At t + 45s (> old 25s cutoff, < 300s TTL), cached display view stays CURRENT without re-probing
                clock.return_value = NOW + 45
                cached_display = orch.account_catalog(orch.read_catalog(), for_display=True, ttl=300)
                view_45, _ = quota_view(cached_display, CONFIG, now=NOW + 45)
                self.assertEqual(view_45["codex"]["weekly"]["status"], "CURRENT")
                self.assertEqual(view_45["agy-gemini"]["5h"]["status"], "CURRENT")
                self.assertEqual(view_45["agy-claude"]["weekly"]["status"], "CURRENT")
                orch.collect_catalog(CONFIG, client, refresh=False)
                self.assertEqual(client.calls, ["codex", "agy"])

                # 3. After TTL (t + 305s), display view transitions cleanly to STALE (not UNAVAILABLE)
                clock.return_value = NOW + 305
                stale_display = orch.account_catalog(orch.read_catalog(), for_display=True, ttl=300)
                view_305, _ = quota_view(stale_display, CONFIG, now=NOW + 305)
                self.assertEqual(view_305["agy-gemini"]["5h"]["status"], "STALE")
                self.assertEqual(view_305["agy-gemini"]["5h"]["remaining"], 71.5)

                # 4. Mid-turn account invalidation immediately withholds codex quotas while keeping agy intact
                clock.return_value = NOW + 50
                orch.invalidate_account("codex")
                invalidated = orch.account_catalog(orch.read_catalog(), for_display=True, ttl=300)
                view_inv, _ = quota_view(invalidated, CONFIG, now=NOW + 50)
                self.assertEqual(view_inv["codex"]["5h"]["status"], "UNAVAILABLE")
                self.assertEqual(view_inv["agy-gemini"]["5h"]["status"], "CURRENT")


if __name__ == "__main__":
    unittest.main()
