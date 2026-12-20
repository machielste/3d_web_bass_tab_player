# Tab Player

Play bass along with a recording on a local 3D note highway. The library
opens native BassTab projects, generated ToneLib songs and Windows Rocksmith
2014 bass arrangements. Playback works independently of the transcriber.

The sibling transcriber adds three workflows.

- [New transcription](#new-transcription) turns a recording into a playable
  project, optionally followed by an AI pass over the whole song.
- [AI Overhaul](#ai-overhaul) starts from an existing version in the library.
- [Review and revise](#review-and-revise-songs) lets you leave comments while
  playing and ask Claude to apply corrections.

See [requirements and privacy](#requirements-and-privacy) before starting a pass.

## Run

Double-click **Start Player.cmd**. It opens the player in your default browser.
Choose **Open song**, then select a ToneLib `.song`, Windows Rocksmith 2014
`_p.psarc` or BassTab `.basstab` file. The bass arrangement is selected automatically.

The launcher requires [uv](https://docs.astral.sh/uv/) and Node.js/npm, already
available on the development machine. The first launch downloads dependencies
and the vgmstream audio decoder. Subsequent launches use the local copies.
Leave the launcher window open while playing; Ctrl+C stops the server.

The app opens to the song library. Choose **Song folders → Browse…**, select a
folder and click **Add folder**. You can also paste a folder path. Add as many
folders as you need; subfolders are included and overlapping paths are deduplicated.
Songs appear during the first background scan. Later launches open the saved
catalog immediately and check for new or changed files in the background.

Search by song, artist, album or tuning (for example `EADG`). Search matches word
prefixes. Click a column heading to sort by title, artist, tuning, release year,
length or **Created**, and click it again to reverse the order. Created is the
date the file was made, so a song you just transcribed comes first; a file copied
from elsewhere counts from when it last changed. Filter by source format, or tick **Favorites
only**. Use the heart on a song row to add or remove it from favorites. Choose
**Import favorites…** and pick your Rocksmith profile, the `*_PRFLDB` file in
`Steam\userdata\<id>\221680\remote`, to copy its in-game favorites. A JSON song
list also works; SongKeys are matched first, then title and artist. The import
only adds favorites and reports songs it could not match. Click a row or
use ↑/↓ to select it. The selected song previews after a short delay; the
checkbox turns automatic previews off. Press Enter, double-click a row, or use
**Play song** to open its chart. **Library** returns to browsing and pauses the
song. **Open song** still opens a single file using the Windows file picker.

The play screen gives the highway the full window height, with song information,
tuning and controls in a narrow left sidebar. In narrow portrait windows the
controls move below the highway. **More → Open song…** opens another file.
Play/pause: the circular button or Space. Drag the timeline to seek; the curved
arrow restarts the song. **Fullscreen** or F toggles fullscreen, and Escape exits.
All playback is at the original speed. If a browser blocks automatic audio,
press Play once. Use a recent Chromium browser with WebGL 2 support.

For development:

```powershell
uv sync
npm.cmd install --ignore-scripts
uv run python server.py --no-browser
```

Open the printed loopback URL. `--port 8766` selects a different port. For test
sessions, `--file "C:\path\to\song.song"` preloads a file without a picker.

## Build a portable ZIP

On Windows x64, double-click **Build Portable.cmd**. On Linux x86_64, run
`uv run --locked --group build python scripts/build_portable.py` from the project
root. Build on the same OS as the ZIP you want, with [uv](https://docs.astral.sh/uv/)
and Node.js/npm installed. The first build downloads the locked Python build
dependencies and, if missing, the vgmstream decoder. Each build installs Three.js
from `package-lock.json` and packages the current working tree, including
uncommitted changes.

The result is `dist/TabPlayer-0.1.0-windows-x64.zip` or
`dist/TabPlayer-0.1.0-linux-x64.zip` (version comes from `pyproject.toml`).
Windows users extract the folder and double-click **Start Player.cmd**. Linux
users extract it and run `./start-player.sh` (or `./TabPlayer`). The Linux build
includes the Linux executable, Python runtime, browser assets, static audio
decoder and third-party notices. Linux builds require Linux x86_64; Windows builds
require Windows x64. Playback needs a recent Chromium browser with WebGL 2.
Python, Node.js, uv and internet access are not needed on the recipient's computer.

The portable library and audio cache live in `.data/` and `.cache/` beside
the launcher. Keep the executable and `_internal/` together. No personal
library, song files or development cache is included in a build. To update, stop
the player, extract the new ZIP into another folder, then copy `.data/` and,
optionally, `.cache/` from the previous copy. Song paths must still exist.

Before publishing the ZIP, the build extracts and launches it from an unrelated
working directory with development tools removed from PATH. It checks the empty
catalog, browser assets, a generated song import, audio seeking, library scan and
search, the bundled preview decoder and persistence across restart. Failed builds
leave an existing ZIP intact. Temporary build files are removed automatically;
`build/` and `dist/` are ignored by Git.

For a terminal build without the double-click launcher's final pause:

```powershell
uv run --locked --group build python scripts/build_portable.py
```

## Scope

- Four- and five-string generated ToneLib bass projects with embedded FLAC, WAV,
  or Ogg backing audio. Bar-level tempos, time signatures and tied durations are
  retained. General ToneLib compatibility is not yet claimed: second voices,
  repeats, dotted notes, tuplets and audio alignment edits are outside this POC.
- BassTab `.basstab` projects from the bass transcriber, schema versions 1 and 2:
  a ZIP with four- or five-string notes in seconds and the original FLAC. They show
  the same techniques as Rocksmith songs and play without the transcriber.
  Version 2 adds hammer-ons and pull-offs, shown as H and P on the note the
  fretting hand sounds (open strings included), and slides whose trail bends
  where they wait, arrive early, hold or turn back. An unpitched slide can also
  hold or move between frets first; its trail then leaves the last of them and
  ends on an arrow in the direction of that last stretch, never on a fret
  number. Review versions may use all of these over a version 1 project. The library
  reads only their manifest while scanning. The format is described in the transcriber's
  `docs/basstab-format.md`. `tests/fixtures/basstab_contract.json` is the same
  file in both repositories.
- Windows Rocksmith 2014 archives with a bass arrangement. The full authored
  difficulty is chosen per phrase. Slap (S), pop (P), ghost/dead notes (×),
  harmonics (H), pinch harmonics (PH) and palm mute (PM) are displayed, including
  per-string chord techniques. Pitched (SL) and unpitched (US) slides follow
  diagonal sustain trails; the moving head follows the fret path during playback
  and seeking. Pitched trails show their destination fret, while unpitched trails
  end with a direction arrow. **Note techniques** in the sidebar explains the
  markers. Other techniques, such as bends, remain ordinary notes/sustains.
  SNG stores the longest chord sustain and which strings sustain, rather than
  individual string durations. Previously prepared charts refresh on their next
  library play or file import. ToneLib technique support is unchanged.
- A perspective fitted to a user-traced Rocksmith reference, with a finite,
  four-fret blue corridor. Notes and their labels fade in beyond its end. The
  lowest string is at the top (EADG or BEADG). A typical six-beat road preview is
  bounded to 2.6–3.8 seconds, plus a short transparent emergence region. The
  orientation and field of view stay fixed. Faint absolute fret lanes continue
  on both sides, while the blue guide shows upcoming hand changes arriving with
  the music. The camera follows independently with a small dead zone. Notes,
  including open-string bars, keep their own positions through a shift. There
  is no dynamic zoom, and seeking restores the local hand position immediately.
  The current hand-position timeline is inferred from note groups.
  Travel speed is chosen once from the song's beat map. The audio stays at its
  original speed and notes reach the strike plane at their authored timestamps.
- A persistent, local SQLite song library. The index reads metadata without
  decoding backing audio or loading note charts. One preferred bass arrangement
  per song is listed, including multiple songs inside a Rocksmith pack. Alternate
  arrangements and duplicate song versions in different files are not merged.
  ToneLib library durations currently come from the score timing.
- A virtual list with 100-row API pages, at most eight cached pages in the
  browser, and album art loaded on demand. Stable result snapshots keep the list
  from shuffling as a scan adds songs. Background refresh preserves the top
  visible song and selection. Search uses SQLite FTS; scans use one worker and
  unchanged files are identified by path, size, modification time and index version.
- Rocksmith previews use the embedded preview bank when present; otherwise a
  short excerpt of the backing track is decoded. ToneLib previews extract the
  embedded compressed backing audio and decode only the excerpt. A separate
  preview player never advances the highway. Full-song preparation takes priority
  over queued previews; obsolete preview selections are skipped.
- Playback and library browsing are local. Manually selected files go to the
  loopback server on this computer. Original song files stay intact. Optional
  AI passes and spoken comments use [online services](#requirements-and-privacy).

Folder choices and the catalog live in `.data/library.sqlite3`. **Rescan now**
checks for changes; automatic checks also run at startup and every five minutes.
Unavailable folders retain their songs with playback disabled. Removing a folder
only removes it from the library. Unsupported files are isolated and listed in
the folder dialog. General ToneLib parsing limits above still apply at playback.

Prepared charts and extracted/decoded audio are cached under `.cache/songs/`.
Rocksmith audio is cached as WAV. Warm indexed playback uses the saved chart key
without re-uploading or hashing the archive. The first play of an uncached song
still needs preparation. Artwork and up-to-30-second WAV previews are cached
under `.cache/library/`. Soft budgets are 64 MiB for art, 256 MiB for previews,
and 4 GiB for full-song audio; assets used in the last ten minutes are protected.
Cleanup runs when new assets are created, at most once per 30 seconds. All local
state, generated files, `.tools/`, `.venv/` and `node_modules/` are ignored by Git.

## Review and revise songs

With the sibling **bass transcriber** project (`transcriber_v3`) installed, songs
can be corrected while you play them. Pause anywhere, say what is wrong, and an
AI pass can make a new version. **Revise with AI** uses Claude for comments,
even when Astra made the whole-song pass. If the transcription already plays
well, you can skip revisions.

1. Open a song from the library. A **Review** panel appears in the playback
   sidebar. For a Rocksmith or ToneLib song, your first comment makes a personal
   copy; see below.
2. Press **C** (or **Comment here**). The song pauses, and the browser listens
   while you speak, for example "the fill before the chorus should be an octave
   lower" or "play this riff around the fifth fret every time it comes back".
   Edit the text if needed and press Enter. Esc cancels. Playback resumes where
   it paused. Comments appear in the panel and as yellow ticks under the
   timeline. Click a time to listen again from just before it.
3. Add as many comments as you like, then choose **Revise with AI**. Its progress
   shows in the panel, and you can keep listening meanwhile.
4. When the pass finishes, choose **Listen to vN**. The new version opens at the
   same moment. Changes you asked for have a magenta rim and magenta ticks under
   the timeline. Fixes Claude made on its own are green, including applying your
   comment beyond the place you named, and are listed under **Fixed on my own**
   with where and why. **[** and **]** (or **,** and **.**) jump between changes.
   Each comment shows the AI's reply. A question from the AI means nothing was
   changed for that comment yet, and the comment stays pending.
5. Pick any earlier version from the version list. A new pass always starts from
   the version you are viewing. Opening the song from the library continues at
   its newest version.
6. **Instructions for Claude**, at the bottom of the Review panel, holds the
   standing instructions sent with every pass, for every song. They decide how
   freely Claude fixes things beyond your comments. By default it applies your
   requests across the whole song and fixes obvious transcription and fingering
   problems on its own. Add lines such as "be aggressive about ghost notes",
   "prefer positions 5–9" or "leave the slap section alone". **Reset to
   default** restores the built-in text.

Passes can also mark ghost notes, slap, pop, palm mutes, harmonics, hammer-ons,
pull-offs and slides, including slides that wait, arrive early or scoop back,
and slides that hold a fret before trailing off without a target pitch.
**Cancel this pass** stops a running one; nothing is saved unless a pass finishes.
**Save v3 as a file** downloads the version you are viewing as a `.basstab` of its
own, with the recording.

### Where your versions are

Original files are never modified, and playing, searching or looking at the panel
creates nothing.

- A `.basstab` keeps its versions in `<song>.basstab.review` beside it: one small
  file of notes per version, over the project's own recording.
- For a Rocksmith song, a ToneLib song or a `.basstab` in a read-only folder, the
  first comment makes a personal native copy in `.data/projects`. It has the same
  notes, times, techniques and full recording. **Back up that folder** with the rest
  of `.data`: it holds your edits. The library still shows one entry, with its id
  and favorite, and opens your copy.
- A ToneLib song you reviewed before takes its versions, comments and pins along.
  The old `.review` folder stays as it was. If it cannot be converted exactly, the
  old review stays in use.
- If the original file moves, the copy follows it. If it is deleted, the library
  lists your copy instead. If its contents change, you keep playing your copy and
  the panel asks whether to keep it or start again from the changed file. The old
  copy stays on disk either way.
- Copies inherit what the importers cannot read; for Rocksmith, see **Scope**.

Library scans skip `.review` folders and personal copies.

### AI Overhaul

**AI Overhaul…**, below **Play song** in the library, goes over a whole song without
comments. A valid changed score becomes a new version. The dialog initially
selects the newest version and the first available agent, with Astra first.
Check the agent, the inputs it receives and the starting version before you
start. Use **Anything to pay attention to?** for a request about this pass.

- **GPT-6.3 Astra** (the default, through the Codex CLI) hears excerpts it
  chooses from the recording and any available bass stem. A whole song
  takes about 5–10 minutes. Give it a **Cover video**, a YouTube link or a file (MP4,
  MKV, WebM, MOV, M4V or AVI; **Browse…** or paste the path), and it also looks at
  stills it takes from the video. A link is downloaded on this computer for the pass,
  at up to 1080p with the highest frame rate available; see the transcriber's README
  for what that needs. That helps with fingering in the tricky parts of a hard song
  when the cover clearly shows the player's hands; for an obvious part it adds little.
  The stills are sent like the excerpts, and the pass's copy of the video is deleted
  afterwards.
- **Claude** reads the notes and numbers measured from the recording. It can
  neither hear nor watch, so its pass leaves a cover video out.

Either makes mistakes, so check the result by playing it.

The pass runs in the background. Close the dialog and play something else; a line at
the top of the library shows its progress and result. Each song has at most one pass
at a time, and **Cancel** stops it. A pass that fails, is cancelled or finds nothing to
change leaves your versions as they were. For a new version, the dialog and the
Review panel show what changed. **Worth checking by ear** lists places the
agent flagged as uncertain. Click a time to listen. The result dialog also
reports how many score lines could not be applied. Comment on the result as
on any other version. Overhauls preserve pinned notes.

**Standing instructions for every overhaul** are separate from the instructions for
comment passes. New transcription shows and edits the same ones. Edits you have not
saved yet are saved when you start a pass.

**Use another agent that can hear or watch** prepares a local folder with the
score, reference copy, recording, instructions and beat times when available.
The prompt points to an available stem or local cover video and retains a
cover link as a link. Give the agent access to the folder and media yourself.
Choose **Read the result** after the agent edits `score.txt` and writes
`report.json`.

### New transcription

1. Choose **＋ New transcription** in the library and browse for a recording
   or paste its path. MP3, FLAC, WAV, Ogg and M4A are supported.
2. Select the bass you intend to play. The initial setting is four-string
   EADG with Combined fingering. Four-string drop D (DADG) and five-string
   BEADG are also available. Tuning stays fixed in every version. If you
   want the low D in its recorded octave, choose DADG or BEADG. With EADG
   the draft omits pitches below E1 and the AI may adapt them up an octave.
3. Check **Then**. The first available choice is selected in order of
   Astra, Claude, then **Nothing, version 1 only**. Running a pass counts
   against that account's allowance. A failed pass keeps V1 without trying
   another agent.
4. For one song, use **Anything to pay attention to?**. The standing
   instructions apply to every overhaul. With Astra you can add a cover
   file or link. If the live arrangement differs, say which details to take
   from the video, such as right-hand technique or position on the neck.
5. Choose **Transcribe**. You can close the dialog and follow progress at the
   top of the library. One transcription runs at a time.

The transcriber adds a new run under its `outputs` folder, which the player
adds to the library if needed. MuScriptor transcribes the separated bass.
The playable V1 project contains the original mix and the fingered draft.
A whole-song pass that changes the score creates V2. **Cancel** after V1
stops the AI pass and keeps the project. **Play** opens the latest available
version. **What changed** shows the overhaul result when there was a pass.

If a version fails to open, the player can fall back to the original chart.
Check the version in Review. For draft warnings about excluded pitches or
chords, see `*.bass.debug.json` in the run folder. The player currently omits
these warnings from the completion message.

### Requirements and privacy

Open songs from the library to review them. **Open song** is playback only.
Install the transcriber with its own `.venv` beside this project as
`..\transcriber_v3`. Set `TAB_PLAYER_TRANSCRIBER` to its project folder for
a different location or a portable player.

| Operation | Additional requirements |
|---|---|
| New transcription, including V1 alone | FFmpeg, CUDA GPU and the transcriber's models. Follow the transcriber README for setup and model access. |
| Astra overhaul | Codex CLI (`codex`) signed in with ChatGPT. Uses your Codex allowance. For linked covers, check the transcriber's yt-dlp and JavaScript runtime requirements. |
| Claude overhaul or **Revise with AI** | Claude Code (`claude`) installed and signed in. Uses your Claude account. |
| Spoken comments | Chrome or Edge with microphone access. You can always type instead. |
| Personal copy from another format | FFmpeg for audio conversion. |

Local playback, browsing and copying keep your music on this computer.
First-time setup and model downloads require network access. Chrome and
Edge use an online speech service for spoken comments.

A Claude pass sends text, score information and requested audio measurements
to Anthropic through Claude Code. The audio stays local. An Astra pass sends
the score, instructions, selected excerpts of the recording and available
bass stem, and any cover stills it inspects to OpenAI through Codex. For a
linked cover the transcriber contacts the video site and downloads the
video locally. Check the transcriber README for session files and settings.

## Project layout

- `server.py` — entry point; everything else lives in the `tabplayer/` package:
  - `app.py` (startup), `web.py` (HTTP API and file serving), `paths.py`
  - `chart.py` (the normalized chart), `basstab.py`, `tonelib.py`, `psarc.py`,
    `sng.py`, `rocksmith.py` (importers), `charts.py` (prepared-song cache)
  - `catalog.py` (library database and search), `scanner.py` (folder
    indexing), `favorites.py` (favorites import), `media.py` (previews and
    play jobs), `review.py` (bridge to the transcriber's review engine),
    `projects.py` (personal copies of edited songs)
- `static/` — the browser UI as plain ES modules, no build step:
  - `app.js` (player view and transport), `highway.js` with `timeline.js`,
    `label-batch.js`, `screen-lines.js`, `note-techniques.js` (3D rendering)
  - `library.js` with `song-row.js`, `song-preview.js`, `song-folders.js`,
    `virtual-list.js`, `api.js` (library view)
  - `review.js` (comments, speech input, versions and change highlights)
  - `overhaul.js` (whole-song passes and the background job line),
    `transcribe.js` (new songs from recordings)
  - `render-loop.js`, `playback-clock.js`, `render-resolution.js`,
    `render-stats.js`, `frame-diagnostics.js` (frame pacing and diagnostics)
- `tests/` — Python (`unittest`) and JavaScript (`node --test`) suites.
- `scripts/` — launcher, portable build and its checks, calibration tools.

## Verify

```powershell
uv run python -m unittest discover -s tests -v
npm.cmd test
uv run python scripts/benchmark_library.py
```

The automated checks cover timing, ties, string order, authored difficulty
selection, byte-range seeking, hand-shift continuity, catalog persistence,
incremental scans, overlapping/unavailable folders, stable paging, cache reuse,
preview priority/cancellation and virtual-list bounds. The benchmark measures
local catalog API latency with the server running. Real-file
and browser checks are documented in `VALIDATION.md`.

The performance overlay is off by default. Tick **Show performance debug
overlay** in the library to show it during playback, with **Save timing report**
and the **Raw audio clock** comparison; the choice is saved in this browser.
The overlay counts animation callbacks, not frames
actually presented by the display. It shows p95/p99/maximum frame intervals,
late frames relative to the observed refresh cadence, repeated media times,
clock-step jitter, CPU submission, and drawing-buffer size. A high callback
rate can coexist with long gaps or repeated note positions. Diagnostics stay
local. Open `/benchmark.html` for a repeatable dense
five-string workload. Run it with the tab visible, then repeat while resizing
or using another browser window. Compare frame intervals and CPU time as well
as FPS; CPU submission does not measure GPU execution.

The renderer batches labels into an atlas, allocates visible-note capacity at
song load, and redraws paused scenes only when needed. Resize requests share the
playback animation callback. **Rendering resolution** in the playback sidebar
defaults to **100% · Native**, matching the current display's pixel density.
Resizing, moving between monitors with different scaling, browser zoom, and
returning to the tab refresh the canvas even while paused. **150%** and **200%**
render at 1.5× or 2× native width and height for supersampling; 200% draws four
times as many pixels, so it requires more GPU work. The setting is saved in this
browser. Actual buffer dimensions and any GPU size limit appear below it and in
the timing report. Fixed modes never reduce resolution in response to stutter.

Strings, fret markers, background fret lanes and highway rails are drawn as
triangle-based line meshes. Their widths are defined in CSS pixels, so increasing
rendering resolution adds samples while preserving their apparent thickness.
The line centres still follow the 3D perspective and hand shifts. Front-board
lines use 1.25 px, background lanes 1 px and blue highway rails 1.5 px; colour,
opacity and distance fog retain their existing roles. Moving rails reuse their
position buffer during playback. These are camera-facing ribbons with controlled
screen width, rather than solid tubes with a fixed thickness in world units.

**Performance · Adaptive** retains the earlier two-million-pixel / 1.75 density
cap and can reduce resolution after sustained missed frames, restoring it
gradually during stable playback. Choose it when GPU headroom matters more than
sharpness. Resolution does not change camera geometry or audio timing. Browser
scheduling, GPU contention and power-saving policies can still interrupt frames.

Highway motion interpolates the media clock along the animation-frame timeline
and gently reconciles small timing errors. It resets on seeks, pause, buffering,
song changes and visibility changes, and bounds the visual estimate to within
40 ms of the observed media time at normal speed. Audio playback is unchanged.
This removes clock-step jitter; it cannot replace frames the browser does not
deliver or present.

While diagnosing a stuttering song, toggle **Raw audio clock** in the overlay
to compare the old timing with smoothed timing during the same playback. The
moving dot is an independent CSS timing reference. **Save timing report** saves
the most recent 4,096 frame samples, transport/focus events, and available
long-task/long-animation-frame script attribution as local JSON. Nothing is
uploaded. Save the report while the problem is occurring. Browser performance
entries and callback counts do not directly measure physical presentation.

## Offline perspective calibration

The image-analysis packages are optional and never imported during playback:

```powershell
uv run --group calibration python scripts/calibrate_highway.py original.png lines.png --color EA3FF7 --output docs/highway-reference.json
```

The script isolates new magenta strokes by comparing the marked and original
images, fits both rails and the end cap, and reconstructs a rectangular plane
with a perspective camera. The inferred four-fret width, square pixels and
centered principal point are assumptions; a single annotated frame does not
identify Rocksmith's exact internal camera. The runtime constants live in
`static/timeline.js`; a regression check projects their four road corners back
onto the measured reference coordinates. No reference screenshots are bundled.



