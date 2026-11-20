"""Rocksmith 2014 SNG arrangement charts (Windows).

Binary layouts were cross-checked against RS2IR Converter and
RocksmithToolkit (RocksmithToolkitLib/Sng). See THIRD_PARTY.md.
"""

from __future__ import annotations

import bisect
import struct
import zlib

from Crypto.Cipher import AES

from .chart import MAX_FRET, ImportFailure

SNG_KEY = bytes.fromhex("CB648DF3D12A16BF71701414E69619EC171CCA5D2A142E3E59DE7ADDA18A3A30")
MAX_SECTION = 1000000
ABSENT = 255  # The on-disk -1 sentinel for frets and slide targets.

# Note masks (RocksmithToolkitLib/Sng/Constants.cs).
RS_CHORD = 0x02
RS_CHORD_NOTES = 0x01000000
RS_SUSTAIN = 0x2000
RS_SLIDE = 0x0800
RS_SLIDE_UNPITCHED = 0x400000
RS_TECHNIQUES = (
    (0x80, "slap"), (0x0100, "pop"),
    (0x020000 | 0x08, "ghost"),  # single-note mute / chord fret-hand mute
    (0x20, "harmonic"), (0x8000, "pinch_harmonic"), (0x40, "palm_mute"),
    (0x1000, "bend"),  # bend points are skipped; the highway marks the note only
)


def rocksmith_techniques(mask: int, slide: int = ABSENT, unpitched: int = ABSENT) -> dict:
    result = {}
    techniques = [name for flag, name in RS_TECHNIQUES if mask & flag]
    if techniques:
        result["techniques"] = techniques
    for flag, target, name in ((RS_SLIDE, slide, "slide_to"), (RS_SLIDE_UNPITCHED, unpitched, "slide_unpitched_to")):
        # Fret zero is a valid target.
        if mask & flag and target != ABSENT:
            if target > MAX_FRET:
                raise ImportFailure("The Rocksmith chart contains an unsupported slide target.")
            result[name] = target
    return result


class Binary:
    """A bounds-checked little-endian cursor."""

    def __init__(self, data: bytes):
        self.data, self.pos = data, 0

    def skip(self, size: int):
        if size < 0 or self.pos + size > len(self.data):
            raise ImportFailure("The Rocksmith chart is truncated or unsupported.")
        self.pos += size

    def take(self, fmt: str):
        start = self.pos
        self.skip(struct.calcsize("<" + fmt))
        values = struct.unpack_from("<" + fmt, self.data, start)
        return values[0] if len(values) == 1 else values

    def count(self) -> int:
        value = self.take("I")
        if value > MAX_SECTION:
            raise ImportFailure("Invalid Rocksmith chart section size.")
        return value

    def section(self, stride: int):
        """Skip a counted section of fixed-size records."""
        self.skip(self.count() * stride)


def decrypt_sng(data: bytes) -> bytes:
    if len(data) < 28 or struct.unpack_from("<I", data)[0] != 0x4A:
        raise ImportFailure("Unsupported Rocksmith arrangement file.")
    if struct.unpack_from("<I", data, 4)[0] != 3:
        raise ImportFailure("This prototype supports Windows Rocksmith 2014 files (_p.psarc).")
    counter = int.from_bytes(data[8:24], "big")
    plain = AES.new(SNG_KEY, AES.MODE_CTR, nonce=b"", initial_value=counter).decrypt(data[24:])
    return zlib.decompress(plain[4:])


def parse_sng(data: bytes, string_count: int = 4) -> tuple[list, list]:
    """Full-difficulty notes and the beat grid, in file order of the sections."""
    reader = Binary(decrypt_sng(data))
    beats = read_beats(reader)
    difficulties = read_phrase_difficulties(reader)
    chords = read_chords(reader)
    chord_notes = read_chord_notes(reader)
    skip_vocals(reader)
    iterations = read_phrase_iterations(reader, difficulties)
    reader.section(16)
    for _ in range(reader.count()):
        reader.skip(4)
        reader.section(4)
    for stride in (260, 260, 8, 8, 88):
        reader.section(stride)
    levels = {}
    for _ in range(reader.count()):
        difficulty = reader.take("I")
        for stride in (28, 12, 20, 20):
            reader.section(stride)
        notes = []
        for _ in range(reader.count()):
            notes.extend(read_note(reader, chords, chord_notes, string_count))
        for _ in range(3):
            reader.section(4)
        levels[difficulty] = notes
    if not levels:
        raise ImportFailure("The Rocksmith bass arrangement has no chart levels.")
    return full_difficulty_notes(levels, iterations), beats


def read_beats(reader: Binary) -> list[dict]:
    beats = []
    for _ in range(reader.count()):
        time, _measure, beat = reader.take("fhh")
        reader.skip(8)
        beats.append({"time": time, "bar": beat == 0})
    return beats


def read_phrase_difficulties(reader: Binary) -> list[int]:
    """The maximum authored difficulty of each phrase."""
    difficulties = []
    for _ in range(reader.count()):
        reader.skip(4)
        difficulties.append(reader.take("I"))
        reader.skip(36)
    return difficulties


def read_chords(reader: Binary) -> list[tuple]:
    """Chord templates: one fret per string, 255 where a string is not played."""
    chords = []
    for _ in range(reader.count()):
        reader.skip(4)
        chords.append(reader.take("6B"))
        reader.skip(62)
    return chords


def read_chord_notes(reader: Binary) -> list[tuple]:
    """Per-string masks and slide targets for chords that carry techniques."""
    chord_notes = []
    for _ in range(reader.count()):
        masks = reader.take("6I")
        reader.skip(6 * (32 * 12 + 4))  # fixed-size per-string bend arrays
        slides = reader.take("6B")
        unpitched = reader.take("6B")
        reader.skip(12)  # per-string vibrato
        chord_notes.append((masks, slides, unpitched))
    return chord_notes


def skip_vocals(reader: Binary):
    vocals = reader.count()
    reader.skip(vocals * 60)
    if vocals:
        for stride in (32, 144, 44):
            reader.section(stride)


def read_phrase_iterations(reader: Binary, difficulties: list[int]) -> list[tuple]:
    iterations = []
    for _ in range(reader.count()):
        phrase, start, end = reader.take("Iff")
        reader.skip(12)
        if phrase >= len(difficulties):
            raise ImportFailure("Invalid Rocksmith phrase reference.")
        iterations.append((start, end, difficulties[phrase]))
    return iterations


def read_note(reader: Binary, chords: list, chord_notes: list, string_count: int) -> list[dict]:
    """One SNG note record: a single note, or every sounding string of a chord."""
    mask = reader.take("I")
    reader.skip(8)
    time = reader.take("f")
    string, fret = reader.take("BB")
    reader.skip(2)
    chord = reader.take("I")
    techniques_id = reader.take("I")
    reader.skip(18)  # phrase IDs, fingerprints and linked-note indices
    slide, unpitched = reader.take("BB")
    reader.skip(7)  # fingering, tap, pick, slap/pluck values and vibrato
    sustain = reader.take("f")
    reader.skip(4)
    reader.section(12)  # bend points; the mask's bend flag is enough to mark the note
    details = None
    if mask & RS_CHORD:
        if chord >= len(chords):
            raise ImportFailure("Invalid Rocksmith chord reference.")
        positions = enumerate(chords[chord])
        if mask & RS_CHORD_NOTES:
            if techniques_id >= len(chord_notes):
                raise ImportFailure("Invalid Rocksmith chord technique reference.")
            details = chord_notes[techniques_id]
    else:
        positions = [(string, fret)]
    notes = []
    for string, fret in positions:
        if string >= string_count or fret == ABSENT:
            continue
        note_mask, note_slide, note_unpitched = mask, slide, unpitched
        length = max(0, sustain)
        if details is not None:
            per_string = details[0][string]
            note_mask |= per_string
            note_slide, note_unpitched = details[1][string], details[2][string]
            # SNG stores the longest chord sustain, plus a flag for which
            # strings sustain; it has no per-string durations.
            if not per_string & RS_SUSTAIN:
                length = 0
        note = {"time": time, "end": time + length, "string": string, "fret": fret}
        note.update(rocksmith_techniques(note_mask, note_slide, note_unpitched))
        notes.append(note)
    return notes


def full_difficulty_notes(levels: dict[int, list], iterations: list[tuple]) -> list:
    # Select the maximum authored difficulty separately for each phrase. Lower
    # levels can contain different notes and must never be unioned into it.
    iterations.sort()
    starts = [i[0] for i in iterations]
    notes = []
    available = sorted(levels)
    for difficulty, candidates in levels.items():
        for note in candidates:
            index = bisect.bisect_right(starts, note["time"]) - 1
            desired = iterations[index][2] if index >= 0 else available[-1]
            selected = max((level for level in available if level <= desired), default=available[0])
            if difficulty == selected:
                notes.append(note)
    return notes
