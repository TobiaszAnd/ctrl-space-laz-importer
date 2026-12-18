# SPDX-License-Identifier: GPL-3.0-or-later
"""Network and package validation. No bpy calls."""
import hashlib
import json
import re
import shutil
import tempfile
import tomllib
import zipfile
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen
from .update_check import version_key

EXTENSION_ID = "ctrl_space_laz_importer"
MAX_PACKAGE = 100 * 1024 * 1024

def read_json(url):
    with urlopen(url, timeout=8) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("Update metadata is too large")
    return json.loads(raw)

def available_update(feed_url, installed):
    feed = read_json(feed_url)
    if not isinstance(feed, dict) or feed.get("version") != "v1":
        raise ValueError("Invalid update catalogue")
    entries = [e for e in feed.get("data", [])
               if isinstance(e, dict) and e.get("id") == EXTENSION_ID]
    if not entries:
        return None
    entry = max(entries, key=lambda e: version_key(e["version"]))
    if version_key(entry["version"]) <= version_key(installed):
        return None
    digest = entry.get("archive_hash", "")
    size = entry.get("archive_size")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("Missing package checksum")
    if type(size) is not int or not 0 < size <= MAX_PACKAGE:
        raise ValueError("Invalid package size")
    package_url = urljoin(feed_url, entry["archive_url"])
    origin, target = urlsplit(feed_url), urlsplit(package_url)
    if target.scheme != "https" or target.netloc != origin.netloc:
        raise ValueError("Unexpected package location")
    notes = {}
    try:
        data = read_json(urljoin(feed_url, "release-notes.json"))
        if data.get("version") == entry["version"]:
            notes = {lang: str(data.get(lang, ""))[:240] for lang in ("en", "pl")}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {"version": entry["version"], "url": package_url, "hash": digest[7:],
            "size": size, "notes": notes}

def download_package(update):
    directory = Path(tempfile.mkdtemp(prefix="ctrl_space_update_"))
    archive = directory / (EXTENSION_ID + "-" + update["version"] + ".zip")
    try:
        digest = hashlib.sha256()
        size = 0
        with urlopen(update["url"], timeout=20) as response, archive.open("wb") as target:
            while chunk := response.read(65536):
                size += len(chunk)
                if size > update["size"]:
                    raise ValueError("Package exceeds expected size")
                digest.update(chunk)
                target.write(chunk)
        if size != update["size"] or digest.hexdigest() != update["hash"]:
            raise ValueError("Package checksum or size mismatch")
        with zipfile.ZipFile(archive) as package:
            manifest = tomllib.loads(package.read("blender_manifest.toml").decode("utf-8"))
        if manifest.get("id") != EXTENSION_ID or manifest.get("version") != update["version"]:
            raise ValueError("Package identity does not match the update")
        return archive
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise

def read_preferences(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def write_preferences(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    temporary.replace(path)

