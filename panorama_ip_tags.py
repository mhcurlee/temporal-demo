#!/usr/bin/env python3
"""
Download all Registered-IP mappings (IP tags) from Palo Alto Panorama
and write them to a JSON file.

Required environment variables:
    PANOS_API_URL
    PANOS_USERNAME
    PANOS_PASSWORD

Examples:
    export PANOS_API_URL="https://panorama.example.com"
    export PANOS_USERNAME="automation-user"
    export PANOS_PASSWORD="your-password"

    python panorama_ip_tags.py
    python panorama_ip_tags.py --output ip_tags.json
    python panorama_ip_tags.py --insecure
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import requests
import urllib3


DEFAULT_OUTPUT: Final[str] = "panorama_ip_tags.json"
REGISTERED_IP_COMMAND: Final[str] = (
    "<show><object><registered-ip><all/></registered-ip></object></show>"
)


class PanoramaError(RuntimeError):
    """Raised when Panorama returns an error or an unexpected response."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Download all Panorama Registered-IP mappings and save them as JSON."
        )
    )
    parser.add_argument(
        "-o",
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"Output JSON file. Default: {DEFAULT_OUTPUT}",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP timeout in seconds. Default: 60",
    )
    return parser.parse_args()


def require_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise PanoramaError(f"Required environment variable {name} is not set.")
    return value.strip()


def normalize_api_url(value: str) -> str:
    """
    Accept either:
        https://panorama.example.com
        https://panorama.example.com/
        https://panorama.example.com/api
        https://panorama.example.com/api/
    and normalize it to:
        https://panorama.example.com/api/
    """
    if "://" not in value:
        value = f"https://{value}"

    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        raise PanoramaError(f"Invalid PANOS_API_URL: {value!r}")

    path = parsed.path.rstrip("/")
    if not path.endswith("/api"):
        path = f"{path}/api" if path else "/api"

    return urlunsplit((parsed.scheme, parsed.netloc, f"{path}/", "", ""))


def parse_xml_response(response: requests.Response) -> ET.Element:
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as exc:
        preview = response.text[:500]
        raise PanoramaError(
            f"Panorama returned invalid XML. Response begins with: {preview!r}"
        ) from exc

    if root.tag != "response":
        raise PanoramaError(f"Unexpected XML root element: {root.tag!r}")

    if root.get("status") != "success":
        message = " ".join(
            text.strip()
            for text in root.itertext()
            if text and text.strip()
        )
        raise PanoramaError(
            f"Panorama API request failed: {message or 'unknown error'}"
        )

    return root


def get_api_key(
    session: requests.Session,
    api_url: str,
    username: str,
    password: str,
    verify_tls: bool,
    timeout: float,
) -> str:
    response = session.post(
        api_url,
        data={
            "type": "keygen",
            "user": username,
            "password": password,
        },
        verify=verify_tls,
        timeout=timeout,
    )
    response.raise_for_status()

    root = parse_xml_response(response)
    key = root.findtext("./result/key")

    if key is None or not key.strip():
        raise PanoramaError("Panorama key-generation response contained no API key.")

    return key.strip()


def fetch_registered_ip_xml(
    session: requests.Session,
    api_url: str,
    api_key: str,
    verify_tls: bool,
    timeout: float,
) -> ET.Element:
    response = session.post(
        api_url,
        headers={"X-PAN-KEY": api_key},
        data={
            "type": "op",
            "cmd": REGISTERED_IP_COMMAND,
        },
        verify=verify_tls,
        timeout=timeout,
    )
    response.raise_for_status()
    return parse_xml_response(response)


def extract_ip_tags(root: ET.Element) -> list[dict[str, object]]:
    """
    Return:
        [
          {
            "ip": "10.10.10.10",
            "tags": ["appcode:PAYROLL", "environment:PROD"]
          }
        ]

    Tags are aggregated if the response contains more than one entry
    for the same IP.
    """
    mappings: dict[str, set[str]] = defaultdict(set)

    for entry in root.findall(".//result//entry[@ip]"):
        ip_address = (entry.get("ip") or "").strip()
        if not ip_address:
            continue

        for member in entry.findall("./tag/member"):
            if member.text and member.text.strip():
                mappings[ip_address].add(member.text.strip())

        # Retain an IP even if it currently has no tag members.
        mappings.setdefault(ip_address, set())

    return [
        {
            "ip": ip_address,
            "tags": sorted(tags),
        }
        for ip_address, tags in sorted(mappings.items())
    ]


def write_json(output_path: Path, records: list[dict[str, object]]) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)

    temporary_path = output_path.with_suffix(output_path.suffix + ".tmp")
    with temporary_path.open("w", encoding="utf-8") as file_handle:
        json.dump(records, file_handle, indent=2, sort_keys=False)
        file_handle.write("\n")

    temporary_path.replace(output_path)


def main() -> int:
    args = parse_args()

    try:
        api_url = normalize_api_url(require_env("PANOS_API_URL"))
        username = require_env("PANOS_USERNAME")
        password = require_env("PANOS_PASSWORD")
        verify_tls = not args.insecure

        if not verify_tls:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        with requests.Session() as session:
            api_key = get_api_key(
                session=session,
                api_url=api_url,
                username=username,
                password=password,
                verify_tls=verify_tls,
                timeout=args.timeout,
            )

            response_xml = fetch_registered_ip_xml(
                session=session,
                api_url=api_url,
                api_key=api_key,
                verify_tls=verify_tls,
                timeout=args.timeout,
            )

        records = extract_ip_tags(response_xml)
        output_path = Path(args.output).expanduser().resolve()
        write_json(output_path, records)

        print(f"Wrote {len(records)} IP objects to {output_path}")
        return 0

    except requests.RequestException as exc:
        print(f"HTTP error communicating with Panorama: {exc}", file=sys.stderr)
        return 1
    except PanoramaError as exc:
        print(f"Panorama error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"File error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
