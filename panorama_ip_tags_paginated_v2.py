#!/usr/bin/env python3
"""
Download all Registered-IP mappings (dynamic IP tags) from Palo Alto Panorama.

Required environment variables:
    PANOS_API_URL
    PANOS_USERNAME
    PANOS_PASSWORD

Output format:
[
  {
    "ip": "10.10.10.10",
    "tags": ["appcode:PAYROLL", "environment:PROD"]
  }
]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import requests
import urllib3


DEFAULT_OUTPUT = "panorama_ip_tags.json"
PAGE_SIZE = 500  # PAN-OS maximum for this operational command.


class PanoramaError(RuntimeError):
    """Raised for Panorama API or response errors."""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download every Registered-IP mapping from Panorama."
    )
    parser.add_argument(
        "-o",
        "--output",
        default=DEFAULT_OUTPUT,
        help=f"JSON output file. Default: {DEFAULT_OUTPUT}",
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
    value = os.getenv(name, "").strip()
    if not value:
        raise PanoramaError(f"Required environment variable {name} is not set.")
    return value


def normalize_api_url(value: str) -> str:
    """Normalize a Panorama hostname/base URL to its XML API endpoint."""
    if "://" not in value:
        value = f"https://{value}"

    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        raise PanoramaError(f"Invalid PANOS_API_URL: {value!r}")

    path = parsed.path.rstrip("/")
    if not path.endswith("/api"):
        path = f"{path}/api" if path else "/api"

    return urlunsplit((parsed.scheme, parsed.netloc, f"{path}/", "", ""))


def parse_response(response: requests.Response) -> ET.Element:
    response.raise_for_status()

    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as exc:
        preview = response.text[:500]
        raise PanoramaError(
            f"Panorama returned invalid XML: {preview!r}"
        ) from exc

    if root.tag != "response":
        raise PanoramaError(f"Unexpected XML root element: {root.tag!r}")

    if root.get("status") != "success":
        message = " ".join(
            text.strip() for text in root.itertext() if text and text.strip()
        )
        raise PanoramaError(
            f"Panorama API request failed: {message or 'unknown error'}"
        )

    return root


def generate_api_key(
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
    root = parse_response(response)

    api_key = (root.findtext("./result/key") or "").strip()
    if not api_key:
        raise PanoramaError("Key-generation response did not contain an API key.")

    return api_key


def registered_ip_command(start_point: int) -> str:
    """
    Build the XML equivalent of:

        show object registered-ip limit 500 start-point N all

    start-point is 1-based.
    """
    return (
        "<show>"
        "<object>"
        "<registered-ip>"
        f"<limit>{PAGE_SIZE}</limit>"
        f"<start-point>{start_point}</start-point>"
        "<all/>"
        "</registered-ip>"
        "</object>"
        "</show>"
    )


def fetch_page(
    session: requests.Session,
    api_url: str,
    api_key: str,
    start_point: int,
    verify_tls: bool,
    timeout: float,
) -> list[ET.Element]:
    response = session.post(
        api_url,
        headers={"X-PAN-KEY": api_key},
        data={
            "type": "op",
            "cmd": registered_ip_command(start_point),
        },
        verify=verify_tls,
        timeout=timeout,
    )
    root = parse_response(response)

    entries = root.findall("./result/entry[@ip]")
    if not entries:
        # Fallback for PAN-OS versions that wrap the entries differently.
        entries = root.findall(".//result//entry[@ip]")

    return entries


def download_all_mappings(
    session: requests.Session,
    api_url: str,
    api_key: str,
    verify_tls: bool,
    timeout: float,
) -> dict[str, set[str]]:
    mappings: dict[str, set[str]] = defaultdict(set)
    start_point = 1
    page_number = 1
    previous_page_signature: tuple[tuple[str, tuple[str, ...]], ...] | None = None

    while True:
        entries = fetch_page(
            session=session,
            api_url=api_url,
            api_key=api_key,
            start_point=start_point,
            verify_tls=verify_tls,
            timeout=timeout,
        )

        signature_items: list[tuple[str, tuple[str, ...]]] = []

        for entry in entries:
            ip_address = (entry.get("ip") or "").strip()
            if not ip_address:
                continue

            tags = {
                member.text.strip()
                for member in entry.findall("./tag/member")
                if member.text and member.text.strip()
            }

            mappings[ip_address].update(tags)
            signature_items.append((ip_address, tuple(sorted(tags))))

        page_signature = tuple(signature_items)

        if (
            page_number > 1
            and entries
            and page_signature == previous_page_signature
        ):
            raise PanoramaError(
                "Panorama returned the same 500-entry page twice. "
                "Pagination was not honored by the device."
            )

        previous_page_signature = page_signature

        print(
            f"Fetched page {page_number}: {len(entries)} entries "
            f"(start-point={start_point})",
            file=sys.stderr,
        )

        if len(entries) < PAGE_SIZE:
            break

        # Because start-point is 1-based, page two starts at 501.
        start_point += PAGE_SIZE
        page_number += 1

    return mappings


def write_json(output_path: Path, mappings: dict[str, set[str]]) -> int:
    records = [
        {
            "ip": ip_address,
            "tags": sorted(tags),
        }
        for ip_address, tags in sorted(mappings.items())
    ]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_suffix(output_path.suffix + ".tmp")

    with temporary_path.open("w", encoding="utf-8") as file_handle:
        json.dump(records, file_handle, indent=2)
        file_handle.write("\n")

    temporary_path.replace(output_path)
    return len(records)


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
            api_key = generate_api_key(
                session=session,
                api_url=api_url,
                username=username,
                password=password,
                verify_tls=verify_tls,
                timeout=args.timeout,
            )

            mappings = download_all_mappings(
                session=session,
                api_url=api_url,
                api_key=api_key,
                verify_tls=verify_tls,
                timeout=args.timeout,
            )

        output_path = Path(args.output).expanduser().resolve()
        record_count = write_json(output_path, mappings)
        print(f"Wrote {record_count} IP objects to {output_path}")
        return 0

    except (requests.RequestException, PanoramaError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
