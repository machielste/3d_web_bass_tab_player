# Note technique markers: handoff

Branch `note-technique-markers`. These notes record what the highway shows for each note technique, the designs tried on the way, and what is still open. Read them before changing how notes are drawn.

## Where we landed

Nothing is drawn that the note already shows by itself. Marks are dark ink printed on the note, not text labels floating above it.

| Technique | How it is shown |
|---|---|
| Fret number | Heavy ink digits on the note. Open strings have no number. Digits are set 3 px closer in the atlas (canvas `letterSpacing`, where supported). |
| Open string | A bar across the hand position, with no "0". |
| Slap | ✓ printed after the number. |
| Pop | ↑ printed after the number. |
| Ghost / dead note | × instead of the number. |
| Slapped or popped ghost note | The note keeps its number. The ✓ or ↑ sits on a dark chip, drawn in the string colour (white while the note is playing). The chip takes the same width as an ordinary mark. |
| Palm mute | "PM" after the number. |
| Bend | Curved arrow after the number. Rocksmith flag 0x1000 is imported from SNG. |
| Harmonic | Diamond-shaped note. |
| Pinch harmonic | Diamond plus a star icon on a tab to its right. |
| Pitched slide | The diagonal trail. The sliding head counts the frets it passes. The trail ends on a small tab with the destination fret, unless a note already starts there (±0.1 s) or the destination is an open string. |
| Unpitched slide | The trail ends on an arrow tab: ↗ for higher frets, ↖ for lower ones. |

### Note layout ("C · Edge chip")

A fretted note is one block centred on its fret. It is sized to what it prints:

```
| padding .05 | number | gap .035 | icon slots … | rim .025 |
```

- All sizes are in note-size units (`noteSize(z)`, which grows with distance).
- A note with no marks has a standard width of .44 (`PLAIN_NOTE_WIDTH`), a Rocksmith-like rectangle, whatever its number. It only grows if a number needs more than `.05 + number + .05`. An earlier version sized plain notes to their number (at least .24), which made one-digit notes look square next to notes with marks.
- With a mark, the number sits slightly left of the fret.
- Icon slot widths come from `TECHNIQUE_ICONS[name].width`. A chip slot is `CHIP_WIDTH` (.23).
- Open strings put the × and any marks on a tile at the bar's centre. Harmonic diamonds keep the older layout: number on the diamond, marks on a tab to the right.

The chip is baked into the label atlas once per colour, with names like `slap@#f87989`. There is one chip per string colour plus the playing colour, for both slap and pop. In the 128 × 96 atlas cell it is 55 × 50 px, scaled from the .23 × .21 note size. It is lifted 6 px, because labels float in front of the 3D note and project slightly low. Without the lift, the chip sat flush on the note's bottom edge.

Number widths come from `LabelAtlas.inkWidths`, which is measured with `measureText` when the atlas is built. Tests have no text metrics, so they use an estimate.

## What we tried

Design comparison pages (claude.ai artifacts, private to the owner):

- [Technique Marker Options](https://claude.ai/artifact/B4xun5RV3jm9U756Ev5Eim): rounds 1 to 3.
- [Ghost Glyph Lab](https://claude.ai/artifact/TXxiRjtoyszBNFVXnRuqaN): ghost + slap/pop glyphs.
- [Dark Chip Notes](https://claude.ai/artifact/YBkigGnpE8vGXwvQYMqBZp): chip layouts at frets 5, 7, 12 and 15.

1. **Starting point.** Text labels sat above notes: "SL", a duplicate white number at a slide's target, and "0" on open strings. All of these were removed.
2. **First pass: icons on a side tab.** Ink icons sat on a same-colour tab beside the number. Readable, but notes got much wider, which made them harder to place on the fretboard and hid the notes behind them.
3. **Number on the road**, Rocksmith style, with only the technique on the note. It was tried both as a flat decal and standing up like a domino. Both were much harder to read, so the number stays on the note.
4. **Combined glyphs, round 3.** Variants were × on the mark, Offset × (a small light × on the mark's corner), Dark tab, and Compact (mark inside a slightly wider note). Offset and Compact were liked best. The open goal was bigger marks on a smaller note. Palm-mute combinations are rare on bass and were not a concern.
5. **Ghost Glyph Lab.** Ten ways to merge ghost with slap or pop: × over the mark, × on the lower-right corner, × on the upper-right corner, small dark × beside, thin × with a gap, struck through, hollow mark, × as the foot of the mark, light mark on a dark ×, and dark chip. **The dark chip won**: there are no overlapping icons and it is simpler to design. At the smallest size, the upper-right ×, the dark chip and the hollow mark still read; the overlays blurred first. The merged ✓ in "× as the foot" read like a dagger.
6. **Dark Chip Notes.** Layouts compared were Today, A (chip on today's tab), B (fitted block with an inset chip) and C (chip filling the note's right end). **C was chosen.** C's first version ran the chip right to the note's edge. On the dark road the chip disappeared, so the note looked like it ended early and the mark floated beside it. A thin rim of note colour fixed that.

## Open for later refinement

- **Ghost note with no slap or pop.** It currently shows × instead of the number. The alternative, tried on the Dark Chip Notes page, is the number plus a dark chip holding an ×. That would make "dark chip means ghost" consistent, but plain ghost notes would get wider.
- **Sizes not yet tuned on real songs:** padding .05, gap .035, rim .025, chip .23, digit spacing −3 px, chip mark scale .72. The Dark Chip Notes page has sliders for padding, chip size and digit spacing.
- **Number position.** It sits left of the fret when a mark follows. If that hurts fret reading, an option is to centre the number on the fret and let marks extend right; that makes the note wider.
- **Notes with several icons** (for example slap + bend + PM) still grow one slot per icon. Harmonic diamonds still use a tab.
- **Not imported:** hammer-on, pull-off, tap, vibrato, tremolo and accent.
- **Checks still to do:** only a synthetic slap chart has been viewed in the app, not real songs. The Note techniques legend in the playback sidebar has a new chip entry, but it has not been looked at in a browser.

## Code and tests

- `static/note-techniques.js`: icon drawers, `drawChip`, `chipGlyph`, `noteAppearance` (`label`, `icons`, `chip`, `slideEnd`), and slide landing detection.
- `static/highway.js`: `drawNote` lays out the block, tab, tile and slide end tab. Layout constants are at the top of the file.
- `static/label-batch.js`: atlas icon drawers and `inkWidths`.
- `static/index.html` and `static/style.css`: the Note techniques legend.
- `tabplayer/sng.py`: bend flag import.
- Tests:
  - `tests/note-techniques.test.mjs`
  - `tests/highway-techniques.test.mjs`, which covers note widths, chips, open-string tiles, slides and "no 0"
  - `tests/label-batch.test.mjs`
  - `tests/test_rocksmith.py`
- Run them with `npm.cmd test` and `uv run python -m unittest discover -s tests`.
