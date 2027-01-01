"""Tests for non-destructive legacy RzaAI -> RelayAIStudio migration and compatibility."""
import json
from pathlib import Path
import tempfile
import unittest

from relay_ai_studio.migration import migrate_jetbrains_acp_config, migrate_legacy_data


class MigrationTests(unittest.TestCase):
    def test_migrates_config_sessions_memory_attachments_and_projects_without_deleting_legacy(self):
        with tempfile.TemporaryDirectory(prefix="relay-mig-") as td:
            base = Path(td)
            legacy = base / "RzaAI"
            target = base / "RelayAIStudio"
            (legacy / "runtime" / "studio" / "sessions" / "proj1").mkdir(parents=True)
            (legacy / "runtime" / "studio" / "global").mkdir(parents=True)
            (legacy / "runtime" / "studio" / "attachments" / "s1").mkdir(parents=True)
            (legacy / "runtime" / "projects" / "proj1").mkdir(parents=True)

            (legacy / "config.json").write_text('{"weekly_reserve_percent": 20}\n', encoding="utf-8")
            (legacy / "runtime" / "studio" / "sessions" / "proj1" / "rza-1.json").write_text('{"id":"rza-1"}', encoding="utf-8")
            (legacy / "runtime" / "studio" / "global" / "memory.json").write_text('{"enabled":true}', encoding="utf-8")
            (legacy / "runtime" / "studio" / "attachments" / "s1" / "img.png").write_bytes(b"\x89PNG")
            (legacy / "runtime" / "projects" / "proj1" / "task.json").write_text('{"id":"t1"}', encoding="utf-8")
            (legacy / "runtime" / "projects" / "proj1" / "task.lock").write_text("", encoding="utf-8")
            (legacy / "runtime" / "catalog.json").write_text('{"cached":true}', encoding="utf-8")

            res = migrate_legacy_data(target, legacy)
            self.assertTrue(res["migrated"])
            self.assertEqual(json.loads((target / "config.json").read_text())["weekly_reserve_percent"], 20)
            self.assertTrue((target / "runtime" / "studio" / "sessions" / "proj1" / "rza-1.json").is_file())
            self.assertTrue((target / "runtime" / "studio" / "global" / "memory.json").is_file())
            self.assertTrue((target / "runtime" / "studio" / "attachments" / "s1" / "img.png").is_file())
            self.assertTrue((target / "runtime" / "projects" / "proj1" / "task.json").is_file())
            # Lock files and transient caches are skipped
            self.assertFalse((target / "runtime" / "projects" / "proj1" / "task.lock").exists())
            self.assertFalse((target / "runtime" / "catalog.json").exists())
            # Legacy files are completely preserved
            self.assertTrue((legacy / "config.json").is_file())

            # Second run is idempotent and does not overwrite newer target data
            (target / "config.json").write_text('{"weekly_reserve_percent": 25}\n', encoding="utf-8")
            res2 = migrate_legacy_data(target, legacy)
            self.assertFalse(res2["migrated"])
            self.assertEqual(res2["reason"], "already_migrated")
            self.assertEqual(json.loads((target / "config.json").read_text())["weekly_reserve_percent"], 25)

    def test_jetbrains_acp_migration_preserves_other_agents(self):
        with tempfile.TemporaryDirectory(prefix="relay-acp-mig-") as td:
            acp_file = Path(td) / "acp.json"
            acp_file.write_text(json.dumps({
                "agent_servers": {
                    "Existing Agent": {"type": "custom", "command": "/usr/bin/other", "args": ["acp"]}
                }
            }), encoding="utf-8")
            res = migrate_jetbrains_acp_config(acp_file, r"C:\Apps\RelayAIStudio\bin\relay-ai.exe")
            self.assertIn("Existing Agent", res["agents"])
            self.assertIn("Relay AI Studio", res["agents"])


if __name__ == "__main__":
    unittest.main()
