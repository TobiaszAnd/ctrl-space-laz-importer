"""Build the static Blender repository from the latest published extension asset."""

import argparse
import hashlib
import html
import json
import re
import shutil
import tomllib
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

REPOSITORY = "TobiaszAnd/ctrl-space-laz-importer"
EXTENSION_ID = "ctrl_space_laz_importer"
GITHUB = f"https://github.com/{REPOSITORY}"
PAGES = "https://tobiaszand.github.io/ctrl-space-laz-importer/"
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"


def version_key(version):
    core, sep, prerelease = version.partition("-")
    parts = tuple((0, int(part)) if part.isdigit() else (1, part)
                  for part in prerelease.split("."))
    return tuple(map(int, core.split("."))), not sep, parts


def latest_asset(releases_file):
    candidates = []
    for page in json.loads(releases_file.read_text(encoding="utf-8")):
        for release in page:
            tag = release["tag_name"].removeprefix("v")
            if release["draft"] or not re.fullmatch(VERSION, tag):
                continue
            name = f"{EXTENSION_ID}-{tag}.zip"
            for asset in release["assets"]:
                if asset["name"] == name and asset["state"] == "uploaded":
                    candidates.append((version_key(tag), asset))
    return max(candidates, key=lambda pair: pair[0])[1] if candidates else None


def package_index(archive):
    with zipfile.ZipFile(archive) as package:
        manifest = tomllib.loads(package.read("blender_manifest.toml").decode("utf-8"))
        if manifest["id"] != EXTENSION_ID or archive.name != f"{EXTENSION_ID}-{manifest['version']}.zip":
            raise ValueError(f"Package name and manifest do not match: {archive.name}")
        wheels = manifest.pop("wheels", [])
        manifest.pop("build", None)
        manifest.pop("support", None)
        python_versions = set()
        for wheel in wheels:
            package.getinfo(wheel.removeprefix("./"))
            python_tag = Path(wheel).name.rsplit("-", 3)[1]
            for tag in python_tag.split("."):
                match = re.fullmatch(r"cp([0-9])([0-9]+)", tag)
                if match:
                    python_versions.add(".".join(match.groups()))
    if python_versions:
        manifest["python_versions"] = sorted(python_versions)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    manifest.update(
        archive_url=f"./{archive.name}",
        archive_size=archive.stat().st_size,
        archive_hash=f"sha256:{digest}",
    )
    return manifest


def write_site(output, entry):
    packages = [entry] if entry else []
    (output / "index.json").write_text(
        json.dumps({"version": "v1", "blocklist": [], "data": packages}, indent=2) + "\n",
        encoding="utf-8",
    )
    site = Path(__file__).resolve().parent / "site"
    template = (site / "index.template.html").read_text(encoding="utf-8")
    version = entry["version"] if entry else ""
    prerelease = re.search(r"-beta\.(\d+)(?:\.(\d+))?$", version)
    if prerelease:
        test = " · testowa" if prerelease.group(2) else ""
        test_en = " · test" if prerelease.group(2) else ""
        badge_pl = f"Publiczna beta {prerelease.group(1)}{test}"
        badge_en = f"Public beta {prerelease.group(1)}{test_en}"
    else:
        badge_pl = "Wydanie" if entry else "Brak wydania"
        badge_en = "Release" if entry else "No release yet"
    release_url = f"{GITHUB}/releases/tag/v{version}" if entry else f"{GITHUB}/releases"
    for marker, value in {
        "{{VERSION}}": version or "—",
        "{{BADGE_PL}}": badge_pl,
        "{{BADGE_EN}}": badge_en,
        "{{RELEASE_URL}}": release_url,
    }.items():
        template = template.replace(marker, html.escape(value, quote=True))
    (output / "index.html").write_text(template, encoding="utf-8")
    for asset in ("ctrl-space-logo.png", "geoportal-cloud.png"):
        shutil.copyfile(site / asset, output / asset)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--releases", type=Path, help="Paginated JSON from the GitHub Releases API")
    source.add_argument("--archive", type=Path, help="Local ZIP for validating the update feed")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    archive = None
    asset = latest_asset(args.releases) if args.releases else None
    if asset:
        archive = args.output / asset["name"]
        url = asset["browser_download_url"]
        if not url.startswith(GITHUB + "/releases/download/"):
            raise ValueError("Unexpected release asset URL")
        with urllib.request.urlopen(url, timeout=60) as response, archive.open("wb") as target:
            shutil.copyfileobj(response, target)
    elif args.archive:
        archive = args.output / args.archive.name
        shutil.copyfile(args.archive, archive)

    # The bilingual notes are shipped inside the extension and copied to the
    # public feed for clients that need to show them before downloading the ZIP.
    if archive:
        with zipfile.ZipFile(archive) as package:
            notes = json.loads(package.read("release-notes.json"))
        if notes.get("version") != archive.name.removeprefix(EXTENSION_ID + "-").removesuffix(".zip"):
            raise ValueError("Release notes version does not match the package")
        if not all(isinstance(notes.get(lang), str) and 0 < len(notes[lang]) <= 240
                   for lang in ("en", "pl")):
            raise ValueError("Release notes must include short English and Polish descriptions")
        (args.output / "release-notes.json").write_text(
            json.dumps(notes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    entry = package_index(archive) if archive else None
    if asset and (entry["archive_size"] != asset["size"]
                  or (asset.get("digest") and entry["archive_hash"] != asset["digest"])):
        raise ValueError("Published asset failed the size or digest check")
    write_site(args.output, entry)


if __name__ == "__main__":
    main()
