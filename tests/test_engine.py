"""Editing songs end to end with the real review engine and a scripted Claude.

These run the transcriber in its own environment, as the player does, and are
skipped when it is not installed beside the player. No model is ever called.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tabplayer import charts
from tabplayer.projects import Projects, Source
from tabplayer.review import Review, find_engine, session_dir
from test_basstab import make_basstab
from test_importers import make_song

ENGINE = find_engine()
# Stands in for `claude -p`: reads the prompt, answers with the edits in answer.json.
FAKE_CLAUDE = r'''
import json, re, sys
from pathlib import Path
here = Path(__file__).parent
prompt = sys.stdin.buffer.read().decode("utf-8")
(here / "prompt.txt").write_text(prompt, encoding="utf-8")
answer = json.loads((here / "answer.json").read_text(encoding="utf-8"))
comments = re.findall(r"### Comment (\S+)", prompt)
answer.setdefault("replies", [{"comment": c, "status": "done", "reply": "Done."} for c in comments])
for edit in answer.get("edits", []):
    if edit.get("origin") == "requested":
        edit["comment"] = comments[0]
print(json.dumps({"type": "system", "subtype": "init", "model": "fake-model"}))
print(json.dumps({"type": "result", "is_error": False, "structured_output": answer}))
'''


@unittest.skipUnless(ENGINE and shutil.which("ffmpeg"), "needs the transcriber beside the player, and FFmpeg")
class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        (self.base / "claude.py").write_text(FAKE_CLAUDE)
        claude = self.base / ("claude.cmd" if os.name == "nt" else "claude.sh")
        claude.write_text(f'@"{sys.executable}" "{self.base / "claude.py"}"\r\n' if os.name == "nt"
                          else f'#!/bin/sh\nexec "{sys.executable}" "{self.base / "claude.py"}"\n')
        claude.chmod(0o755)
        for patcher in (patch.object(charts, "CACHE", self.base / "songs"),
                        # A test must never start a real Codex run, which uses the player's plan.
                        patch.dict(os.environ, {"BASS_REVIEW_CLAUDE": str(claude),
                                                "BASS_REVIEW_CODEX": str(self.base / "no codex here"),
                                                "BASS_REVIEW_GUIDANCE": str(self.base / "guidance.md")})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.projects = Projects(self.base / "projects")
        self.review = self.player()

    def player(self):
        return Review(charts.prepare, ENGINE, prepare_version=charts.prepare_version, projects=self.projects)

    def ask(self, source_id, version, seconds, text, *edits):
        """Comment, run a pass that answers with these edits, and return the new version's chart."""
        self.review.add_comment(source_id, version, seconds, text)
        (self.base / "answer.json").write_text(json.dumps({
            "summary": text, "own_fixes": [], "edits": [{"origin": "requested", "reason": "asked", **e} for e in edits]}))
        self.review.revise(source_id, version)
        deadline = time.monotonic() + 60
        while (job := self.review.job(source_id))["state"] == "running" and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["result"]["failed_edits"], [])
        return self.review.open_version(source_id, job["result"]["version"])

    def test_a_native_song_branches_into_two_versions(self):
        source = make_basstab(self.base / "Stay.basstab")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        song = self.review.register(Source(source))
        original = self.review.open_version(song, 1)
        second = self.ask(song, 1, .7, "a muted slap", {"op": "change", "note": "n4", "techniques": ["slap", "ghost"]})
        third = self.ask(song, 1, 1.2, "slide down instead", {"op": "change", "note": "n5", "slide_to": 2})
        self.assertIn("n4", (self.base / "prompt.txt").read_text(encoding="utf-8"))

        def without(chart, name):
            return [note for note in chart["notes"] if note["id"] != name]

        def find(chart, name):
            return next(note for note in chart["notes"] if note["id"] == name)

        self.assertEqual(find(second, "n4")["techniques"], ["slap", "ghost"])
        self.assertEqual(find(third, "n4"), find(original, "n4"))
        self.assertEqual(find(third, "n5")["slide_to"], 2)
        self.assertEqual(without(second, "n4"), without(original, "n4"))  # Exact times included.
        self.assertEqual(without(third, "n5"), without(original, "n5"))
        self.assertEqual(second["audio_url"], original["audio_url"])
        self.assertEqual(len(list(charts.CACHE.rglob("audio.*"))), 1)

        self.review = self.player()  # After a restart.
        self.review.register(Source(source))
        state = self.review.status(song, 3)
        self.assertEqual([(v["number"], v["parent"]) for v in state["session"]["versions"]], [(1, None), (2, 1), (3, 1)])
        self.assertEqual(state["current"], 3)
        change = state["session"]["versions"][1]["changes"][0]
        self.assertEqual((change["kind"], change["after"]["id"], change["origin"]), ("technique", "n4", "requested"))
        self.assertEqual(state["session"]["versions"][1]["replies"][0]["reply"], "Done.")
        self.assertEqual(state["session"]["versions"][2]["model"], "fake-model")
        self.assertEqual(self.review.open_version(song, 2), second)
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), digest)

        target = self.base / "shared"
        target.mkdir()
        exported = charts.prepare(self.review.export(song, 2, target))
        self.assertEqual([{k: v for k, v in note.items() if k != "id"} for note in exported["notes"]],
                         [{k: v for k, v in note.items() if k != "id"} for note in second["notes"]])

    def overhaul(self, source_id, version, answer):
        (self.base / "answer.json").write_text(json.dumps(answer))
        self.review.overhaul(source_id, version, "Check the ending", "claude")
        deadline = time.monotonic() + 60
        while (job := self.review.job(source_id))["state"] == "running" and time.monotonic() < deadline:
            time.sleep(.05)
        return job

    def test_an_overhaul_then_a_comment_on_its_result(self):
        source = make_basstab(self.base / "Stay.basstab")
        song = self.review.register(Source(source, details={"title": "Stay"}))
        original = self.review.open_version(song, 1)
        answer = {"summary": "Muted the pickup", "report": [{"where": "bar 1", "what": "A ghost note"}],
                  "uncertain": [{"time": "0:01.0", "note": "Listen here"}], "media": "the score", "missing": "sound",
                  "lines": ["b1 | 1@E:5/0.5[SX]#n1 2@D:7/0.5[P]#n3 3@A:5/1>9#n5 4@A:9/1#n6"]}
        job = self.overhaul(song, 1, answer)
        self.assertEqual((job["state"], job["result"]["version"], job["title"]), ("done", 2, "Stay"), job)
        prompt = (self.base / "prompt.txt").read_text(encoding="utf-8")
        self.assertIn("> Check the ending", prompt)
        second = self.review.open_version(song, 2)
        self.assertEqual(second["notes"][0]["techniques"], ["slap", "ghost"])
        self.assertEqual(second["notes"][0]["time"], original["notes"][0]["time"])
        third = self.ask(song, 2, 1.2, "slide to the tenth", {"op": "change", "note": "n5", "slide_to": 10})
        self.assertEqual(next(n for n in third["notes"] if n["id"] == "n5")["slide_to"], 10)
        self.assertEqual(third["notes"][0], second["notes"][0])  # The overhaul's work survives.
        versions = self.review.status(song, 3)["session"]["versions"]
        self.assertEqual([(v["number"], v["parent"], v["mode"]) for v in versions[1:]], [(2, 1, "overhaul"), (3, 2, "review")])
        self.assertEqual(versions[1]["uncertain"], [{"time": 1.0, "note": "Listen here"}])

        # Nothing to change, an answer that makes no sense, and a runner that cannot start.
        self.assertIsNone(self.overhaul(song, 3, {**answer, "lines": []})["result"]["version"])
        bad = self.overhaul(song, 3, {**answer, "lines": ["I am", "not sure", "what to do"]})
        self.assertEqual(bad["state"], "failed")
        self.assertIn("could not be read", bad["error"])
        with patch.dict(os.environ, {"BASS_REVIEW_CLAUDE": str(self.base / "nothing here")}):
            self.assertEqual(self.overhaul(song, 3, answer)["state"], "failed")
        self.assertEqual(len(self.review.status(song)["session"]["versions"]), 3)
        self.assertEqual(self.review.open_version(song, 2), second)

    def test_an_authored_chart_is_copied_exactly(self):
        chart = {"title": "Authored", "artist": "Band", "format": "Rocksmith 2014", "arrangement": "Bass",
                 "strings": ["E", "A", "D", "G"], "tuning": [28, 33, 38, 43], "duration": 1.0, "audio_file": "audio.wav",
                 "beats": [{"time": .1, "bar": True}, {"time": .433333, "bar": False}, {"time": .81, "bar": True}],
                 "notes": [{"time": .1, "end": .1, "string": 0, "fret": 27, "techniques": ["harmonic"]},
                           {"time": .433333, "end": .9, "string": 1, "fret": 5, "techniques": ["slap"], "slide_to": 0},
                           {"time": .433333, "end": .6, "string": 2, "fret": 7, "techniques": ["pop"],
                            "slide_to": 9, "slide_unpitched_to": 3}]}
        pack = self.base / "pack_p.psarc"
        pack.write_bytes(b"a Rocksmith pack")

        def read_rocksmith(path, destination, arrangement=None):
            self.assertEqual(arrangement, "bass2")
            make_song(self.base / "audio.song")
            with zipfile.ZipFile(self.base / "audio.song") as archive:
                (destination / "audio.wav").write_bytes(archive.read("audio/test.snd"))
            return {**chart, "chart_version": 2}

        song = self.review.register(Source(pack, "bass2", {"album": "Record", "year": 1999}))
        with patch.object(charts, "read_rocksmith", read_rocksmith):
            played = self.review.open_version(song, 1)
            self.assertFalse(self.projects.root.exists())  # Playing makes no copy.
            second = self.ask(song, 1, .5, "mute it", {"op": "change", "note": "n1", "techniques": ["ghost"]})
            first = self.review.open_version(song, 1)
        self.assertEqual([{k: v for k, v in note.items() if k != "id"} for note in first["notes"]], played["notes"])
        self.assertEqual(first["beats"], played["beats"])
        self.assertEqual(second["notes"][1:], first["notes"][1:])
        self.assertEqual(second["notes"][0]["techniques"], ["ghost"])
        self.assertEqual(pack.read_bytes(), b"a Rocksmith pack")
        with zipfile.ZipFile(self.projects.find(song).project) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual((manifest["title"], manifest["album"], manifest["year"], manifest["source"]["selector"]),
                         ("Authored", "Record", 1999, "bass2"))

    def test_a_tonelib_song_and_its_old_review(self):
        source = self.base / "Old.song"
        make_song(source)
        # Two of its bars are 120 and 60 BPM. The engine's old reader wants complete bars.
        song = self.review.register(Source(source))
        played = self.review.open_version(song, 1)
        second = self.ask(song, 1, 2.5, "pop that", {"op": "change", "note": "n2", "techniques": ["pop"]})
        self.assertEqual([(n["time"], n["end"], n["string"], n["fret"]) for n in second["notes"]],
                         [(n["time"], n["end"], n["string"], n["fret"]) for n in played["notes"]])
        self.assertEqual(second["notes"][1]["techniques"], ["pop"])
        self.assertFalse(session_dir(source).exists())


if __name__ == "__main__":
    unittest.main()
