#!/usr/bin/env python3
"""List the Mobile Alerts gateways on the LAN and their settings.

Read-only: sends only "find" requests (UDP port 8003), never changes a
setting. Runs without Home Assistant (plain python3).

Usage:
    python3 scripts/discover_gateways.py               # broadcast on the LAN
    python3 scripts/discover_gateways.py --target 192.168.1.50
    python3 scripts/discover_gateways.py --id 0A1B2C3D4E01
    python3 scripts/discover_gateways.py --target 127.0.0.1 --port 18003  # mock

The output contains your gateway's ID (its MAC address) and network
settings: don't post it publicly.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_GATEWAY_MODULE = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "mobile_alerts"
    / "local"
    / "gateway.py"
)


def _load_gateway_module() -> ModuleType:
    """Load local/gateway.py by path, without the integration (no HA needed)."""
    spec = importlib.util.spec_from_file_location("ma_gateway", _GATEWAY_MODULE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gateway = _load_gateway_module()


def describe(config: gateway.GatewayConfig) -> str:
    """The settings of one gateway, as printed."""
    if config.use_dhcp:
        address = f"{config.ip_address} (DHCP)"
    else:
        address = (
            f"{config.ip_address} (fixed; netmask {config.netmask}, "
            f"router {config.router}, DNS {config.dns})"
        )
    lines = [
        f"Gateway {config.gateway_id} (serial {config.serial})",
        f"  Name:        {config.name}",
        f"  IP address:  {address}",
        f"  Data server: {config.server}",
        f"  Proxy:       {config.proxy}",
    ]
    if config.saved_proxy is not None:
        lines.append(
            f"  Saved original proxy (python-mobilealerts / ha_mobilealerts): "
            f"{config.saved_proxy}"
        )
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> int:
    if args.id:
        try:
            configs = [
                await gateway.async_get_config(
                    args.id,
                    target=args.target,
                    port=args.port,
                    bind_host=args.bind,
                    timeout=args.timeout,
                )
            ]
        except gateway.GatewayError as err:
            print(err)
            return 1
    else:
        configs = await gateway.async_discover(
            targets=[args.target],
            port=args.port,
            bind_host=args.bind,
            timeout=args.timeout,
        )
    if not configs:
        print(
            "No gateway answered. Is it on the same network, and does the "
            "firewall allow UDP port 8003?"
        )
        return 1
    print("\n\n".join(describe(config) for config in configs))
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """The command line options."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--target",
        default=gateway.BROADCAST,
        help="broadcast address or the gateway's IP (default: %(default)s)",
    )
    parser.add_argument("--id", help="ask only this gateway (12 hex digits)")
    parser.add_argument("--port", type=int, default=gateway.PORT)
    parser.add_argument("--bind", default="0.0.0.0", help="local address to send from")
    parser.add_argument("--timeout", type=float, default=3.0, help="seconds")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(_run(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
