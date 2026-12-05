#!/usr/bin/env python3
"""Turn gateway uploads captured in a Home Assistant log into test data.

With debug logging on, Mobile Alerts logs every upload of a gateway set up
in Home Assistant as one line of JSON (logger
``custom_components.mobile_alerts.capture``). This script reads such a log
and writes the uploads as JSON lines with invented IDs:

- the gateway's ID, also in its HTTP_IDENTIFY header and boot-up message
- each sensor's ID in the 64-byte sensor messages; the first byte (the
  sensor type) stays, and the checksum is fixed (a wrong one stays wrong)

Values, times, headers and the data server's answers are kept. IP addresses
aren't part of the capture lines.

The cloud's readings in the same log (debug lines "Device <ID>:
measurement=..." of the cloud polls) follow, as {"cloud_device": <invented
ID>, "measurement": {...}}, each once: only sensors the gateway heard, with
the same invented IDs. Tests compare them with the decoded messages.

At the end, the output is checked for the real IDs; if one is left, nothing
is written.

Share only the output, never the log: the log holds the real IDs.

Usage:
    python3 scripts/anonymise_capture.py config/home-assistant.log > capture.jsonl

Needs only Python 3, no Home Assistant.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import Counter
from collections.abc import Iterable
from typing import Any

CAPTURE_LINE = re.compile(r"\[custom_components\.mobile_alerts\.capture\] Upload (.*)$")
CLOUD_LINE = re.compile(
    r"\[custom_components\.mobile_alerts\.api\] Device ([0-9A-Fa-f]{12}): "
    r"measurement=(.*)$"
)
IDENTIFY_HEADER = "HTTP_IDENTIFY"
CODE_SENSORS = "C0"
BLOCK_SIZE = 64
ID_OFFSET = 6
ID_SIZE = 6
CHECKSUM_OFFSET = 63


class Anonymiser:
    """Gives every real ID an invented one, the same each time it shows up."""

    def __init__(self) -> None:
        self.gateways: dict[str, str] = {}
        self.sensors: dict[str, str] = {}

    def gateway(self, real: str) -> str:
        real = real.upper()
        if real not in self.gateways:
            self.gateways[real] = f"00CAFE{len(self.gateways) + 1:06X}"
        return self.gateways[real]

    def sensor(self, real: str) -> str:
        real = real.upper()
        if real not in self.sensors:
            # The first byte is the sensor type: it decides the layout
            self.sensors[real] = f"{real[:2]}CAFE{len(self.sensors) + 1:06X}"
        return self.sensors[real]

    def upload(self, capture: dict[str, Any]) -> dict[str, Any]:
        """One capture line, anonymised.

        Raises:
            ValueError: a field is missing or not as expected
        """
        try:
            real_gateway = str(capture["gateway"]).upper()
            code = str(capture["code"]).upper()
            body = bytes.fromhex(capture["body"])
            headers = dict(capture["headers"])
            result = {
                "code": code,
                "status": int(capture["status"]),
                "reply": str(capture["reply"]),
                "answered_by": str(capture["answered_by"]),
            }
        except (KeyError, TypeError) as err:
            raise ValueError(f"not a capture line ({err!r})") from err
        if not re.fullmatch(r"[0-9A-F]{12}", real_gateway):
            raise ValueError("gateway ID isn't 12 hex digits")
        gateway = self.gateway(real_gateway)
        if code == CODE_SENSORS:
            body = self._sensor_messages(body)
        else:
            body = body.replace(bytes.fromhex(real_gateway), bytes.fromhex(gateway))
        return {
            "gateway": gateway,
            **result,
            "headers": {
                name: self._header(name, str(value), real_gateway, gateway)
                for name, value in headers.items()
            },
            "body": body.hex().upper(),
        }

    def _sensor_messages(self, body: bytes) -> bytes:
        if len(body) % BLOCK_SIZE:
            raise ValueError(
                f"{len(body)} bytes of sensor messages: not 64-byte blocks"
            )
        result = bytearray()
        for start in range(0, len(body), BLOCK_SIZE):
            block = bytearray(body[start : start + BLOCK_SIZE])
            before = sum(block[:CHECKSUM_OFFSET])
            real = block[ID_OFFSET : ID_OFFSET + ID_SIZE].hex()
            block[ID_OFFSET : ID_OFFSET + ID_SIZE] = bytes.fromhex(self.sensor(real))
            change = sum(block[:CHECKSUM_OFFSET]) - before
            # Lower 7 bits: a right checksum stays right, a wrong one wrong
            checksum = block[CHECKSUM_OFFSET]
            block[CHECKSUM_OFFSET] = (checksum & 0x80) | ((checksum + change) & 0x7F)
            result += block
        return bytes(result)

    @staticmethod
    def _header(name: str, value: str, real: str, invented: str) -> str:
        if name.upper() == IDENTIFY_HEADER:
            parts = value.split(":")
            if len(parts) == 3:
                # <serial: 80 + the ID's last 6 digits>:<ID>:<code>
                return f"80{invented[6:]}:{invented}:{parts[2]}"
        return re.sub(real, invented, value, flags=re.IGNORECASE)

    def real_ids_in(self, text: str) -> int:
        """How many real IDs (or gateway serials) the text still holds."""
        text = text.upper()
        found = [real for real in [*self.gateways, *self.sensors] if real in text]
        found += [real for real in self.gateways if f"80{real[6:]}" in text]
        return len(found)


def anonymise(lines: Iterable[str]) -> tuple[list[dict[str, Any]], Anonymiser, int]:
    """The anonymised uploads of a log, and how many capture lines were skipped."""
    anonymiser = Anonymiser()
    uploads = []
    skipped = 0
    for line in lines:
        match = CAPTURE_LINE.search(line)
        if match is None:
            continue
        try:
            uploads.append(anonymiser.upload(json.loads(match.group(1))))
        except ValueError as err:  # also bad JSON
            skipped += 1
            print(f"Skipped a capture line: {err}", file=sys.stderr)
    return uploads, anonymiser, skipped


def cloud_readings(
    lines: Iterable[str], anonymiser: Anonymiser
) -> tuple[list[dict[str, Any]], int]:
    """The cloud's readings of sensors the gateway heard, each once.

    Run after anonymise(): the sensors keep their invented IDs. Returns the
    readings and how many sensors' readings were left out (not heard).
    """
    readings = []
    seen = set()
    left_out = set()
    for line in lines:
        match = CLOUD_LINE.search(line)
        if match is None:
            continue
        real = match.group(1).upper()
        if real not in anonymiser.sensors:
            left_out.add(real)
            continue
        try:
            measurement = ast.literal_eval(match.group(2).strip())
        except (ValueError, SyntaxError):
            print("Skipped a cloud reading that can't be read", file=sys.stderr)
            continue
        if not isinstance(measurement, dict):
            continue
        key = (real, json.dumps(measurement, sort_keys=True))
        if key not in seen:
            seen.add(key)
            readings.append(
                {"cloud_device": anonymiser.sensors[real], "measurement": measurement}
            )
    return readings, len(left_out)


def summary(uploads: list[dict[str, Any]], anonymiser: Anonymiser) -> str:
    """What the output holds, without any ID."""
    codes = Counter(upload["code"] for upload in uploads)
    answers = Counter((upload["answered_by"], upload["status"]) for upload in uploads)
    types = sorted({real[:2] for real in anonymiser.sensors})
    by_code = ", ".join(f"{code} {n}" for code, n in sorted(codes.items()))
    by_answer = ", ".join(
        f"{by} HTTP {status} x{n}" for (by, status), n in answers.items()
    )
    gateways = len(anonymiser.gateways)
    return "\n".join(
        [
            f"{len(uploads)} uploads from {gateways} gateway(s), by code: {by_code}",
            f"{len(anonymiser.sensors)} sensors, types: {', '.join(types) or '-'}",
            f"Answers: {by_answer}",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Turn gateway uploads captured in a Home Assistant log into "
        "test data with invented IDs."
    )
    parser.add_argument("log", help="Home Assistant log (debug logging on)")
    parser.add_argument(
        "-o", "--output", help="write to this file instead of standard output"
    )
    args = parser.parse_args(argv)
    with open(args.log, encoding="utf-8", errors="replace") as file:
        lines = file.readlines()
    uploads, anonymiser, skipped = anonymise(lines)
    readings, left_out = cloud_readings(lines, anonymiser)
    if not uploads:
        print(
            "No captured uploads in this log. Turn on debug logging for Mobile "
            "Alerts and wait for the gateway's next upload.",
            file=sys.stderr,
        )
        return 1
    text = "".join(json.dumps(record) + "\n" for record in uploads + readings)
    if leaks := anonymiser.real_ids_in(text):
        print(
            f"{leaks} real ID(s) would still be in the output (in data this "
            "script doesn't know): nothing written.",
            file=sys.stderr,
        )
        return 1
    if args.output:
        with open(args.output, "w", encoding="utf-8") as file:
            file.write(text)
    else:
        sys.stdout.write(text)
    print(summary(uploads, anonymiser), file=sys.stderr)
    print(
        f"{len(readings)} cloud readings of sensors the gateway heard"
        + (f", {left_out} sensor(s) it didn't hear left out" if left_out else ""),
        file=sys.stderr,
    )
    if skipped:
        print(f"{skipped} capture line(s) skipped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
