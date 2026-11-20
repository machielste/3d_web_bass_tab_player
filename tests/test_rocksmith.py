"""Encrypted SNG fixtures exercise the real binary reader, without song assets."""
import struct
import unittest
import zlib

from Crypto.Cipher import AES

from tabplayer.chart import ImportFailure
from tabplayer.sng import parse_sng


def sng_note(*, mask=0x00800000, time=1, string=0, fret=5, sustain=1,
             slide=255, unpitched=255, chord=0xFFFFFFFF, details=0xFFFFFFFF, bends=()):
    record = bytearray(67)
    struct.pack_into('<I', record, 0, mask)
    struct.pack_into('<fBB', record, 12, time, string, fret)
    struct.pack_into('<II', record, 20, chord, details)
    struct.pack_into('<7BhffI', record, 46, slide, unpitched, 255, 255, 0, 255, 255,
                     0, sustain, 0, len(bends))
    return bytes(record) + b''.join(struct.pack('<ffhBB', t, step, 0, 0, 0) for t, step in bends)


def chord_details(masks, slides=(255,) * 6, unpitched=(255,) * 6):
    return (struct.pack('<6I', *masks) + bytes(6 * 388)
            + bytes(slides) + bytes(unpitched) + bytes(12))


def make_sng(notes, *, chords=(), details=(), levels=None, iterations=()):
    def section(records):
        return struct.pack('<I', len(records)) + b''.join(records)

    data = section([struct.pack('<fhhII', 0, 0, 0, 0, 1)])  # beats
    data += section([struct.pack('<4BII32s', 0, 0, 0, 0, 1, 1, b'phrase')])
    data += section([bytes(4) + bytes(frets) + bytes(62) for frets in chords])
    data += section(details) + section([])  # chord techniques, vocals
    data += section([struct.pack('<Iff3I', 0, start, end, 0, 0, 0) for start, end in iterations])
    data += section([]) * 7  # extra info, linked difficulties, actions/events/tones/DNA/sections
    levels = levels if levels is not None else {0: notes}
    records = [struct.pack('<I', difficulty) + section([]) * 4 + section(events) + section([]) * 3
               for difficulty, events in levels.items()]
    data += section(records)
    key = bytes.fromhex('CB648DF3D12A16BF71701414E69619EC171CCA5D2A142E3E59DE7ADDA18A3A30')
    iv = bytes(range(16))
    packed = struct.pack('<I', len(data)) + zlib.compress(data)
    encrypted = AES.new(key, AES.MODE_CTR, nonce=b'', initial_value=int.from_bytes(iv, 'big')).encrypt(packed)
    return struct.pack('<II', 0x4A, 3) + iv + encrypted


class RocksmithTechniqueTests(unittest.TestCase):
    def test_single_notes_and_combined_techniques(self):
        flags = [(0x80, ['slap']), (0x100, ['pop']), (0x20000, ['ghost']),
                 (0x20, ['harmonic']), (0x8000, ['pinch_harmonic']), (0x40, ['palm_mute']),
                 (0x1000, ['bend']), (0x80 | 0x20000 | 0x40, ['slap', 'ghost', 'palm_mute'])]
        notes, beats = parse_sng(make_sng([sng_note(mask=0x800000 | flag, time=i)
                                          for i, (flag, _) in enumerate(flags)]))
        self.assertEqual([n['techniques'] for n in notes], [names for _, names in flags])
        self.assertEqual(notes[-1]['end'], 8)
        self.assertEqual(beats, [{'time': 0, 'bar': True}])

    def test_plain_and_ignored_notes_are_not_ghosts_and_bend_data_stays_aligned(self):
        notes, _ = parse_sng(make_sng([sng_note(mask=0x800000 | 0x40000, bends=[(0, 1)]),
                                       sng_note(time=2, fret=9)]))
        self.assertEqual(notes, [dict(time=1, end=2, string=0, fret=5),
                                 dict(time=2, end=3, string=0, fret=9)])

    def test_slides_in_both_directions_and_to_open_string(self):
        notes, _ = parse_sng(make_sng([sng_note(mask=0x800800, slide=12),
                                       sng_note(mask=0x800800, fret=12, slide=0),
                                       sng_note(mask=0xC00000, unpitched=2)]))
        self.assertEqual([n.get('slide_to') for n in notes], [12, 0, None])
        self.assertEqual(notes[2]['slide_unpitched_to'], 2)

    def test_missing_slide_sentinels_and_unflagged_values_are_not_slides(self):
        notes, _ = parse_sng(make_sng([sng_note(mask=0xC00800), sng_note(slide=0, unpitched=0)]))
        self.assertTrue(all('slide_to' not in n and 'slide_unpitched_to' not in n for n in notes))
        with self.assertRaisesRegex(ImportFailure, 'slide target'):
            parse_sng(make_sng([sng_note(mask=0x800800, slide=37)]))

    def test_chord_techniques_are_per_string_and_inherit_chord_mutes(self):
        detail = chord_details([0x2000 | 0x80 | 0x800, 0x20, 0x2000 | 0x400000 | 0x100, 0, 0, 0],
                               slides=(9, 255, 255, 255, 255, 255),
                               unpitched=(255, 255, 0, 255, 255, 255))
        notes, _ = parse_sng(make_sng([sng_note(mask=0x01000002 | 0x40, chord=0, details=0, sustain=2)],
                                      chords=[(5, 7, 9, 255, 255, 255)], details=[detail]))
        self.assertEqual(notes, [
            dict(time=1, end=3, string=0, fret=5, techniques=['slap', 'palm_mute'], slide_to=9),
            dict(time=1, end=1, string=1, fret=7, techniques=['harmonic', 'palm_mute']),
            dict(time=1, end=3, string=2, fret=9, techniques=['pop', 'palm_mute'], slide_unpitched_to=0)])
        notes, _ = parse_sng(make_sng([sng_note(mask=0x0A, chord=0)], chords=[(0, 3, 255, 255, 255, 255)]))
        self.assertEqual([n['techniques'] for n in notes], [['ghost'], ['ghost']])

    def test_invalid_chord_references_are_reported(self):
        for event in [sng_note(mask=2, chord=7), sng_note(mask=0x01000002, chord=0, details=3)]:
            with self.subTest(event=event), self.assertRaisesRegex(ImportFailure, 'reference'):
                parse_sng(make_sng([event], chords=[(5, 7, 255, 255, 255, 255)]))

    def test_five_string_filter_and_phrase_difficulty_preserve_techniques(self):
        low = sng_note(mask=0x800080, string=4)
        high = sng_note(mask=0x800100, string=4)
        notes, _ = parse_sng(make_sng([], levels={0: [low], 1: [high]}, iterations=[(0, 10)]), 5)
        self.assertEqual(notes[0]['techniques'], ['pop'])
        self.assertEqual(notes[0]['string'], 4)
        notes, _ = parse_sng(make_sng([high]))
        self.assertEqual(notes, [])

    def test_truncated_chord_techniques_are_rejected(self):
        with self.assertRaises(ImportFailure):
            parse_sng(make_sng([], details=[bytes(100)]))


if __name__ == '__main__':
    unittest.main()
