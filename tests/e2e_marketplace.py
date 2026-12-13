"""Exercise native plugin installation in an isolated configuration, without inference."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tooling"))
import marketplace


def run(command, env, cwd):
    result = subprocess.run(
        [str(arg) for arg in command], env=env, cwd=cwd,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"Command failed ({result.returncode}): {' '.join(map(str, command))}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result.stdout.strip()


def installed(client, cli, marketplace_name, env, cwd):
    command = [cli, "plugin", "list", "--json"]
    if client == "codex":
        command += ["--marketplace", marketplace_name]
    value = json.loads(run(command, env, cwd))
    entries = value["installed"] if client == "codex" else value
    key = "pluginId" if client == "codex" else "id"
    return {entry[key]: entry for entry in entries}


def installed_root(client, plugin, marketplace_name, entry, state):
    if client == "claude":
        path = Path(entry["installPath"]).resolve()
    else:
        cache = state / "codex" / "plugins" / "cache" / marketplace_name / plugin["name"]
        manifests = list(cache.glob("*/.codex-plugin/plugin.json"))
        matches = [p for p in manifests if marketplace.read_json(p).get("version") == plugin["version"]]
        marketplace.require(len(matches) == 1, f"{plugin['name']}: expected one installed Codex payload")
        path = matches[0].parents[1].resolve()
    marketplace.require(path.is_dir() and path.is_relative_to(state.resolve()), "Installed payload is outside isolated state")
    return path


def verify_payload(client, plugin, path):
    # Compare actual skill files with the pinned source, not only CLI install records.
    if "skill_catalog" not in plugin:
        return
    source = plugin["source"]
    with marketplace.checkout(source, source["sha"]) as (upstream, sha):
        marketplace.require(sha == source["sha"], "Fetched SHA mismatch")
        catalog = marketplace.read_json(upstream / plugin["skill_catalog"])
        base = upstream / plugin[client].get("path", ".")
        expected = []
        for category in catalog["categories"]:
            for skill in category["skills"]:
                original = upstream / "skills" / category["id"] / skill["id"] / "SKILL.md"
                relative = original.relative_to(base)
                installed_file = marketplace.inside(path, relative)
                marketplace.require(installed_file.is_file(), f"Missing installed skill: {relative}")
                marketplace.require(installed_file.read_bytes() == original.read_bytes(), f"Installed skill differs from pin: {relative}")
                expected.append(relative)
        marketplace.require(bool(expected), "No skills verified")
        print(f"[OK] {plugin['name']}: {len(expected)} pinned skill files verified")


def smoke(client):
    cli = shutil.which(client)
    marketplace.require(cli is not None, f"Install {client} CLI before running E2E")
    catalog = marketplace.validate_catalog(marketplace.read_json(ROOT / "catalog.json"))
    marketplace.check_generated(ROOT, catalog)
    name = catalog["name"]
    plugins = [plugin for plugin in catalog["plugins"] if client in plugin]
    marketplace.require(bool(plugins), f"No plugins configured for {client}")
    with tempfile.TemporaryDirectory(prefix="marketplace-e2e-") as directory:
        state = Path(directory).resolve()
        home = state / "home"
        home.mkdir()
        work = state / "workspace"
        work.mkdir()
        for folder in ("codex", "claude", "config", "cache"):
            (state / folder).mkdir()
        env = os.environ.copy()
        for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CHATGPT_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK"):
            env.pop(key, None)
        env.update(
            HOME=str(home), USERPROFILE=str(home),
            CODEX_HOME=str(state / "codex"), CLAUDE_CONFIG_DIR=str(state / "claude"),
            XDG_CONFIG_HOME=str(state / "config"), XDG_CACHE_HOME=str(state / "cache"),
            GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL=os.devnull, CI="true",
            DISABLE_AUTOUPDATER="1", DISABLE_TELEMETRY="1",
        )
        print(run([cli, "--version"], env, work), flush=True)
        if client == "claude":
            print(run([cli, "plugin", "validate", ROOT / marketplace.OUTPUTS[client]], env, work))
        print(run([cli, "plugin", "marketplace", "add", ROOT], env, work))
        before = installed(client, cli, name, env, work)
        for plugin in plugins:
            selector = f"{plugin['name']}@{name}"
            marketplace.require(selector not in before, f"Unexpected preinstalled plugin: {selector}")
            add = "add" if client == "codex" else "install"
            remove = "remove" if client == "codex" else "uninstall"
            scope = [] if client == "codex" else ["--scope", "user"]
            print(run([cli, "plugin", add, selector, *scope], env, work))
            records = installed(client, cli, name, env, work)
            marketplace.require(selector in records, f"Plugin not listed after install: {selector}")
            entry = records[selector]
            marketplace.require(entry.get("enabled") is True, f"Plugin is not enabled: {selector}")
            marketplace.require(not entry.get("errors"), f"Plugin load errors: {entry.get('errors')}")
            if client == "claude":
                marketplace.require(entry.get("version") == plugin["version"], "Installed Claude version mismatch")
            path = installed_root(client, plugin, name, entry, state)
            verify_payload(client, plugin, path)
            print(f"[OK] Installed {selector}")
            print(run([cli, "plugin", remove, selector, *scope], env, work))
            marketplace.require(selector not in installed(client, cli, name, env, work), f"Plugin still installed: {selector}")
            print(f"[OK] Removed {selector}")
        print(run([cli, "plugin", "marketplace", "remove", name], env, work))
    print(f"[OK] Native {client} installation lifecycle passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=("codex", "claude"))
    args = parser.parse_args()
    try:
        smoke(args.client)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"[ERROR] {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
