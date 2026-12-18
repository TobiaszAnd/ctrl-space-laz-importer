# SPDX-License-Identifier: GPL-3.0-or-later
"""Read the latest importer version from the existing Blender update catalogue."""

import json
import re
from urllib.request import urlopen


def version_key(version):
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", version
    ):
        raise ValueError("Invalid extension version")
    core, sep, prerelease = version.partition("-")
    parts = tuple((0, int(part)) if part.isdigit() else (1, part)
                  for part in prerelease.split("."))
    return tuple(map(int, core.split("."))), not sep, parts


def latest_version(url, extension_id):
    with urlopen(url, timeout=4) as response:
        payload = response.read(65537)
    if len(payload) > 65536:
        raise ValueError("Extension catalogue exceeds expected size")

    catalogue = json.loads(payload)
    if not isinstance(catalogue, dict) or catalogue.get("version") != "v1":
        raise ValueError("Unexpected extension catalogue format")
    entries = catalogue.get("data")
    if not isinstance(entries, list):
        raise ValueError("Missing extension catalogue entries")
    versions = [
        entry.get("version") for entry in entries
        if isinstance(entry, dict) and entry.get("id") == extension_id
    ]
    if not versions:
        raise ValueError("Importer is missing from the extension catalogue")
    return max(versions, key=version_key)
