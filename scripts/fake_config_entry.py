#!/usr/bin/env python3
"""Add a Mobile Alerts config entry that this integration can't use (manual tests).

    foreign  an entry without device ID, like a gateway entry of ha_mobilealerts
    newer    an entry of a newer version than this code reads (after a downgrade)

Both should raise a repair notice (Settings > Repairs). Delete the entry in
the UI afterwards; the notice disappears with it.

Stop Home Assistant first: it keeps the config entries in memory and would
overwrite the change.

Usage:
    python3 scripts/fake_config_entry.py [--config config] {foreign,newer}
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import secrets
import sys
import time
from pathlib import Path

DOMAIN = "mobile_alerts"
CONST = (
    Path(__file__).resolve().parent.parent / "custom_components" / DOMAIN / "const.py"
)
# One more than the entry version of the code in this working tree
NEWER_VERSION = (
    int(re.search(r"^CONFIG_ENTRY_VERSION = (\d+)", CONST.read_text(), re.MULTILINE)[1])
    + 1
)
KINDS = {
    "foreign": {
        "title": "Gateway 001D8C0E1234 (fake)",
        "unique_id": "001D8C0E1234",
        "version": 1,
    },
    "newer": {
        "title": f"Mobile Alerts (fake version {NEWER_VERSION})",
        "unique_id": "mobile_alerts_fake_newer",
        "version": NEWER_VERSION,
    },
}


def _ulid() -> str:
    """An entry id in Home Assistant's format (ULID)."""
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    return "".join(alphabet[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "config",
        help="Home Assistant config directory (default: ./config)",
    )
    args = parser.parse_args(argv)

    if (args.config / ".ha_run.lock").exists():
        print(
            "Error: Home Assistant is running (or wasn't stopped cleanly). "
            "Stop it first: bash scripts/stop-services.sh",
            file=sys.stderr,
        )
        return 2
    path = args.config / ".storage" / "core.config_entries"
    if not path.is_file():
        print(f"Error: {path} not found. Start Home Assistant once.", file=sys.stderr)
        return 2

    store = json.loads(path.read_text(encoding="utf-8"))
    entries = store["data"]["entries"]
    if not entries:
        print("Error: no config entries to copy the format from.", file=sys.stderr)
        return 2

    # Copy an existing entry, so every field this HA version expects is there
    entry = copy.deepcopy(entries[0])
    entry.update(
        entry_id=_ulid(),
        domain=DOMAIN,
        data={},
        options={},
        source="user",
        disabled_by=None,
        minor_version=1,
        **KINDS[args.kind],
    )
    for key, empty in (("subentries", []), ("discovery_keys", {})):
        if key in entry:
            entry[key] = empty
    entries.append(entry)
    path.write_text(json.dumps(store, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Added '{entry['title']}' ({entry['entry_id']}). Start Home Assistant.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
