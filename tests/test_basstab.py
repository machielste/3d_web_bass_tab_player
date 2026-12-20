"""Native .basstab import: the shared format contract, the real server path and the transcriber's own output."""
import base64
import copy
import http.client
import json
import os
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tabplayer import basstab, charts
from tabplayer.basstab import basstab_metadata, read_basstab
from tabplayer.catalog import Library
from tabplayer.chart import CHART_VERSION, ImportFailure
from tabplayer.media import MediaJobs, preview_source
from tabplayer.projects import Projects
from tabplayer.review import Review, find_engine
from tabplayer.web import LocalServer
from test_importers import make_song

FIXTURE = Path(__file__).parent / "fixtures/basstab_contract.json"
CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))
FLAC = base64.b64decode(CONTRACT["flac_base64"])
TRANSCRIBER = Path(__file__).resolve().parents[2] / "transcriber_v3"


def make_basstab(path, case=None, audio=FLAC):
    """The contract's base project with one case's changes."""
    case = case or {}
    documents = {"manifest": {**copy.deepcopy(CONTRACT["manifest"]), **case.get("manifest", {})},
                 "score": copy.deepcopy(case.get("score", CONTRACT["score"]))}
    for keys, value in case.get("set", []):
        target = documents
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(documents["manifest"]))
        archive.writestr("score.json", json.dumps(documents["score"]))
        archive.writestr("audio/original.flac", audio)
    return path


class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.source = self.folder / "song.basstab"

    def refuse(self, message):
        destination = self.folder / "out"
        destination.mkdir(exist_ok=True)
        with self.assertRaisesRegex(ImportFailure, message):
            read_basstab(self.source, destination)

    def test_contract_projects_become_charts(self):
        for case in CONTRACT["valid"]:
            with self.subTest(case["name"]):
                chart = read_basstab(make_basstab(self.source, case), self.folder)
                self.assertEqual({key: chart[key] for key in case["expected"]}, case["expected"])
                self.assertEqual((chart["format"], chart["title"], chart["artist"], chart["arrangement"]),
                                 ("BassTab", "Contract", "Nobody", "Bass"))
                self.assertEqual(chart["chart_version"], CHART_VERSION)
                self.assertEqual((self.folder / chart["audio_file"]).read_bytes(), FLAC)

    def test_contract_violations_are_refused(self):
        for case in CONTRACT["invalid"]:
            with self.subTest(case["name"]):
                make_basstab(self.source, case)
                self.refuse(case["about"])

    def test_damaged_archives_are_refused(self):
        good = make_basstab(self.source).read_bytes()
        flipped = bytearray(good)
        flipped[flipped.index(b'"notes"') + 2] ^= 1
        for data in (good[:-40], b"not a project", bytes(flipped)):
            self.source.write_bytes(data)
            self.refuse("damaged")
        with zipfile.ZipFile(self.source, "w") as archive:
            archive.writestr("manifest.json", json.dumps(CONTRACT["manifest"]))
        self.refuse("score.json is missing")
        with zipfile.ZipFile(make_basstab(self.source), "a") as archive, self.assertWarns(UserWarning):
            archive.writestr("score.json", "{}")
        self.refuse("more than once")

    def test_malformed_and_oversized_scores_are_refused(self):
        for score in ("{", "[]", '{"beats": [], "notes": [{"id": "a", "time": NaN}]}', "[" * 200000):
            with self.subTest(score[:20]), zipfile.ZipFile(self.source, "w") as archive:
                archive.writestr("manifest.json", json.dumps(CONTRACT["manifest"]))
                archive.writestr("score.json", score)
                archive.writestr("audio/original.flac", FLAC)
            self.refuse("score.json|time")
        make_basstab(self.source)
        with patch.object(basstab, "SCORE_LIMIT", 100):
            self.refuse("score.json in this BassTab file is too large")

    def test_other_entries_are_never_extracted(self):
        make_basstab(self.source)
        with zipfile.ZipFile(self.source, "a") as archive:
            archive.writestr("../escaped.txt", "x")
            archive.writestr("stem.flac", FLAC)
        destination = self.folder / "inner" / "out"
        destination.mkdir(parents=True)
        read_basstab(self.source, destination)
        self.assertEqual([path.name for path in destination.iterdir()], ["audio.flac"])
        self.assertEqual([path.name for path in destination.parent.iterdir()], ["out"])


class LibraryTests(unittest.TestCase):
    """Finding, previewing and playing projects from the song library."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.folder = self.base / "music"
        self.folder.mkdir()
        self.source = make_basstab(self.folder / "native.basstab",
                                   {"manifest": {"title": "Deep Groove", "album": "Low End", "year": 1990}})
        make_song(self.folder / "old.song")
        patcher = patch.object(charts, "CACHE", self.base / "songs")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.library = self.open()
        self.library.add_root(str(self.folder))
        self.library.scan()

    def open(self):
        library = Library(self.base / "catalog.sqlite3", self.base / "media")
        self.addCleanup(library.close)
        return library

    def test_search_filter_and_details(self):
        self.assertEqual(self.library.page()["total"], 2)
        for query in ("deep", "low end", "1990", "BEADG", "nobody"):
            items = self.library.page(query=query, format="BassTab")["items"]
            self.assertEqual([item["title"] for item in items], ["Deep Groove"], query)
        song = items[0]
        self.assertEqual((song["format"], song["duration"], song["year"], song["tuning"], song["art_url"]),
                         ("BassTab", 2.0, 1990, ["B", "E", "A", "D", "G"], None))
        self.assertEqual([item["format"] for item in self.library.page(format="ToneLib")["items"]], ["ToneLib"])

    def test_scanning_reads_neither_notes_nor_audio(self):
        with patch.object(basstab, "read_notes", side_effect=AssertionError("notes")), \
                patch.object(basstab, "extract_audio", side_effect=AssertionError("audio")):
            self.assertEqual(basstab_metadata(self.source)[0]["audio_entry"], "audio/original.flac")
        with patch("tabplayer.scanner.read_metadata", side_effect=AssertionError("unchanged")):
            self.library.scan()

    def test_a_broken_project_is_listed_as_skipped(self):
        (self.folder / "cut.basstab").write_bytes(self.source.read_bytes()[:-30])
        with zipfile.ZipFile(self.folder / "silent.basstab", "w") as archive:
            archive.writestr("manifest.json", json.dumps(CONTRACT["manifest"]))
            archive.writestr("score.json", "{}")
        self.library.scan()
        errors = {Path(item["path"]).name: item["error"] for item in self.library.errors()}
        self.assertIn("damaged", errors["cut.basstab"])
        self.assertIn("audio/original.flac is missing", errors["silent.basstab"])
        self.assertEqual(self.library.page()["total"], 2)

    def play(self, library):
        jobs = MediaJobs.__new__(MediaJobs)  # Without its worker thread.
        jobs.library, jobs.prepare, jobs.chart_cache, jobs.on_play = library, charts.prepare, charts.CACHE, None
        item = next(i for i in library.page(format="BassTab")["items"] if i["title"] != "Other")
        return jobs._play(library.source(item["id"]))

    def test_play_restart_eviction_and_changes(self):
        chart = self.play(self.library)
        self.assertEqual((chart["format"], len(chart["notes"])), ("BassTab", 9))
        song = self.library.page(format="BassTab")["items"][0]
        self.library.set_favorite(song["id"], True)
        restarted = self.open()
        with patch.object(charts, "chart_key", side_effect=AssertionError("The saved chart must be reused")):
            self.assertEqual(self.play(restarted), chart)
        audio = charts.CACHE / chart["id"] / chart["audio_file"]
        audio.unlink()
        self.assertEqual(self.play(restarted), chart)
        self.assertEqual(audio.read_bytes(), FLAC)
        # An edited file under the same name gets a new chart and keeps its favorite.
        make_basstab(self.source, {"set": [[["score", "notes", 0, "fret"], 6]], "manifest": {"title": "Deep Groove II"}})
        restarted.scan()
        changed = self.play(restarted)
        self.assertNotEqual(changed["id"], chart["id"])
        self.assertEqual(changed["notes"][0]["fret"], 6)
        self.assertTrue(restarted.page(format="BassTab", favorites=True)["items"])

    def with_personal_copy(self):
        """The ToneLib song, edited: it has a personal copy and is a favorite."""
        self.projects = Projects(self.base / ".data" / "projects")
        self.library = Library(self.base / "catalog.sqlite3", self.base / "media", self.projects)
        self.addCleanup(self.library.close)
        song = self.library.page(format="ToneLib")["items"][0]
        self.library.set_favorite(song["id"], True)
        source = self.library.locate(song["id"])
        self.assertEqual(source.id, song["id"])
        self.projects.create(source, lambda folder: make_basstab(
            folder / "Timing fixture.basstab", {"manifest": {"title": "Timing fixture", "tuning": [28, 33, 38, 43]},
                                                "score": {"beats": [], "notes": [CONTRACT["score"]["notes"][0]]}}))
        self.library.scan()
        return song

    def test_an_edited_song_is_listed_once(self):
        song = self.with_personal_copy()
        page = self.library.page()
        self.assertEqual(page["total"], 2)
        self.assertEqual([item["personal"] for item in page["items"]], [item["id"] == song["id"] for item in page["items"]])
        self.assertEqual(len(self.library.status()["roots"]), 1)
        with self.assertRaisesRegex(ImportFailure, "already"):
            self.library.add_root(str(self.projects.root))

    def test_a_deleted_original_leaves_the_edited_song_in_the_library(self):
        song = self.with_personal_copy()
        original = (self.folder / "old.song").read_bytes()
        (self.folder / "old.song").unlink()
        self.assertEqual(self.library.source(song["id"])["source"].id, song["id"])  # Before the next scan.
        self.library.scan()
        items = self.library.page(query="timing", favorites=True)["items"]
        self.assertEqual([(item["id"], item["format"], item["available"]) for item in items], [(song["id"], "BassTab", 1)])
        chart = self.play(self.library)
        self.assertEqual(chart["format"], "BassTab")
        self.assertEqual(len(self.library.status()["roots"]), 1)
        revision = self.library.status()["revision"]
        self.library.scan()
        self.assertEqual(self.library.status()["revision"], revision)  # Nothing new, nothing written.
        (self.folder / "old.song").write_bytes(original)
        self.library.scan()
        items = self.library.page(query="timing")["items"]
        self.assertEqual([(item["id"], item["format"], item["favorite"]) for item in items], [(song["id"], "ToneLib", 1)])

    def test_a_moved_original_keeps_its_copy_and_favorite(self):
        song = self.with_personal_copy()
        (self.folder / "albums").mkdir()
        (self.folder / "old.song").rename(self.folder / "albums" / "renamed.song")
        self.library.scan()
        items = self.library.page(format="ToneLib", favorites=True)["items"]
        self.assertEqual(len(items), 1)
        self.assertNotEqual(items[0]["id"], song["id"])
        self.assertTrue(items[0]["personal"])
        self.assertEqual(self.library.page()["total"], 2)

    def test_preview_uses_the_embedded_recording(self):
        song = self.library.source(self.library.page(format="BassTab")["items"][0]["id"])
        audio, start = preview_source(song, self.base)
        self.assertEqual((audio.suffix, audio.read_bytes()), (".flac", FLAC))
        self.assertAlmostEqual(start, .4)


class PlaybackTests(unittest.TestCase):
    """The paths a real file takes: the file picker, the cache and audio seeking."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for target, value in ((charts, {"CACHE": self.folder / "songs"}),):
            patcher = patch.multiple(target, **value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("tabplayer.web.STATE_ROOT", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = LocalServer(("127.0.0.1", 0), review=Review(charts.prepare))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response, response.read()

    def test_upload_playback_and_seeking(self):
        source = make_basstab(self.folder / "Song.BASSTAB")
        response, body = self.request("POST", "/api/open?name=Song.BASSTAB", source.read_bytes())
        self.assertEqual(response.status, 200, body)
        chart = json.loads(body)
        self.assertEqual((chart["format"], chart["filename"]), ("BassTab", "Song.BASSTAB"))
        self.assertEqual(json.loads(self.request("GET", f"/songs/{chart['id']}/chart.json")[1]), chart)
        response, body = self.request("GET", chart["audio_url"], headers={"Range": "bytes=100-199"})
        self.assertEqual((response.status, response.getheader("Content-Type"), body), (206, "audio/flac", FLAC[100:200]))
        self.assertEqual(list((self.folder / ".cache/incoming").iterdir()), [])

    def test_a_refused_upload_explains_itself_and_leaves_nothing(self):
        source = make_basstab(self.folder / "bad.basstab", {"set": [[["score", "notes", 0, "fret"], 99]]})
        response, body = self.request("POST", "/api/open?name=bad.basstab", source.read_bytes())
        self.assertEqual(response.status, 422)
        self.assertIn("note n1 fret", json.loads(body)["error"])
        self.assertEqual(list((self.folder / "songs").iterdir()), [])
        for _ in range(20):  # The reason must arrive every time, also for a larger file.
            response, body = self.request("POST", "/api/open?name=song.gp5", bytes(3_000_000))
            self.assertIn(".basstab", json.loads(body)["error"])

    def test_the_prepared_chart_is_reused_and_evicted_audio_returns(self):
        source = make_basstab(self.folder / "song.basstab")
        chart = charts.prepare(source)
        with patch.object(charts, "read_basstab", side_effect=AssertionError("The prepared chart must be reused")):
            self.assertEqual(charts.prepare(source), chart)
        audio = charts.CACHE / chart["id"] / chart["audio_file"]
        audio.unlink()
        self.assertEqual(charts.prepare(source), chart)
        self.assertEqual(audio.read_bytes(), FLAC)

    def test_each_format_reaches_its_own_reader(self):
        make_song(self.folder / "old.song")
        self.assertEqual(charts.prepare(self.folder / "old.song")["format"], "ToneLib")
        (self.folder / "pack_p.psarc").write_bytes(b"pack")
        with patch.object(charts, "read_rocksmith", side_effect=ImportFailure("reached Rocksmith")) as reader, \
                self.assertRaisesRegex(ImportFailure, "reached Rocksmith"):
            charts.prepare(self.folder / "pack_p.psarc", arrangement="bass2")
        self.assertEqual(reader.call_args.args[2], "bass2")
        with self.assertRaisesRegex(ImportFailure, "basstab"):
            charts.prepare(self.folder / "song.txt")

    def test_versions_share_the_projects_recording(self):
        project = make_basstab(self.folder / "song.basstab")
        base = charts.prepare(project)
        snapshots = []
        for name, fret in (("v2.json", 3), ("v3.json", 4)):
            notes = [dict(note, pinned=True) for note in CONTRACT["valid"][0]["expected"]["notes"]]
            snapshots.append(self.folder / name)
            snapshots[-1].write_text(json.dumps({"notes": [dict(notes[0], fret=fret), *notes[1:]]}))
        second, third = (charts.prepare_version(project, snapshot) for snapshot in snapshots)
        self.assertEqual(len({base["id"], second["id"], third["id"]}), 3)
        self.assertEqual((second["notes"][0]["fret"], third["notes"][0]["fret"]), (3, 4))
        self.assertNotIn("pinned", second["notes"][0])
        self.assertEqual({chart["audio_url"] for chart in (second, third)}, {base["audio_url"]})
        self.assertEqual([path.name for path in charts.CACHE.rglob("audio.*")], ["audio.flac"])
        self.assertEqual(json.loads(self.request("GET", f"/songs/{second['id']}/chart.json")[1]), second)
        # A version still plays after the cache gave up the recording.
        (charts.CACHE / base["id"] / "audio.flac").unlink()
        self.assertEqual(charts.prepare_version(project, snapshots[0]), second)
        self.assertEqual(self.request("GET", second["audio_url"])[1], FLAC)
        snapshots[0].write_text(json.dumps({"notes": [dict(notes[0], fret=99)]}))
        with self.assertRaisesRegex(ImportFailure, "fret"):
            charts.prepare_version(project, snapshots[0])

    def test_a_version_of_a_version_1_project_may_hammer_and_shape_its_slides(self):
        project = make_basstab(self.folder / "song.basstab")
        legato = CONTRACT["valid"][-1]["expected"]["notes"]
        snapshot = self.folder / "v2.json"
        snapshot.write_text(json.dumps({"notes": [dict(note, pinned=True) for note in legato]}))
        chart = charts.prepare_version(project, snapshot)
        self.assertEqual(chart["notes"], legato)
        snapshot.write_text(json.dumps({"notes": [dict(legato[0], slide_path=[{"at": 1.5, "fret": 3}])]}))
        with self.assertRaisesRegex(ImportFailure, "slide_path"):
            charts.prepare_version(project, snapshot)


@unittest.skipUnless((TRANSCRIBER / "tests").is_dir(), "the transcriber is not beside the player")
class TranscriberTests(unittest.TestCase):
    """What the transcriber really writes, produced in its own environment."""

    def test_both_repositories_hold_the_same_contract(self):
        other = TRANSCRIBER / "tests/fixtures/basstab_contract.json"
        if not other.is_file():
            self.skipTest("this transcriber checkout has no BassTab support")
        self.assertEqual(json.loads(other.read_text(encoding="utf-8")), CONTRACT)

    def test_legato_and_shaped_slides_cross_between_the_two_projects(self):
        engine = find_engine()
        if engine is None:
            self.skipTest("the transcriber's environment is not installed")
        notes = CONTRACT["valid"][-1]["expected"]["notes"]
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            write = (
                "import json, sys\n"
                "from pathlib import Path\n"
                "import soundfile\n"
                "from bass_transcriber.export.basstab import read_recording, write_basstab\n"
                "from bass_transcriber.native_score import parse_score\n"
                "folder, notes = Path(sys.argv[1]), json.loads(sys.argv[2])\n"
                "soundfile.write(folder / 'take.flac', [0.0, 0.1] * 8000, 8000)\n"
                "score = parse_score({'beats': [], 'notes': notes}, (23, 28, 33, 38, 43))\n"
                "write_basstab(folder / 'Legato.basstab', score, read_recording(folder / 'take.flac'),\n"
                "    title='Legato', source={'kind': 'synthetic'})\n")
            completed = subprocess.run([engine[0], "-c", write, str(folder), json.dumps(notes)],
                                       capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONUTF8": "1"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            with zipfile.ZipFile(folder / "Legato.basstab") as archive:
                self.assertEqual(json.loads(archive.read("manifest.json"))["schema_version"], 2)
            destination = folder / "out"
            destination.mkdir()
            chart = read_basstab(folder / "Legato.basstab", destination)
            self.assertEqual(chart["notes"], notes)
            # And back: the engine reads the chart's notes as the player hands them to an import.
            read = ("import json, sys\n"
                    "from bass_transcriber.native_score import parse_score, score_payload\n"
                    "score = parse_score({'beats': [], 'notes': json.loads(sys.stdin.read())}, (23, 28, 33, 38, 43))\n"
                    "print(json.dumps(score_payload(score)['notes']))\n")
            back = subprocess.run([engine[0], "-c", read], input=json.dumps(chart["notes"]), capture_output=True,
                                  text=True, timeout=120, env={**os.environ, "PYTHONUTF8": "1"})
            self.assertEqual(back.returncode, 0, back.stderr)
            self.assertEqual(json.loads(back.stdout), notes)

    def test_an_exported_draft_lands_on_the_detected_beats(self):
        engine = find_engine()
        if engine is None or not (TRANSCRIBER / "src/bass_transcriber/export/basstab.py").is_file():
            self.skipTest("the transcriber's environment is not installed")
        # 4/4 with a pickup and uneven beats. The draft counts one lead-in bar
        # before the first downbeat, so slot 32 is at 0.9 seconds.
        beats = [0.9, 1.531, 2.208, 2.79, 3.447, 4.101, 4.702, 5.377, 5.96]
        slots = [(28, 30), (32, 37), (41, 64), (64, 100), (100, 112)]
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            script = (
                "import json, sys\n"
                "from pathlib import Path\n"
                "from bass_transcriber.export.fingering_json import write_fingering_json\n"
                "from bass_transcriber.models import RhythmGrid\n"
                "from bass_transcriber.tab import BEADG_STRINGS, FingeringTimeline, ResolvedTabNote\n"
                "from bass_transcriber.cli import main\n"
                "import soundfile\n"
                "folder, beats, slots = Path(sys.argv[1]), *map(json.loads, sys.argv[2:])\n"
                "soundfile.write(folder / 'take.flac', [0.0, 0.1] * 40000, 8000)\n"
                "grid = RhythmGrid('test', 93.0, 4, beats[0], tuple(beats), 0.031, tuple(beats[::4]))\n"
                "notes = tuple(ResolvedTabNote(30 + i, a, b, 4, 2 + i) for i, (a, b) in enumerate(slots))\n"
                "write_fingering_json(folder / 'take.bass.fingering.json', FingeringTimeline(notes, ()),\n"
                "    source=folder / 'gone.flac', title='Take', profile='balanced', strings=BEADG_STRINGS, rhythm=grid)\n"
                "sys.exit(main(['export', 'basstab', str(folder / 'take.bass.fingering.json'),\n"
                "    '--audio', str(folder / 'take.flac'), '--output', str(folder / 'Take.basstab')]))\n")
            completed = subprocess.run([engine[0], "-c", script, str(folder), json.dumps(beats), json.dumps(slots)],
                                       capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONUTF8": "1"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            original = (folder / "take.flac").read_bytes()
            for leftover in ("take.flac", "take.bass.fingering.json"):
                (folder / leftover).unlink()  # The project must stand on its own.
            destination = folder / "out"
            destination.mkdir()
            chart = read_basstab(folder / "Take.basstab", destination)
            self.assertEqual((destination / "audio.flac").read_bytes(), original)

        def expected(slot):
            position = slot / 8 - 4
            if position < 0:
                return beats[0] * slot / 32
            whole = min(int(position), len(beats) - 2)
            return beats[whole] + (position - whole) * (beats[whole + 1] - beats[whole])

        self.assertEqual(len(chart["notes"]), len(slots))
        for note, (start, end) in zip(chart["notes"], slots):
            self.assertLess(abs(note["time"] - expected(start)), 1e-6)
            self.assertLess(abs(note["end"] - expected(end)), 1e-6)
        self.assertEqual([(n["string"], n["fret"]) for n in chart["notes"]], [(1, 2 + i) for i in range(5)])
        self.assertEqual(chart["beats"], [{"time": time, "bar": i % 4 == 0} for i, time in enumerate(beats)])


if __name__ == "__main__":
    unittest.main()
