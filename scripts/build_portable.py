"""Build and smoke-test a self-contained Windows x64 ZIP from this working tree."""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path
from urllib.request import urlopen

from check_portable import check_portable


ROOT = Path(__file__).resolve().parents[1]
# One fixed vgmstream release for both platforms, verified by SHA-256.
DECODER_RELEASE = "https://github.com/vgmstream/vgmstream/releases/download/r2168/"
DECODERS = {
    "win32": ("vgmstream-win64.zip", "692d45070852a35c1fa42726aa3c9de528e44eec925d37d99b1074256b99a229"),
    "linux": ("vgmstream-linux.zip", "2dfdfddda68e0e36e62f20dc050a4e45f4bc3318c7efeadf8a063df646d57c84"),
}
# The Linux archive is the static executable alone; its notice comes from the same tag.
DECODER_NOTICE = ("https://raw.githubusercontent.com/vgmstream/vgmstream/r2168/COPYING",
                  "fcc26d35c4c4365e31f21734f846e4ee362ff0b57ba696085605a7b4768d8763")
MAX_DOWNLOAD = 64 * 1024 * 1024


def run(*args: str):
    subprocess.run(args, cwd=ROOT, check=True)


def download(url: str, sha256: str) -> bytes:
    with urlopen(url, timeout=60) as source:
        data = source.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD or hashlib.sha256(data).hexdigest() != sha256:
        raise RuntimeError(f"The download does not match its expected checksum: {url}")
    return data


def fetch_decoder(decoder: Path, target: str = sys.platform):
    """Download and unpack the pinned decoder release into a folder."""
    name, sha256 = DECODERS[target]
    with tempfile.TemporaryDirectory(prefix="decoder-", dir=decoder.parent) as temp:
        unpacked = Path(temp) / "unpacked"
        with zipfile.ZipFile(io.BytesIO(download(DECODER_RELEASE + name, sha256))) as package:
            package.extractall(unpacked)
        if not (unpacked / "COPYING").is_file():
            (unpacked / "COPYING").write_bytes(download(*DECODER_NOTICE))
        if target == "linux":
            (unpacked / "vgmstream-cli").chmod(0o755)  # ZIP extraction drops the mode.
        # Retain the official distribution, including its DLLs and notices.
        shutil.copytree(unpacked, decoder, dirs_exist_ok=True)


def prepare_assets():
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("Building requires Node.js/npm. Install it, then rerun the portable build.")
    print("Installing the locked browser dependency...", flush=True)
    run(npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund")

    decoder = ROOT / ".tools/vgmstream"
    executable = "vgmstream-cli.exe" if os.name == "nt" else "vgmstream-cli"
    if not (decoder / executable).is_file():
        print("Downloading the Rocksmith audio decoder...", flush=True)
        decoder.parent.mkdir(parents=True, exist_ok=True)
        fetch_decoder(decoder)
    required = [
        decoder / executable, decoder / "COPYING",
        ROOT / "node_modules/three/build/three.module.js",
        ROOT / "node_modules/three/build/three.core.js", ROOT / "node_modules/three/LICENSE",
    ]
    for file in required:
        if not file.is_file():
            raise RuntimeError(f"Missing build asset: {file}")


def copy_licenses(bundle: Path):
    licenses = bundle / "licenses"
    licenses.mkdir()
    shutil.copy2(ROOT / "node_modules/three/LICENSE", licenses / "Three.js.txt")
    shutil.copy2(ROOT / "LICENSE-RS2IR.txt", licenses / "RS2IR.txt")
    shutil.copy2(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python.txt")
    for name in ("pillow", "pycryptodome"):
        distribution = importlib.metadata.distribution(name)
        notices = [f for f in distribution.files or []
                   if "license" in f.name.lower() or "copying" in f.name.lower()]
        if not notices:
            raise RuntimeError(f"No license found for {name}.")
        for notice in notices:
            destination = licenses / name / Path(*notice.parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(distribution.locate_file(notice), destination)


def main():
    if sys.platform not in ("win32", "linux") or struct.calcsize("P") != 8 or platform.machine().lower() not in ("amd64", "x86_64"):
        raise RuntimeError("Build on Windows x64 or Linux x86_64 using 64-bit Python.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    prepare_assets()
    build_root, dist_root = ROOT / "build", ROOT / "dist"
    build_root.mkdir(exist_ok=True)
    dist_root.mkdir(exist_ok=True)
    target = "windows" if sys.platform == "win32" else "linux"
    output = dist_root / f"TabPlayer-{version}-{target}-x64.zip"

    # A fresh staging folder prevents personal data or previous builds leaking in.
    with tempfile.TemporaryDirectory(prefix="portable-", dir=build_root) as temporary:
        staging = Path(temporary)
        command = [
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
            "--onedir", "--console", "--noupx", "--name", "TabPlayer",
            "--distpath", str(staging / "dist"), "--workpath", str(staging / "work"),
            "--specpath", str(staging), "--paths", str(ROOT),
            # Calibration tools and their optional scientific stack are not runtime dependencies.
            "--exclude-module", "numpy", "--exclude-module", "tkinter",
        ]
        assets = [
            (ROOT / "static", "static"),
            (ROOT / "node_modules/three/build/three.module.js", "node_modules/three/build"),
            (ROOT / "node_modules/three/build/three.core.js", "node_modules/three/build"),
            *[(ROOT / "node_modules/three/examples/jsm/lines" / name, "node_modules/three/examples/jsm/lines")
              for name in ("LineSegments2.js", "LineSegmentsGeometry.js", "LineMaterial.js")],
            (ROOT / ".tools/vgmstream", ".tools/vgmstream"),
            (ROOT / "scripts/pick_folder.ps1", "scripts"),
            (ROOT / "scripts/pick_recording.ps1", "scripts"),
        ]
        for source, destination in assets:
            command.extend(("--add-data", f"{source}:{destination}"))
        print(f"Building TabPlayer for {target}...", flush=True)
        run(*command, str(ROOT / "server.py"))
        bundle = staging / "dist/TabPlayer"
        if sys.platform == "win32":
            for file in (ROOT / "scripts/portable").iterdir():
                shutil.copy2(file, bundle / file.name)
        else:
            shutil.copy2(ROOT / "THIRD_PARTY.md", bundle / "THIRD_PARTY.md")
        copy_licenses(bundle)
        launcher = bundle / ("Start Player.cmd" if sys.platform == "win32" else "start-player.sh")
        if sys.platform == "linux":
            launcher.write_text('#!/bin/sh\ncd "$(dirname "$0")"\nexec ./TabPlayer "$@"\n', encoding="utf-8")
            launcher.chmod(0o755)
            (bundle / "README.txt").write_text(
                "Tab Player - portable Linux x86_64 edition\n\n"
                "Extract this ZIP and run ./start-player.sh (or ./TabPlayer).\n"
                "Requires a recent Chromium browser with WebGL 2. Python, Node.js and internet access are not needed.\n"
                "The library and audio cache are stored in .data/ and .cache/ beside the launcher.\n"
                "Song folders can be added by pasting their path into the library dialog.\n",
                encoding="utf-8")

        archive = staging / output.name
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for file in sorted(bundle.rglob("*")):
                if file.is_file():
                    info = zipfile.ZipInfo.from_file(file, file.relative_to(bundle.parent))
                    with file.open("rb") as source:
                        package.writestr(info, source.read(), compress_type=zipfile.ZIP_DEFLATED)
        print("Checking the extracted ZIP without development tools on PATH...", flush=True)
        check_portable(archive, staging / "smoke", [p.name for p in (ROOT / "static").iterdir() if p.is_file()])
        # Publish only after checks pass; a failed rebuild preserves the previous ZIP.
        os.replace(archive, output)

    print(f"\nReady to share: {output}\nSize: {output.stat().st_size / (1024 ** 2):.1f} MiB", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        print(f"\nBuild failed: {error}", file=sys.stderr)
        sys.exit(1)
