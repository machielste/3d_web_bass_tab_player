"""Build and smoke-test a self-contained Windows x64 ZIP from this working tree."""

from __future__ import annotations

import importlib.metadata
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
DECODER_URLS = {
    "win32": "https://github.com/vgmstream/vgmstream/releases/download/r2168/vgmstream-win64.zip",
    # The project's official Linux CLI distribution is a static nightly build.
    "linux": "https://github.com/vgmstream/vgmstream-releases/releases/download/nightly/vgmstream-linux-cli.tar.gz",
}


def run(*args: str):
    subprocess.run(args, cwd=ROOT, check=True)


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
        with tempfile.TemporaryDirectory(prefix="decoder-", dir=decoder.parent) as temp:
            archive = Path(temp) / "vgmstream.zip"
            with urlopen(DECODER_URLS[sys.platform], timeout=60) as source, archive.open("wb") as target:
                shutil.copyfileobj(source, target)
            unpacked = Path(temp) / "unpacked"
            if sys.platform == "win32":
                with zipfile.ZipFile(archive) as package:
                    package.extractall(unpacked)
            else:
                import tarfile
                with tarfile.open(archive, "r:gz") as package:
                    package.extractall(unpacked, filter="data")
            # Retain the official distribution, including its DLLs and notices.
            shutil.copytree(Path(temp) / "unpacked", decoder, dirs_exist_ok=True)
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
