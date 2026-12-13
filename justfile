set quiet

# Show available commands.
[private]
default:
    just --list

# Refresh upstream pins and regenerate native manifests.
sync:
    python3 -B tooling/marketplace.py sync

# Run tests and verify pinned sources without modifying files.
check:
    python3 -B tooling/marketplace.py check
