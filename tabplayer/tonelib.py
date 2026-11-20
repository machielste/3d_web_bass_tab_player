"""Read-only importer for ToneLib .song scores (a ZIP with XML and backing audio)."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from .chart import ImportFailure, audio_suffix, finish_chart, string_names

SCORE_LIMIT = 32 * 1024 * 1024
BEAT_VALUES = (1, 2, 4, 8, 16, 32, 64, 128)
TIMING_TOLERANCE = 0.002


class Meter:
    """Tempo and time signature, carried forward from bar to bar."""

    def __init__(self):
        self.tempo, self.numerator, self.denominator = 120.0, 4, 4

    def read(self, header, invalid: str):
        self.tempo = float(header.get("tempo", self.tempo))
        signature = header.find("time_sign")
        if signature is not None:
            self.numerator = int(signature.get("numerator", self.numerator))
            self.denominator = int(signature.get("duration", self.denominator))
        if not 0 < self.tempo <= 1000 or self.numerator <= 0 or self.denominator <= 0:
            raise ImportFailure(invalid)

    @property
    def bar(self) -> float:
        return self.numerator * 4 / self.denominator * 60 / self.tempo

    def beat_offset(self, beat: int) -> float:
        return beat * 4 / self.denominator * 60 / self.tempo

    def length(self, value: int) -> float:
        return 4 / value * 60 / self.tempo


def read_score(archive: zipfile.ZipFile, too_large: str):
    if archive.getinfo("the_song.dat").file_size > SCORE_LIMIT:
        raise ImportFailure(too_large)
    return ET.fromstring(archive.read("the_song.dat").rstrip(b"\0"))


def bass_track(root):
    """The four- or five-string track named like a bass, else the first such track."""
    candidates = [t for t in root.findall("Tracks/Track") if len(t.findall("Strings/String")) in (4, 5)]
    if not candidates:
        return None
    return next((t for t in candidates if "bass" in t.get("name", "").lower()), candidates[0])


def track_strings(track) -> list:
    """String elements from the lowest sounding string upwards."""
    return sorted(track.findall("Strings/String"), key=lambda s: int(s.attrib["id"]), reverse=True)


def reject(element, words: tuple[str, ...], message: str):
    """Refuse notation this reader would otherwise time incorrectly."""
    names = [key.lower() for key in element.attrib] + [child.tag.lower() for child in element]
    if any(word in name for name in names for word in words):
        raise ImportFailure(message)


def tonelib_metadata(path: Path) -> list[dict]:
    """Catalog details only; never extracts audio or reads notes."""
    with zipfile.ZipFile(path) as archive:
        root = read_score(archive, "ToneLib score exceeds the metadata limit.")
        track = bass_track(root)
        if track is None:
            return []
        tuning = [int(s.attrib["tuning"]) for s in track_strings(track)]
        meter, duration = Meter(), 0
        for bar in root.findall("BarIndex/Bar"):
            meter.read(bar, "Invalid ToneLib timing metadata.")
            duration += meter.bar
        entry = root.findtext("Backing_track1/audio/data_file")
        if not entry or entry not in archive.namelist():
            raise ImportFailure("No embedded backing audio.")
        return [dict(selector="", title=root.findtext("info/name") or path.stem,
                     artist=root.findtext("info/artist") or "", album=root.findtext("info/album") or "",
                     duration=duration, tuning=string_names(tuning), pitches=tuning, format="ToneLib", cover=None, audio_entry=entry)]


def read_tonelib(path: Path, destination: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        root = read_score(archive, "This ToneLib score is too large for the proof of concept.")
        track = bass_track(root)
        if track is None:
            raise ImportFailure("This proof of concept needs a four- or five-string bass track.")
        strings = track_strings(track)
        string_index = {int(s.attrib["id"]): i for i, s in enumerate(strings)}
        notes, beats, duration = read_timeline(root, track, string_index)
        audio_name = extract_audio(archive, root, destination)
    tuning = [int(s.attrib["tuning"]) for s in strings]
    return finish_chart({"title": root.findtext("info/name") or path.stem,
                         "artist": root.findtext("info/artist") or "", "format": "ToneLib",
                         "arrangement": track.get("name", "Bass"), "strings": string_names(tuning),
                         "tuning": tuning, "notes": notes, "beats": beats,
                         "duration": duration, "audio_file": audio_name})


def read_timeline(root, track, string_index: dict[int, int]) -> tuple[list, list, float]:
    headers = root.findall("BarIndex/Bar")
    if not headers:
        raise ImportFailure("The ToneLib file has no bar timing.")
    bars = {bar.attrib["id"]: bar for bar in track.findall("Bars/Bar")}
    notes, beats, last_by_string = [], [], {}
    meter, now = Meter(), 0.0
    for header in headers:
        # Repeat/alternate-ending expansion needs a dedicated timing reader.
        reject(header, ("repeat", "alternate"), "ToneLib repeats are not supported by this first prototype.")
        meter.read(header, "Invalid ToneLib tempo or time signature.")
        beats.extend({"time": now + meter.beat_offset(beat), "bar": beat == 0} for beat in range(meter.numerator))
        bar = bars.get(header.attrib["id"])
        if bar is not None:
            read_bar(bar, now, meter, string_index, notes, last_by_string)
        now += meter.bar
    return notes, beats, now


def read_bar(bar, start: float, meter: Meter, string_index: dict[int, int], notes: list, last_by_string: dict):
    extra_voice = bar.find("Beats")
    if extra_voice is not None and len(extra_voice):
        raise ImportFailure("ToneLib scores with a second voice are not supported yet.")
    elapsed = 0.0
    for beat in bar.findall("Beat"):
        reject(beat, ("tuplet", "dot"), "ToneLib dotted notes and tuplets are not supported yet.")
        value = int(beat.attrib["duration"])
        if value not in BEAT_VALUES:
            raise ImportFailure(f"Unsupported ToneLib beat duration: {value}.")
        length = meter.length(value)
        for element in beat.findall("Note"):
            place_note(element, start + elapsed, length, string_index, notes, last_by_string)
        elapsed += length
    if elapsed > meter.bar + TIMING_TOLERANCE:
        raise ImportFailure("A ToneLib bar exceeds its time signature; this rhythm is unsupported.")


def place_note(element, onset: float, length: float, string_index: dict[int, int], notes: list, last_by_string: dict):
    string = string_index[int(element.attrib["string"])]
    fret = int(element.attrib["fret"])
    if element.get("tied") != "yes":
        note = {"time": onset, "end": onset + length, "string": string, "fret": fret}
        notes.append(note)
        last_by_string[string] = note
        return
    # A tie extends the note already sounding on this string.
    previous = last_by_string.get(string)
    if previous is None or abs(previous["end"] - onset) > TIMING_TOLERANCE:
        raise ImportFailure("A ToneLib tie has no preceding note.")
    if fret not in (0, previous["fret"]):
        raise ImportFailure("A ToneLib tie changes the preceding fret.")
    previous["end"] = onset + length


def extract_audio(archive: zipfile.ZipFile, root, destination: Path) -> str:
    entry = root.findtext("Backing_track1/audio/data_file")
    if not entry:
        raise ImportFailure("The ToneLib song has no embedded backing audio.")
    with archive.open(entry) as source:
        magic = source.read(12)
        suffix = audio_suffix(magic)
        if suffix is None:
            raise ImportFailure("This ToneLib backing audio format is not supported yet.")
        with (destination / ("audio" + suffix)).open("wb") as audio:
            audio.write(magic)
            shutil.copyfileobj(source, audio)
    return "audio" + suffix
