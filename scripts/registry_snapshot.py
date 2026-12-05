#!/usr/bin/env python3
"""Snapshot and compare what Home Assistant stores about Mobile Alerts.

Reads <config>/.storage (config entries, entity registry, device registry) and
writes every Mobile Alerts config entry, device and entity as JSON. Comparing
a snapshot taken before an upgrade with one taken after shows exactly what
the upgrade changed: entity IDs, devices, areas, names, disabled/hidden state,
units, config entries.

Stop Home Assistant before taking a snapshot: it saves the registries with a
delay, so a running instance may not have written its latest changes yet.

Usage:
    python3 scripts/registry_snapshot.py [--config config] [-o before.json]
    python3 scripts/registry_snapshot.py --compare before.json after.json

The compare exits with 0 when nothing changed and 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DOMAIN = "mobile_alerts"

ENTRY_FIELDS = (
    "title",
    "version",
    "minor_version",
    "unique_id",
    "source",
    "disabled_by",
    "data",
    "options",
)
SUBENTRY_FIELDS = ("subentry_type", "title", "unique_id", "data")
ENTITY_FIELDS = (
    "id",
    "entity_id",
    "config_entry_id",
    "config_subentry_id",
    "device_id",
    "area_id",
    "name",
    "icon",
    "disabled_by",
    "hidden_by",
    "labels",
    "aliases",
    "categories",
    "unit_of_measurement",
    "has_entity_name",
    "original_name",
    "translation_key",
    "original_device_class",
)
DEVICE_FIELDS = (
    "id",
    "name",
    "name_by_user",
    "area_id",
    "disabled_by",
    "labels",
    "manufacturer",
    "model",
    "serial_number",
    "via_device_id",
)
SECTIONS = ("config_entries", "devices", "entities")


def _load_store(storage: Path, key: str) -> dict[str, Any]:
    path = storage / key
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("data", {})


def _normalize(value: Any) -> Any:
    """Make lists order-independent where HA treats them as sets."""
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return sorted(value)
    return value


def _pick(item: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: _normalize(item.get(field)) for field in fields}


def _entity_key(entity: dict[str, Any]) -> str:
    """Key by domain and unique_id: a domain change is a different entity."""
    return f"{entity['entity_id'].split('.', 1)[0]}/{entity['unique_id']}"


def _device_config_entries(device: dict[str, Any]) -> dict[str, list]:
    """Config entry fields in one shape for every HA version.

    Before HA 2026.8 a device lists several config entries; since then it
    stores exactly one (config_entry_id / config_subentry_id).
    """
    if "config_entry_id" in device:
        entry_id = device["config_entry_id"]
        return {
            "config_entries": [entry_id],
            "config_entries_subentries": {entry_id: [device.get("config_subentry_id")]},
        }
    subentries = device.get("config_entries_subentries") or {}
    return {
        "config_entries": sorted(device.get("config_entries") or []),
        "config_entries_subentries": {
            entry_id: sorted(ids, key=str) for entry_id, ids in subentries.items()
        },
    }


def _device_key(device: dict[str, Any]) -> str:
    identifiers = sorted(f"{domain}:{value}" for domain, value in device["identifiers"])
    return ",".join(identifiers) or f"id:{device['id']}"


def take_snapshot(config_dir: Path) -> dict[str, Any]:
    """Return the Mobile Alerts part of the registries in config_dir."""
    storage = config_dir / ".storage"
    if not storage.is_dir():
        raise FileNotFoundError(f"{storage} not found")

    entries = [
        entry
        for entry in _load_store(storage, "core.config_entries").get("entries", [])
        if entry.get("domain") == DOMAIN
    ]
    entry_ids = {entry["entry_id"] for entry in entries}

    config_entries = {}
    for entry in entries:
        item = _pick(entry, ENTRY_FIELDS)
        item["subentries"] = {
            sub["subentry_id"]: _pick(sub, SUBENTRY_FIELDS)
            for sub in entry.get("subentries", [])
        }
        config_entries[entry["entry_id"]] = item

    device_store = _load_store(storage, "core.device_registry")
    devices = {}
    for device in device_store.get("devices", []):
        device_entries = _device_config_entries(device)
        ours = any(domain == DOMAIN for domain, _ in device.get("identifiers", []))
        if ours or entry_ids.intersection(device_entries["config_entries"]):
            devices[_device_key(device)] = _pick(device, DEVICE_FIELDS) | device_entries

    entity_store = _load_store(storage, "core.entity_registry")
    entities = {}
    for entity in entity_store.get("entities", []):
        if entity.get("platform") != DOMAIN:
            continue
        item = _pick(entity, ENTITY_FIELDS)
        item["state_class"] = (entity.get("capabilities") or {}).get("state_class")
        entities[_entity_key(entity)] = item

    deleted = sorted(
        _entity_key(entity)
        for entity in entity_store.get("deleted_entities", [])
        if entity.get("platform") == DOMAIN
    )

    version_file = config_dir / ".HA_VERSION"
    return {
        "ha_version": version_file.read_text().strip()
        if version_file.is_file()
        else None,
        "config_entries": config_entries,
        "devices": devices,
        "entities": entities,
        "deleted_entities": deleted,
    }


def _label(section: str, key: str, item: dict[str, Any]) -> str:
    if section == "entities":
        return f"{key} ({item.get('entity_id')})"
    if section == "config_entries":
        return f"{key} ({item.get('title')})"
    return key


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """Return one line per difference between two snapshots."""
    lines = []
    for section in SECTIONS:
        old, new = before.get(section, {}), after.get(section, {})
        for key in sorted(old.keys() - new.keys()):
            lines.append(f"{section}: - removed {_label(section, key, old[key])}")
        for key in sorted(new.keys() - old.keys()):
            lines.append(f"{section}: + added   {_label(section, key, new[key])}")
        for key in sorted(old.keys() & new.keys()):
            for field in sorted(old[key].keys() | new[key].keys()):
                was, now = old[key].get(field), new[key].get(field)
                if was != now:
                    label = _label(section, key, new[key])
                    lines.append(f"{section}: ~ {label} {field}: {was!r} -> {now!r}")

    newly_deleted = sorted(
        set(after.get("deleted_entities", [])) - set(before.get("deleted_entities", []))
    )
    lines.extend(
        f"deleted_entities: + {key} (HA keeps it as deleted)" for key in newly_deleted
    )
    return lines


def main(argv: list[str] | None = None) -> int:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "config",
        help="Home Assistant config directory (default: ./config)",
    )
    parser.add_argument("-o", "--output", type=Path, help="write to file, not stdout")
    parser.add_argument(
        "--compare",
        nargs=2,
        type=Path,
        metavar=("BEFORE", "AFTER"),
        help="compare two snapshot files",
    )
    args = parser.parse_args(argv)

    if args.compare:
        before, after = (json.loads(path.read_text()) for path in args.compare)
        print(f"before: HA {before.get('ha_version')}, {_counts(before)}")
        print(f"after:  HA {after.get('ha_version')}, {_counts(after)}")
        differences = compare(before, after)
        print("\n".join(differences) if differences else "No differences.")
        return 1 if differences else 0

    if (args.config / ".ha_run.lock").exists():
        print(
            "Warning: Home Assistant is running or was not stopped cleanly. "
            "Stop it first (scripts/stop-services.sh), otherwise the latest "
            "changes may be missing.",
            file=sys.stderr,
        )
    try:
        snapshot = take_snapshot(args.config)
    except FileNotFoundError as err:
        print(f"Error: {err}. Use --config <HA config directory>.", file=sys.stderr)
        return 2
    text = json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"Wrote {args.output}: {_counts(snapshot)}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def _counts(snapshot: dict[str, Any]) -> str:
    return ", ".join(
        f"{len(snapshot.get(section, {}))} {section.replace('_', ' ')}"
        for section in SECTIONS
    )


if __name__ == "__main__":
    sys.exit(main())
