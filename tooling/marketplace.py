"""Generate and check Git-pinned native marketplaces from catalog.json."""
from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from contextlib import contextmanager
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = {"codex": ".agents/plugins/marketplace.json", "claude": ".claude-plugin/marketplace.json"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def fields(value, required, optional=()):
    require(isinstance(value, dict), "Expected an object")
    require(set(required) <= value.keys(), f"Missing fields: {sorted(set(required) - value.keys())}")
    require(value.keys() <= set(required) | set(optional), f"Unknown fields: {sorted(value.keys() - set(required) - set(optional))}")


def text(value):
    require(isinstance(value, str) and bool(value.strip()), "Expected nonempty text")
    return value


def identifier(value):
    require(bool(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", text(value))), f"Invalid identifier: {value}")


def relative(value):
    value = text(value)
    require(not value.startswith("/") and "\\" not in value and all(part not in ("", ".", "..") for part in value.split("/")), f"Unsafe relative path: {value}")
    return value


def validate_catalog(catalog, *, resolving=False):
    fields(catalog, ("name", "displayName", "owner", "description", "plugins"))
    identifier(catalog["name"])
    for key in ("displayName", "owner", "description"):
        text(catalog[key])
    plugins = catalog["plugins"]
    require(isinstance(plugins, list) and bool(plugins), "Expected at least one plugin")
    seen = set()
    for plugin in plugins:
        fields(plugin, ("name", "description", "category", "source"), ("version", "codex", "claude", "skill_catalog"))
        name = plugin["name"]
        identifier(name)
        require(name not in seen, f"Duplicate plugin: {name}")
        seen.add(name)
        for key in ("description", "category"):
            text(plugin[key])
        if "version" in plugin or not resolving:
            text(plugin.get("version"))
        source = plugin["source"]
        fields(source, ("url",), ("sha", "ref"))
        url = urlsplit(text(source["url"]))
        require(url.scheme == "https" and bool(url.hostname) and not any((url.username, url.password, url.query, url.fragment)), f"{name}: expected HTTPS Git URL without credentials")
        if "sha" in source or not resolving or "ref" not in source:
            require(bool(re.fullmatch(r"[0-9a-f]{40}", text(source.get("sha")))), f"{name}: expected full Git SHA")
        if "ref" in source:
            ref = text(source["ref"])
            require(ref.startswith(("refs/heads/", "refs/tags/")) and ref.rsplit("/", 1)[-1],
                    f"{name}: expected refs/heads/... or refs/tags/...")
            require(not any(char.isspace() or char in "~^:?*[\\" for char in ref)
                    and ".." not in ref and "@{" not in ref,
                    f"{name}: invalid Git ref")
        require(any(client in plugin for client in OUTPUTS), f"{name}: no clients configured")
        for client in OUTPUTS:
            if client not in plugin:
                continue
            config = plugin[client]
            fields(config, (), ("path",) if client == "codex" else ("path", "skills"))
            if "path" in config:
                relative(config["path"])
            if "skills" in config:
                paths = config["skills"]
                require(isinstance(paths, list) and bool(paths), f"{name}: expected skill paths")
                for path in paths:
                    relative(path)
                require(len(set(paths)) == len(paths), f"{name}: duplicate skill paths")
        if "skill_catalog" in plugin:
            relative(plugin["skill_catalog"])
    return catalog


def render(catalog):
    validate_catalog(catalog)
    codex = {"name": catalog["name"], "interface": {"displayName": catalog["displayName"]}, "plugins": []}
    claude = {"name": catalog["name"], "owner": {"name": catalog["owner"]}, "metadata": {"description": catalog["description"]}, "plugins": []}
    for plugin in catalog["plugins"]:
        for client, manifest in (("codex", codex), ("claude", claude)):
            if client not in plugin:
                continue
            config = plugin[client]
            source = {"source": "git-subdir" if "path" in config else "url",
                      "url": plugin["source"]["url"], "sha": plugin["source"]["sha"]}
            if "path" in config:
                source["path"] = ("./" if client == "codex" else "") + config["path"]
            entry = {"name": plugin["name"], "source": source, "category": plugin["category"]}
            if client == "codex":
                entry["policy"] = {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}
            else:
                entry.update(version=plugin["version"], description=plugin["description"])
                if "skills" in config:
                    entry.update(strict=False, skills=["./" + path for path in config["skills"]])
            manifest["plugins"].append(entry)
    return {OUTPUTS["codex"]: codex, OUTPUTS["claude"]: claude}


def encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def write_json(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = encoded(content)
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(data)
    try:
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def sync(root, catalog):
    for name, content in render(catalog).items():
        write_json(root / name, content)


def check_generated(root, catalog):
    for name, content in render(catalog).items():
        path = root / name
        require(path.is_file() and path.read_bytes() == encoded(content), f"Stale or missing {name}; run just sync")


def inside(root, path):
    target = root / path
    require(target.resolve().is_relative_to(root.resolve()), f"Path escapes upstream: {path}")
    return target


def check_checkout(plugin, root):
    name, version = plugin["name"], plugin["version"]
    expected = None
    if "skill_catalog" in plugin:
        source = read_json(inside(root, plugin["skill_catalog"]))
        require(source.get("version") == version, f"{name}: upstream catalog version mismatch")
        paths = [f"skills/{category['id']}/{skill['id']}" for category in source["categories"] for skill in category["skills"]]
        require(bool(paths) and len(paths) == len(set(paths)), f"{name}: invalid upstream skill inventory")
        expected = set(paths)
        actual = {file.parent.relative_to(root).as_posix() for file in (root / "skills").rglob("SKILL.md") if file.is_file()}
        require(actual == expected, f"{name}: upstream skill inventory differs from catalog")
        for path in paths:
            require(inside(root, relative(path) + "/SKILL.md").is_file(), f"{name}: missing {path}/SKILL.md")
    for client in OUTPUTS:
        if client not in plugin:
            continue
        config = plugin[client]
        base = inside(root, config.get("path", "."))
        require(base.is_dir(), f"{name}: missing {client} plugin directory")
        manifest = base / (".codex-plugin/plugin.json" if client == "codex" else ".claude-plugin/plugin.json")
        if client == "codex" or "skills" not in config:
            require(manifest.is_file(), f"{name}: missing {client} plugin manifest")
            value = read_json(manifest)
            require(value.get("name") == name, f"{name}: upstream {client} manifest name is {value.get('name')!r}; update upstream and pin a new SHA")
            require(value.get("version") == version, f"{name}: upstream {client} manifest version mismatch")
            if client == "codex" and expected is not None:
                require(value.get("skills") == "./skills/", f"{name}: unexpected Codex skills root")
        else:
            require(not manifest.exists(), f"{name}: Claude entry skills conflict with an upstream manifest")
            selected = set()
            for path in config["skills"]:
                directory = inside(base, path)
                require((directory / "SKILL.md").is_file(), f"{name}: missing Claude skill {path}/SKILL.md")
                selected.add(directory.relative_to(root).as_posix())
            if expected is not None:
                require(selected == expected, f"{name}: Claude skill paths differ from upstream catalog")


def git(*args):
    return subprocess.run(["git", *args], check=True, text=True, capture_output=True, timeout=120).stdout.strip()


@contextmanager
def checkout(source, revision):
    with tempfile.TemporaryDirectory(prefix="marketplace-") as directory:
        git("init", "-q", directory)
        if revision.startswith("refs/"):
            git("check-ref-format", revision)
        git("-C", directory, "fetch", "--quiet", "--depth=1", "--", source["url"], revision)
        git("-C", directory, "checkout", "--quiet", "--detach", "FETCH_HEAD")
        yield Path(directory), git("-C", directory, "rev-parse", "HEAD")


def refresh_plugin(plugin, root):
    # The upstream catalog, when configured, owns the toolkit version and inventory.
    if "skill_catalog" in plugin:
        upstream = read_json(inside(root, plugin["skill_catalog"]))
        plugin["version"] = text(upstream["version"])
        if "claude" in plugin:
            config = plugin["claude"]
            base = inside(root, config.get("path", "."))
            if "skills" in config or not (base / ".claude-plugin/plugin.json").is_file():
                paths = [inside(root, f"skills/{relative(category['id'])}/{relative(skill['id'])}")
                         for category in upstream["categories"] for skill in category["skills"]]
                config["skills"] = [relative(path.relative_to(base).as_posix()) for path in paths]
    else:
        versions = set()
        for client in OUTPUTS:
            if client not in plugin:
                continue
            config = plugin[client]
            base = inside(root, config.get("path", "."))
            path = base / (".codex-plugin/plugin.json" if client == "codex" else ".claude-plugin/plugin.json")
            if path.is_file():
                versions.add(text(read_json(path).get("version")))
        require(len(versions) <= 1, f"{plugin['name']}: upstream client versions differ")
        if versions:
            plugin["version"] = versions.pop()
    require("version" in plugin, f"{plugin['name']}: no upstream version; configure version explicitly")
    check_checkout(plugin, root)


def resolve_catalog(catalog):
    result = copy.deepcopy(validate_catalog(catalog, resolving=True))
    for plugin in result["plugins"]:
        source = plugin["source"]
        revision = source.get("ref", source.get("sha"))
        with checkout(source, revision) as (root, sha):
            if "ref" not in source:
                require(sha == source["sha"], "Fetched SHA mismatch")
            refresh_plugin(plugin, root)
            source["sha"] = sha
    return validate_catalog(result)


def sync_upstream(root, catalog):
    # Resolve and validate every upstream before changing any repository files.
    updated = resolve_catalog(catalog)
    render(updated)
    sync(root, updated)
    write_json(root / "catalog.json", updated)
    return updated


def check_upstream(catalog):
    for plugin in catalog["plugins"]:
        source = plugin["source"]
        with checkout(source, source["sha"]) as (root, sha):
            require(sha == source["sha"], "Fetched SHA mismatch")
            check_checkout(plugin, root)


def plugin_summary(plugin):
    return f"{plugin['name']} v{plugin['version']} ({plugin['source']['sha'][:12]})"


def ok(message):
    print(f"[OK] {message}", flush=True)


def run_tests(root):
    result = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
        cwd=root, check=True, text=True, capture_output=True,
    )
    report = result.stdout + "\n" + result.stderr
    count = re.search(r"^Ran (\d+) tests? in ", report, re.MULTILINE)
    require(count is not None and int(count.group(1)) > 0, "No unit tests were discovered")
    ok(f"Unit tests ({count.group(1)} tests)")


def report_error(error):
    print(f"[ERROR] {error}", file=sys.stderr)
    for detail in (getattr(error, "stdout", None), getattr(error, "stderr", None)):
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        if detail and detail.strip():
            print(detail.rstrip(), file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("sync", "check"))
    args = parser.parse_args()
    print(f"Marketplace | {args.command.capitalize()}\n", flush=True)
    try:
        catalog = read_json(ROOT / "catalog.json")
        if args.command == "sync":
            updated = sync_upstream(ROOT, catalog)
            for plugin in updated["plugins"]:
                ok(plugin_summary(plugin))
            ok("Catalog synchronized")
            ok("Codex manifest")
            ok("Claude Code manifest")
            print("\nSynchronization completed. Run just check before committing.")
        else:
            validate_catalog(catalog)
            ok("Catalog validation")
            check_generated(ROOT, catalog)
            ok("Generated manifests")
            run_tests(ROOT)
            check_upstream(catalog)
            for plugin in catalog["plugins"]:
                ok(f"Upstream {plugin_summary(plugin)}")
            print("\nAll checks passed.")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        report_error(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
