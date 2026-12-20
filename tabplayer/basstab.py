"""Read-only importer for native .basstab projects (a ZIP with JSON and FLAC audio).

The format is described in the bass transcriber's ``docs/basstab-format.md``.
This reader is independent of that project, so playback never needs it;
``tests/fixtures/basstab_contract.json`` is the same file in both repositories
and keeps the two in step.
"""

from __future__ import annotations

import json
import shutil
import uuid
import zipfile
import zlib
from pathlib import Path

from .chart import MAX_FRET, ImportFailure, finish_chart, string_names

SCHEMA_VERSIONS = (1, 2)  # Version 2 adds hammer-ons, pull-offs and slide paths.
MANIFEST_LIMIT = 1024 * 1024
SCORE_LIMIT = 32 * 1024 * 1024
AUDIO_LIMIT = 1024 * 1024 * 1024
MAX_SECONDS = 24 * 60 * 60
MAX_ID_LENGTH = 64
FLAC_MAGIC = b"fLaC"
DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError)
DAMAGED_MESSAGE = "This BassTab file is damaged. Export it again, or use another copy."
# The names note-techniques.js draws, in the order the Rocksmith reader lists them.
TECHNIQUES = ("slap", "pop", "ghost", "harmonic", "pinch_harmonic", "palm_mute", "bend",
              "hammer_on", "pull_off")
VERSION_2_TECHNIQUES = {"hammer_on", "pull_off"}
MAX_SLIDE_POINTS = 16


def basstab_metadata(path: Path) -> list[dict]:
    """Catalog details only: the manifest and the ZIP directory, no notes or audio."""
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = read_manifest(archive)
            tuning = read_tuning(manifest)
            audio = entry_name(manifest, "audio_entry")
            for name in (audio, entry_name(manifest, "score_entry")):
                find_entry(archive, name)
    except DAMAGED:
        raise ImportFailure(DAMAGED_MESSAGE) from None
    return [dict(selector="", title=manifest["title"], artist=manifest.get("artist", ""),
                 album=manifest.get("album", ""), year=manifest.get("year"), duration=float(manifest["duration"]),
                 tuning=string_names(tuning), pitches=tuning, format="BassTab", cover=None, audio_entry=audio)]


def read_basstab(path: Path, destination: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = read_manifest(archive)
            tuning = read_tuning(manifest)
            score = read_json(archive, entry_name(manifest, "score_entry"), SCORE_LIMIT)
            beats = read_beats(score)
            notes = read_notes(score, len(tuning), manifest["schema_version"])
            audio_name = extract_audio(archive, entry_name(manifest, "audio_entry"), destination)
    except DAMAGED:
        raise ImportFailure(DAMAGED_MESSAGE) from None
    return finish_chart({"title": manifest["title"], "artist": manifest.get("artist", ""), "format": "BassTab",
                         "arrangement": manifest["arrangement"], "strings": string_names(tuning),
                         "tuning": tuning, "notes": notes, "beats": beats,
                         "duration": float(manifest["duration"]), "audio_file": audio_name})


def find_entry(archive: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    """One entry by its exact name; the other entries are never touched."""
    entries = [entry for entry in archive.infolist() if entry.filename == name]
    if len(entries) != 1:
        problem = "is missing from" if not entries else "appears more than once in"
        raise ImportFailure(f"{name} {problem} this BassTab file.")
    return entries[0]


def read_snapshot(path: Path, string_count: int) -> list[dict]:
    """The notes of a review version, which the engine stores beside the project."""
    if path.stat().st_size > SCORE_LIMIT:
        raise ImportFailure("This version is too large.")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise ImportFailure("This version is damaged.") from None
    if not isinstance(document, dict):
        raise ImportFailure("This version is damaged.")
    return read_notes(document, string_count)


def open_entry(archive: zipfile.ZipFile, name: str, limit: int):
    entry = find_entry(archive, name)
    if entry.file_size > limit:
        raise ImportFailure(f"{name} in this BassTab file is too large.")
    return archive.open(entry)


def read_json(archive: zipfile.ZipFile, name: str, limit: int) -> dict:
    with open_entry(archive, name, limit) as file:
        data = file.read()
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ImportFailure(f"{name} in this BassTab file is not valid JSON.") from None
    if not isinstance(document, dict):
        raise ImportFailure(f"{name} in this BassTab file must hold a JSON object.")
    return document


def read_manifest(archive: zipfile.ZipFile) -> dict:
    manifest = read_json(archive, "manifest.json", MANIFEST_LIMIT)
    if manifest.get("format") != "basstab":
        raise ImportFailure("This is not a BassTab project: its manifest has another format.")
    version = manifest.get("schema_version")
    if not is_int(version) or version not in SCHEMA_VERSIONS:
        raise ImportFailure(f"This player cannot read BassTab schema_version {version}. A newer player may be needed.")
    for key in ("title", "arrangement"):
        if not is_text(manifest.get(key)):
            raise ImportFailure(f"The BassTab manifest has no {key}.")
    for key in ("artist", "album"):
        if not isinstance(manifest.get(key, ""), str):
            raise ImportFailure(f"The BassTab manifest {key} must be text.")
    if not is_uuid(manifest.get("project_id")):
        raise ImportFailure("The BassTab manifest project_id must be a UUID.")
    if not isinstance(manifest.get("source"), dict) or not is_text(manifest["source"].get("kind")):
        raise ImportFailure("The BassTab manifest source must name its kind.")
    if not is_number(manifest.get("duration")) or not 0 < manifest["duration"] <= MAX_SECONDS:
        raise ImportFailure("The BassTab manifest has no valid duration.")
    return manifest


def read_tuning(manifest: dict) -> list[int]:
    """Open MIDI pitches, lowest string first."""
    tuning = manifest.get("tuning")
    if (not isinstance(tuning, list) or len(tuning) not in (4, 5)
            or not all(is_int(pitch) and 0 <= pitch <= 127 for pitch in tuning)
            or any(b <= a for a, b in zip(tuning, tuning[1:]))):
        raise ImportFailure("The BassTab tuning must list four or five open strings from low to high.")
    return tuning


def entry_name(manifest: dict, key: str) -> str:
    name = manifest.get(key)
    if (not isinstance(name, str) or any(mark in name for mark in "\\:\0")
            or any(part in ("", ".", "..") for part in name.split("/"))):
        raise ImportFailure(f"The BassTab manifest {key} must be a plain path inside the file.")
    return name


def read_beats(score: dict) -> list[dict]:
    """Beat markers; an empty list is fine and only leaves the road without beat lines."""
    raw_beats = score.get("beats")
    if not isinstance(raw_beats, list):
        raise ImportFailure("The BassTab score has no beats list.")
    beats = []
    for index, raw in enumerate(raw_beats, start=1):
        if not isinstance(raw, dict) or not isinstance(raw.get("bar"), bool):
            raise ImportFailure(f"BassTab beat {index} needs a time and a true or false bar.")
        time = seconds(raw.get("time"), f"beat {index} time")
        if beats and time <= beats[-1]["time"]:
            raise ImportFailure(f"BassTab beat {index} time must be later than the beat before it.")
        beats.append({"time": time, "bar": raw["bar"]})
    return beats


def read_notes(score: dict, string_count: int, schema_version: int = SCHEMA_VERSIONS[-1]) -> list[dict]:
    """Review snapshots have no manifest and are read as the newest version."""
    raw_notes = score.get("notes")
    if not isinstance(raw_notes, list) or not raw_notes:
        raise ImportFailure("The BassTab score contains no notes.")
    notes = [read_note(raw, index, string_count) for index, raw in enumerate(raw_notes, start=1)]
    if len({note["id"] for note in notes}) != len(notes):
        raise ImportFailure("Every BassTab note needs its own id.")
    if schema_version < 2:
        for note in notes:
            if "slide_path" in note or VERSION_2_TECHNIQUES & set(note.get("techniques", ())):
                raise ImportFailure(f"BassTab note {note['id']} uses hammer-ons, pull-offs or slide paths, "
                                    "which need schema_version 2.")
    # finish_chart sorts by time, lane and fret; the id settles any remaining tie.
    return sorted(notes, key=lambda note: note["id"])


def read_note(raw, index: int, string_count: int) -> dict:
    """One note as the highway reads it; fields that hold nothing are left out."""
    if not isinstance(raw, dict):
        raise ImportFailure(f"BassTab note {index} must be an object.")
    name = raw.get("id")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_ID_LENGTH:
        raise ImportFailure(f"BassTab note {index} needs a text id.")
    time, end = seconds(raw.get("time"), f"note {name} time"), seconds(raw.get("end"), f"note {name} end")
    if end < time:
        raise ImportFailure(f"BassTab note {name} ends before its start time.")
    string = raw.get("string")
    if not is_int(string) or not 0 <= string < string_count:
        raise ImportFailure(f"BassTab note {name} string must be from 0 to {string_count - 1}.")
    note = {"id": name, "time": time, "end": end, "string": string, "fret": fret(raw.get("fret"), f"note {name} fret")}
    techniques = raw.get("techniques", [])
    if not isinstance(techniques, list) or len(techniques) != len({str(t) for t in techniques}):
        raise ImportFailure(f"BassTab note {name} techniques must be a list without repeats.")
    for technique in techniques:
        if technique not in TECHNIQUES:
            raise ImportFailure(f"BassTab note {name} has an unknown techniques entry: {technique}.")
    if techniques:
        note["techniques"] = [technique for technique in TECHNIQUES if technique in techniques]
    for key in ("slide_to", "slide_unpitched_to"):
        if raw.get(key) is not None:  # Fret zero is a valid target.
            note[key] = fret(raw[key], f"note {name} {key}")
    path = slide_path(raw.get("slide_path"), name,
                      raw.get("slide_to") is not None or raw.get("slide_unpitched_to") is not None)
    if path:
        note["slide_path"] = path
    return note


def slide_path(value, name: str, slides: bool) -> list[dict]:
    """Points a slide passes before its target: a share of the note and a fret each.

    Before an unpitched target the points are pitched, and the slide trails off
    from the last one towards the target.
    """
    if value is None or value == []:
        return []
    what = f"BassTab note {name} slide_path"
    if not isinstance(value, list) or len(value) > MAX_SLIDE_POINTS:
        raise ImportFailure(f"{what} must be a list of at most {MAX_SLIDE_POINTS} points.")
    if not slides:
        raise ImportFailure(f"{what} needs a slide_to or slide_unpitched_to, where the slide ends.")
    points = []
    for point in value:
        if not isinstance(point, dict):
            raise ImportFailure(f"{what} points need an at and a fret.")
        at = point.get("at")
        if not is_number(at) or not 0 < at < 1:
            raise ImportFailure(f"{what} at must be a share of the note between 0 and 1.")
        if points and at <= points[-1]["at"]:
            raise ImportFailure(f"{what} points must follow each other in time.")
        points.append({"at": float(at), "fret": fret(point.get("fret"), f"note {name} slide_path fret")})
    return points


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def is_uuid(value) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def seconds(value, what: str) -> float:
    # The comparison also refuses NaN and infinities.
    if not is_number(value) or not 0 <= value <= MAX_SECONDS:
        raise ImportFailure(f"BassTab {what} must be a number of seconds.")
    return float(value)


def fret(value, what: str) -> int:
    if not is_int(value) or not 0 <= value <= MAX_FRET:
        raise ImportFailure(f"BassTab {what} must be a whole number from 0 to {MAX_FRET}.")
    return value


def extract_audio(archive: zipfile.ZipFile, entry: str, destination: Path) -> str:
    """Stream the recording to a fixed name, whatever the archive calls it."""
    with open_entry(archive, entry, AUDIO_LIMIT) as source:
        magic = source.read(len(FLAC_MAGIC))
        if magic != FLAC_MAGIC:
            raise ImportFailure("The audio in this BassTab file must be FLAC.")
        with (destination / "audio.flac").open("wb") as audio:
            audio.write(magic)
            shutil.copyfileobj(source, audio)
    return "audio.flac"
