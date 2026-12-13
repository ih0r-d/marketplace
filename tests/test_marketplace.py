import copy
import json
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from pathlib import Path

from tooling import marketplace as m


def fixture():
    return {"name": "example", "owner": "owner", "displayName": "Example", "description": "Example catalog", "plugins": [
        {"name": "alpha", "version": "1.0.0", "description": "Alpha", "category": "Productivity", "source": {"url": "https://example.com/alpha.git", "sha": "a" * 40}, "codex": {}, "claude": {"path": "skills", "skills": ["group/one"]}}
    ]}


class MarketplaceTests(unittest.TestCase):
    def test_multiple_sources_and_clients(self):
        catalog = fixture()
        second = copy.deepcopy(catalog["plugins"][0])
        second.update(name="beta", source={"url": "https://example.com/beta.git", "sha": "b" * 40})
        second.pop("claude")
        second["codex"] = {"path": "plugins/beta"}
        catalog["plugins"].append(second)
        result = m.render(catalog)
        codex, claude = (result[m.OUTPUTS[client]]["plugins"] for client in ("codex", "claude"))
        self.assertEqual(["alpha", "beta"], [p["name"] for p in codex])
        self.assertEqual(["alpha"], [p["name"] for p in claude])
        self.assertEqual("./plugins/beta", codex[1]["source"]["path"])
        self.assertEqual("./group/one", claude[0]["skills"][0])
        self.assertEqual("b" * 40, codex[1]["source"]["sha"])

    def test_invalid_configuration(self):
        for field, value in (("sha", "main"), ("url", "file:///tmp/source")):
            catalog = fixture()
            catalog["plugins"][0]["source"][field] = value
            with self.assertRaises(ValueError):
                m.render(catalog)
        catalog = fixture()
        catalog["plugins"][0]["claude"]["skills"] = ["../outside"]
        with self.assertRaises(ValueError):
            m.render(catalog)
        catalog = fixture()
        catalog["plugins"].append(copy.deepcopy(catalog["plugins"][0]))
        with self.assertRaises(ValueError):
            m.render(catalog)

    def test_sync_and_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = fixture()
            m.sync(root, catalog)
            m.check_generated(root, catalog)
            path = root / m.OUTPUTS["codex"]
            data = path.read_bytes()
            m.sync(root, catalog)
            self.assertEqual(data, path.read_bytes())
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Stale"):
                m.check_generated(root, catalog)

    def test_upstream_inventory_and_name(self):
        plugin = fixture()["plugins"][0]
        plugin["skill_catalog"] = "catalog.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / ".codex-plugin/plugin.json"
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({"name": "old-name", "version": "1.0.0", "skills": "./skills/"}))
            (root / "catalog.json").write_text(json.dumps({"version": "1.0.0", "categories": [{"id": "group", "skills": [{"id": "one"}]}]}))
            skill = root / "skills/group/one/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("# Skill")
            with self.assertRaisesRegex(ValueError, "manifest name"):
                m.check_checkout(plugin, root)
            manifest.write_text(json.dumps({"name": "alpha", "version": "1.0.0", "skills": "./skills/"}))
            m.check_checkout(plugin, root)
            skill.unlink()
            with self.assertRaisesRegex(ValueError, "inventory"):
                m.check_checkout(plugin, root)

    def test_sync_resolves_branch_and_refreshes_catalog(self):
        catalog = fixture()
        plugin = catalog["plugins"][0]
        plugin["source"]["ref"] = "refs/heads/main"
        plugin["skill_catalog"] = "catalog.json"
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as destination:
            root = Path(directory)
            manifest = root / ".codex-plugin/plugin.json"
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({"name": "alpha", "version": "2.0.0", "skills": "./skills/"}))
            (root / "catalog.json").write_text(json.dumps({"version": "2.0.0", "categories": [{"id": "group", "skills": [{"id": "two"}]}]}))
            skill = root / "skills/group/two/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text("# Skill")
            calls = []

            @contextmanager
            def checkout(source, revision):
                calls.append(revision)
                yield root, "c" * 40

            target = Path(destination)
            with patch.object(m, "checkout", checkout):
                m.sync_upstream(target, catalog)
                updated = m.read_json(target / "catalog.json")
                m.check_generated(target, updated)
                m.check_upstream(updated)
                snapshot = (target / "catalog.json").read_bytes()
                m.sync_upstream(target, updated)
                self.assertEqual(snapshot, (target / "catalog.json").read_bytes())
            self.assertEqual(["refs/heads/main", "c" * 40, "refs/heads/main"], calls)
            self.assertEqual("2.0.0", updated["plugins"][0]["version"])
            self.assertEqual(["group/two"], updated["plugins"][0]["claude"]["skills"])
            for path in m.OUTPUTS.values():
                source = m.read_json(target / path)["plugins"][0]["source"]
                self.assertNotIn("ref", source)
                self.assertEqual("c" * 40, source["sha"])
            self.assertEqual("a" * 40, plugin["source"]["sha"])

    def test_resolution_failure_does_not_write_files(self):
        catalog = fixture()
        catalog["plugins"][0]["source"]["ref"] = "refs/heads/main"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            m.sync(root, catalog)
            m.write_json(root / "catalog.json", catalog)
            paths = [root / name for name in (*m.OUTPUTS.values(), "catalog.json")]
            before = [path.read_bytes() for path in paths]
            with patch.object(m, "checkout", side_effect=ValueError("upstream failed")):
                with self.assertRaisesRegex(ValueError, "upstream failed"):
                    m.sync_upstream(root, catalog)
            self.assertEqual(before, [path.read_bytes() for path in paths])

    def test_new_plugin_can_resolve_without_manual_sha_or_version(self):
        catalog = fixture()
        plugin = catalog["plugins"][0]
        plugin["source"] = {"url": "https://example.com/alpha.git", "ref": "refs/tags/v2"}
        del plugin["version"]
        plugin.pop("claude")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = root / ".codex-plugin/plugin.json"
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({"name": "alpha", "version": "2.0.0"}))

            @contextmanager
            def checkout(source, revision):
                self.assertEqual("refs/tags/v2", revision)
                yield root, "d" * 40

            with patch.object(m, "checkout", checkout):
                result = m.resolve_catalog(catalog)
            self.assertEqual("2.0.0", result["plugins"][0]["version"])
            self.assertEqual("d" * 40, result["plugins"][0]["source"]["sha"])


if __name__ == "__main__":
    unittest.main()
