"""The normalized chart every importer produces.

The string index is always zero for the lowest sounding string.
"""

from __future__ import annotations

import math

CHART_VERSION = 2
MAX_FRET = 36
NOTE_NAMES = ("C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B")
AUDIO_MAGIC = ((b"fLaC", ".flac"), (b"RIFF", ".wav"), (b"OggS", ".ogg"))


class ImportFailure(ValueError):
    """A file is unsupported or cannot be read safely."""


def string_names(pitches: list[int]) -> list[str]:
    return [NOTE_NAMES[pitch % 12] for pitch in pitches]


def audio_suffix(magic: bytes) -> str | None:
    """The file extension for embedded audio, from its first bytes."""
    return next((suffix for signature, suffix in AUDIO_MAGIC if magic.startswith(signature)), None)


def finish_chart(chart: dict) -> dict:
    chart["chart_version"] = CHART_VERSION
    notes = chart["notes"]
    if not notes:
        raise ImportFailure("The selected bass track contains no notes.")
    for note in notes:
        timed = all(math.isfinite(note[key]) for key in ("time", "end")) and 0 <= note["time"] <= note["end"]
        if not timed or not 0 <= note["fret"] <= MAX_FRET:
            raise ImportFailure("The file contains invalid or unsupported note positions.")
    notes.sort(key=lambda n: (n["time"], n["string"], n["fret"]))
    chart["duration"] = max(chart["duration"], max(n["end"] for n in notes))
    for note in notes:
        note["time"] = round(note["time"], 6)
        note["end"] = round(note["end"], 6)
    return chart
