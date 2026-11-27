"""Read-only importer for Windows Rocksmith 2014 songs (_p.psarc) and profiles."""

from __future__ import annotations

import json
import struct
import subprocess
import zlib
from pathlib import Path

from Crypto.Cipher import AES

from .chart import ImportFailure, finish_chart, string_names
from .paths import DECODER
from .psarc import Psarc
from .sng import parse_sng

STANDARD_BASS = (28, 33, 38, 43)  # MIDI pitches of E1 A1 D2 G2
PROFILE_KEY = bytes.fromhex("728B369E24ED0134768511021812AFC0A3C25D02065F166B4BCC58CD2644F29E")
MAX_PROFILE = 64 * 1024 * 1024
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def rocksmith_bass(archive: Psarc) -> list[dict]:
    """Manifest-only discovery; never reads SNGs, artwork or audio.

    Returns the attributes of every bass arrangement, preferred ones first.
    """
    candidates = []
    for name in archive.files:
        if name.startswith("manifests/") and name.endswith(".json"):
            document = json.loads(archive.read(name))
            for entry in document.get("Entries", {}).values():
                attrs = entry.get("Attributes", {})
                if attrs.get("ArrangementName", "").lower() == "bass":
                    candidates.append(attrs)
    return sorted(candidates, key=lambda a: (not a.get("ArrangementProperties", {}).get("represent", 0), a.get("FullName", "")))


def bass_tuning(attrs: dict) -> list[int]:
    offsets = attrs.get("Tuning", {})
    return [pitch + int(offsets.get(f"string{i}", 0)) for i, pitch in enumerate(STANDARD_BASS)]


def cover_entry(archive: Psarc, attrs: dict) -> str | None:
    """The album art entry, preferring the 256-pixel version."""
    art = attrs.get("AlbumArt", "").rsplit(":", 1)[-1]
    if not art:
        return None
    stems = (art + "_256", art + "_128", art + "_64", art)
    covers = [n for n in archive.files if n.startswith("gfxassets/album_art/") and Path(n).stem in stems]
    return next((n for n in covers if n.endswith("_256.dds")), next(iter(covers), None))


def rocksmith_metadata(path: Path) -> list[dict]:
    """One preferred bass arrangement per song, including multi-song packs."""
    archive = Psarc(path)
    songs = {}
    for attrs in rocksmith_bass(archive):
        key = attrs.get("SongKey") or attrs.get("SongName") or attrs.get("SongAsset")
        if key in songs:
            continue
        pitches = bass_tuning(attrs)
        songs[key] = dict(selector=attrs.get("SongAsset", ""), title=attrs.get("SongName") or path.stem,
                          artist=attrs.get("ArtistName", ""), album=attrs.get("AlbumName", ""),
                          year=attrs.get("SongYear"), duration=float(attrs.get("SongLength", 0)),
                          tuning=string_names(pitches), pitches=pitches,
                          format="Rocksmith 2014", cover=cover_entry(archive, attrs),
                          song_key=attrs.get("SongKey", ""),
                          attrs={k: attrs[k] for k in ("SongBank", "PreviewBankPath") if k in attrs})
    return list(songs.values())


def bank_audio(archive: Psarc, bank: str) -> str | None:
    """The first audio stream a Wwise sound bank's data index points to."""
    data = archive.read(bank)
    pos = 0
    while pos + 8 <= len(data):
        tag, length = struct.unpack_from("<4sI", data, pos)
        if tag == b"DIDX":
            for offset in range(pos + 8, min(pos + 8 + length, len(data)) - 11, 12):
                audio_id = struct.unpack_from("<I", data, offset)[0]
                wem = next((n for n in archive.files if Path(n).name == f"{audio_id}.wem"), None)
                if wem:
                    return wem
        pos += 8 + length
    return None


def rocksmith_audio(archive: Psarc, attrs: dict, *, preview=False) -> str | None:
    bank_name = Path(attrs.get("PreviewBankPath" if preview else "SongBank", "")).name
    if bank_name:
        for bank in (n for n in archive.files if n.endswith(".bnk") and Path(n).name == bank_name):
            wem = bank_audio(archive, bank)
            if wem:
                return wem
    # An ambiguous pack must not silently play another song's audio.
    if preview or len({a.get("SongKey", a.get("SongName")) for a in rocksmith_bass(archive)}) > 1:
        return None
    wems = [n for n in archive.files if n.endswith(".wem")]
    return max(wems, key=lambda n: archive.entries[archive.files[n]][1]) if wems else None


def game_songs(path: Path) -> Path | None:
    """The game's own songs.psarc, beside the dlc folder that holds `path`."""
    for folder in path.parents[:2]:
        candidate = folder / "songs.psarc"
        if candidate.is_file() and candidate.resolve() != path.resolve():
            return candidate
    return None


def find_audio(archive: Psarc, attrs: dict, *, preview=False) -> tuple[Psarc, str] | None:
    """The archive and entry holding a song's audio.

    The Rocksmith 1 DLC compatibility pack ships charts only; the game keeps
    their sound banks in its own songs.psarc. That is only consulted for an
    exact bank name, and only when the song's file has no audio of its own.
    """
    wem = rocksmith_audio(archive, attrs, preview=preview)
    if wem:
        return archive, wem
    bank_name = Path(attrs.get("PreviewBankPath" if preview else "SongBank", "")).name
    shared = game_songs(archive.path) if bank_name else None
    if shared:
        songs = Psarc(shared)
        for bank in (n for n in songs.files if n.endswith(".bnk") and Path(n).name == bank_name):
            wem = bank_audio(songs, bank)
            if wem:
                return songs, wem
    return None


def decode_audio(archive: Psarc, wem: str, destination: Path) -> str:
    if not DECODER.exists():
        raise ImportFailure("The Rocksmith audio decoder is missing. Launch with Start Player.cmd to set it up.")
    source = destination / "source.wem"
    source.write_bytes(archive.read(wem))
    try:
        completed = subprocess.run([str(DECODER), "-o", str(destination / "audio.wav"), str(source)],
                                   capture_output=True, timeout=180, creationflags=NO_WINDOW)
        if completed.returncode or not (destination / "audio.wav").exists():
            raise ImportFailure("The Rocksmith backing audio could not be decoded.")
    finally:
        source.unlink(missing_ok=True)
    return "audio.wav"


def read_rocksmith(path: Path, destination: Path, arrangement: str | None = None) -> dict:
    archive = Psarc(path)
    candidates = rocksmith_bass(archive)
    if arrangement:
        attrs = next((a for a in candidates if a.get("SongAsset") == arrangement), None)
    else:
        attrs = next(iter(candidates), None)
    if attrs is None:
        raise ImportFailure("This Rocksmith file has no matching bass arrangement.")
    asset = attrs.get("SongAsset", "").rsplit(":", 1)[-1]
    sng_name = next((n for n in archive.files if n.startswith("songs/bin/generic/") and Path(n).stem == asset), None)
    if sng_name is None:
        raise ImportFailure("The Windows bass chart is missing. Please use a _p.psarc file.")
    notes, beats = parse_sng(archive.read(sng_name))
    tuning = bass_tuning(attrs)
    audio = find_audio(archive, attrs)
    if audio is None:
        raise ImportFailure("No matching backing audio was found in this Rocksmith file.")
    audio_name = decode_audio(*audio, destination)
    return finish_chart({"title": attrs.get("SongName") or path.stem,
                         "artist": attrs.get("ArtistName", ""), "format": "Rocksmith 2014",
                         "arrangement": "Bass", "strings": string_names(tuning), "tuning": tuning,
                         "notes": notes, "beats": beats, "duration": float(attrs.get("SongLength", 0)),
                         "audio_file": audio_name})


def read_profile(data: bytes) -> dict:
    """Decode a Rocksmith 2014 *_PRFLDB save: 16-byte EVAS header, uint32 JSON
    size, then AES-256-ECB encrypted zlib data (layout as in rsrtools/0x0L)."""
    if len(data) < 20 or data[:4] != b"EVAS" or (len(data) - 20) % 16:
        raise ImportFailure("Choose a Rocksmith profile (*_PRFLDB) file.")
    size = struct.unpack("<I", data[16:20])[0]
    if size > MAX_PROFILE:
        raise ImportFailure("The Rocksmith profile is too large.")
    try:
        decrypted = AES.new(PROFILE_KEY, AES.MODE_ECB).decrypt(data[20:])
        payload = zlib.decompressobj().decompress(decrypted, size + 1)
        if len(payload) != size:
            raise ValueError("Unexpected profile size")
        return json.loads(payload.rstrip(b"\0").decode("utf-8"))
    except (ValueError, zlib.error):
        raise ImportFailure("This Rocksmith profile could not be read.") from None
