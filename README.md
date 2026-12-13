# ih0r-d Marketplace

![Made in Ukraine](https://img.shields.io/badge/Made%20in-Ukraine-FFD700?labelColor=0057B7)

A personal Git-pinned plugin registry for Codex and Claude Code.
The first plugin is [skills](https://github.com/ih0r-d/skills).

## Status

Under development. Public distribution is not approved. Native installation and skill discovery require verification; Claude Code support is experimental.

## Development

Requires Git, Python 3.10+ and [just](https://just.systems/).

```sh
just sync
just check
```

Edit `catalog.json` to add a plugin or choose its upstream `source.ref` (for example, `refs/heads/main` or `refs/tags/v0.4.0`). `just sync` resolves the reference to an exact Git commit, refreshes version and catalog-backed skill paths, and regenerates both native manifests. Commit the catalog and generated files together. Sources without a `ref` remain pinned to their explicit SHA. Do not edit generated manifests directly.

`just sync` fetches and validates all upstream sources before writing changes. `just check` checks generated files, runs offline unit tests and fetches only the recorded Git pins to check names, versions and declared paths. It never advances the pins or changes repository files. CI invokes the same Python check entrypoint. No local upstream checkout is required.

For plugins with a `skill_catalog`, the check also compares the upstream catalog with the `SKILL.md` inventory and the explicit Claude skill paths. These checks do not prove client discovery or execution.

## Local installation smoke test

After the checks pass, register the local marketplace with Codex:

```sh
codex plugin marketplace add .
```

Select `skills@ih0r-d` in the Plugins Directory. Start a new session and verify the skill inventory and invocation.

Claude Code (experimental):

```sh
claude plugin marketplace add .
claude plugin install skills@ih0r-d
```

The Claude entry points at the upstream skills subtree; roles and workflows are not installed by that entry.
