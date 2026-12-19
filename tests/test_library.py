import io
import json
import os
import struct
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import zlib

from Crypto.Cipher import AES

from tabplayer.catalog import Library
from tabplayer.chart import CHART_VERSION, ImportFailure
from tabplayer.media import ForwardReader, MediaJobs, remove_leftovers, trim_cache
from tabplayer.rocksmith import PROFILE_KEY, find_audio, rocksmith_audio
from tabplayer.scanner import is_song_file, read_metadata
from test_importers import make_song


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.folder = self.base / 'music'
        self.folder.mkdir()
        self.source = self.folder / 'fixture.song'
        make_song(self.source)
        self.library = Library(self.base / 'catalog.sqlite3', self.base / 'media')

    def tearDown(self):
        self.library.close()
        self.temp.cleanup()

    def test_a_folder_is_covered_by_itself_or_a_parent_folder(self):
        self.assertFalse(self.library.covers(self.folder))
        self.library.add_root(str(self.base))
        self.assertTrue(self.library.covers(self.folder / "new run"))
        self.assertTrue(self.library.covers(self.base))
        self.assertFalse(self.library.covers(self.base.parent))

    def test_metadata_only_and_incremental_scan_survive_restart(self):
        self.library.add_root(str(self.folder))
        with patch('tabplayer.scanner.read_metadata', wraps=read_metadata) as reader:
            self.library.scan()
            self.library.scan()
            self.assertEqual(reader.call_count, 1)
        restarted = Library(self.base / 'catalog.sqlite3', self.base / 'media')
        self.assertEqual(restarted.page()['total'], 1)
        with patch('tabplayer.scanner.read_metadata', side_effect=AssertionError('Unchanged archives must not be parsed')):
            restarted.scan()
        self.assertEqual(restarted.page(query='tim fi')['total'], 1)
        self.assertEqual(list((self.base / 'media').iterdir()), [])
        song = restarted.page()['items'][0]
        self.assertEqual(song['tuning'], ['E', 'A', 'D', 'G'])
        self.assertEqual(song['duration'], 6)
        restarted.close()

    def test_overlapping_roots_do_not_duplicate_and_removal_keeps_other_root(self):
        child = self.folder / 'subfolder'
        child.mkdir()
        make_song(child / 'second.song')
        self.library.add_root(str(self.folder))
        self.library.add_root(str(child))
        with patch('tabplayer.scanner.read_metadata', wraps=read_metadata) as reader:
            self.library.scan()
            self.assertEqual(reader.call_count, 2)
        self.assertEqual(self.library.page()['total'], 2)
        root = self.library.status()['roots'][0]
        self.library.remove_root(root['id'])
        self.assertEqual(self.library.page()['total'], 1)

    def test_unavailable_root_retains_disabled_songs_and_deleted_file_disappears(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        renamed = self.folder.with_name('unplugged')
        self.folder.rename(renamed)
        self.library.scan()
        self.assertFalse(self.library.page()['items'][0]['available'])
        renamed.rename(self.folder)
        self.library.scan()
        self.assertTrue(self.library.page()['items'][0]['available'])
        self.source.unlink()
        self.library.scan()
        self.assertEqual(self.library.page()['total'], 0)

    def test_changed_file_invalidates_prepared_mapping_and_one_bad_archive_is_isolated(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        song_id = self.library.page()['items'][0]['id']
        self.library.prepared(self.library.source(song_id), 'old-cache')
        stamp = self.source.stat()
        os.utime(self.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
        with self.assertRaisesRegex(ImportFailure, 'changed'):
            self.library.source(song_id)
        (self.folder / 'broken.psarc').write_bytes(b'bad archive')
        self.library.scan()
        self.assertIsNone(self.library.source(song_id)['prepared'])
        self.assertEqual(self.library.status()['skipped'], 1)
        self.assertEqual(self.library.page()['total'], 1)

    def test_snapshot_order_is_stable_while_new_files_are_indexed(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        first = self.library.page(limit=1)
        original_id = first['items'][0]['id']
        make_song(self.folder / 'added.song')
        self.library.scan()
        frozen = self.library.page(snapshot=first['snapshot'])
        self.assertEqual(frozen['total'], 1)
        self.assertEqual(frozen['items'][0]['id'], original_id)
        fresh = self.library.page(anchor=original_id, selected=original_id)
        self.assertEqual(fresh['total'], 2)
        self.assertGreaterEqual(fresh['anchor_index'], 0)
        self.assertEqual(fresh['anchor_index'], fresh['selected_index'])

    def test_pack_discovery_reads_manifests_only_and_selects_one_bass_per_song(self):
        class Archive:
            files = {'manifests/pack.json': 1, 'songs/bin/generic/bass.sng': 2, 'audio/windows/main.wem': 3}

            def __init__(self, path):
                pass

            def read(self, name):
                self.assert_manifest(name)
                entries = {}
                for key, represent, song in [('a-alt', 0, 'A'), ('a-main', 1, 'A'), ('b-main', 1, 'B')]:
                    entries[key] = {'Attributes': dict(ArrangementName='Bass', SongKey=song, SongName=song, SongYear=1977,
                                                       SongAsset=key, ArrangementProperties={'represent': represent})}
                return json.dumps({'Entries': entries}).encode()

            @staticmethod
            def assert_manifest(name):
                if not name.startswith('manifests/'):
                    raise AssertionError('Metadata indexing read chart or audio data')
        with patch('tabplayer.rocksmith.Psarc', Archive):
            result = read_metadata(Path('pack.psarc'))
        self.assertEqual([(s['title'], s['selector'], s['year']) for s in result], [('A', 'a-main', 1977), ('B', 'b-main', 1977)])

    def test_cached_play_does_not_rehash_or_reimport_and_missing_cache_is_rebuilt(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        song_id = self.library.page()['items'][0]['id']
        cache = self.base / 'songs'
        key = 'a' * 64
        target = cache / key
        target.mkdir(parents=True)
        chart = dict(id=key, audio_file='audio.wav', chart_version=CHART_VERSION)
        (target / 'chart.json').write_text(json.dumps(chart))
        (target / 'audio.wav').write_bytes(b'cached audio')
        self.library.prepared(self.library.source(song_id), key)
        calls = []

        def prepare(path, **kwargs):
            calls.append(path)
            (target / 'audio.wav').write_bytes(b'rebuilt audio')
            return chart

        jobs = MediaJobs(self.library, prepare, cache, self.base / 'decoder.exe')
        self.assertEqual(self.wait_job(jobs, jobs.submit('play', song_id)['job'])['result'], chart)
        self.assertEqual(calls, [])
        (target / 'audio.wav').unlink()
        self.wait_job(jobs, jobs.submit('play', song_id)['job'])
        self.assertEqual(calls, [Path(self.library.source(song_id)['path'])])

    def test_older_prepared_charts_are_reimported_once(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        song_id = self.library.page()['items'][0]['id']
        cache = self.base / 'songs'
        old_key, new_key = 'b' * 64, 'c' * 64
        old = cache / old_key
        old.mkdir(parents=True)
        (old / 'chart.json').write_text(json.dumps(dict(id=old_key, audio_file='audio.wav')))
        (old / 'audio.wav').write_bytes(b'old audio')
        self.library.prepared(self.library.source(song_id), old_key)
        chart = dict(id=new_key, audio_file='audio.wav', chart_version=CHART_VERSION)
        calls = []

        def prepare(path, **kwargs):
            calls.append(path)
            target = cache / new_key
            target.mkdir()
            (target / 'chart.json').write_text(json.dumps(chart))
            (target / 'audio.wav').write_bytes(b'new audio')
            return chart

        jobs = MediaJobs(self.library, prepare, cache, self.base / 'decoder.exe')
        self.assertEqual(self.wait_job(jobs, jobs.submit('play', song_id)['job'])['result'], chart)
        self.assertEqual(self.library.source(song_id)['prepared'], new_key)
        self.assertEqual(self.wait_job(jobs, jobs.submit('play', song_id)['job'])['result'], chart)
        self.assertEqual(len(calls), 1)

    def test_play_has_priority_and_obsolete_queued_previews_are_skipped(self):
        self.library.add_root(str(self.folder))
        self.library.scan()
        song_id = self.library.page()['items'][0]['id']
        entered, release = threading.Event(), threading.Event()
        order = []

        def preview(*args):
            order.append('preview')
            if len(order) == 1:
                entered.set()
                release.wait(3)
            return {'audio_url': '/clip.wav'}

        def prepare(*args, **kwargs):
            order.append('play')
            return {'id': 'b' * 64}

        with patch('tabplayer.media.make_preview', preview):
            jobs = MediaJobs(self.library, prepare, self.base / 'songs', self.base / 'decoder.exe')
            first = jobs.submit('preview', song_id, 'client', 1)['job']
            self.assertTrue(entered.wait(3))
            obsolete = jobs.submit('preview', song_id, 'client', 2)['job']
            latest = jobs.submit('preview', song_id, 'client', 3)['job']
            play = jobs.submit('play', song_id)['job']
            release.set()
            for job in (first, obsolete, latest, play):
                self.wait_job(jobs, job)
        self.assertEqual(order, ['preview', 'play', 'preview'])
        self.assertEqual(jobs.get(obsolete)['state'], 'cancelled')

    def test_cache_budget_evicts_old_generated_audio_but_keeps_recent_assets(self):
        old = self.base / 'media' / 'old.wav'
        recent = old.with_name('recent.wav')
        untouched = old.with_name('original.song')
        for file in (old, recent, untouched):
            file.write_bytes(b'0123456789')
        os.utime(old, (time.time() - 1000, time.time() - 1000))
        trim_cache(old.parent, '*.wav', 10)
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(untouched.exists())

    def catalog(self, songs):
        """Index fake Rocksmith files: {stem: (title, artist, song_key, selector)}."""
        def metadata(path):
            title, artist, song_key, selector = songs[path.stem]
            return [dict(selector=selector, title=title, artist=artist, album='', duration=1, tuning=['E', 'A', 'D', 'G'],
                         format='Rocksmith 2014', cover=None, song_key=song_key, attrs={})]
        self.source.unlink()
        for stem in songs:
            (self.folder / f'{stem}.psarc').write_bytes(b'fake')
        self.library.add_root(str(self.folder))
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()
        return {s['title'] + '/' + s['artist']: s['id'] for s in self.library.page()['items']}, metadata

    def favorites(self):
        return sorted(s['title'] + '/' + s['artist'] for s in self.library.page(favorites=True)['items'])

    def test_favorite_import_requires_matching_artist_and_ignores_unrelated_strings(self):
        self.catalog({'a': ('Somebody to Love', 'Queen', '', 'urn:x:queenstl_bass'),
                      'b': ('Somebody to Love', 'Jefferson Airplane', '', 'urn:x:jastl_bass'),
                      'c': ('Fantasy', 'Earth, Wind & Fire', '', 'urn:x:ewffantasy_bass')})
        export = {'version': '1.0', 'name': 'Fantasy', 'songs': [
            {'title': 'Somebody to Love', 'artist': 'Queen'},
            {'title': 'Fantasy', 'artist': 'Aldo Nova'}]}
        result = self.library.import_favorites(json.dumps(export).encode())
        self.assertEqual(self.favorites(), ['Somebody to Love/Queen'])
        self.assertEqual((result['matched'], result['unmatched'], result['total']), (1, 1, 2))

    def test_favorite_import_matches_song_key_lists_including_numbered_arrangements(self):
        self.catalog({'a': ('Feel', 'Blind', '', 'urn:application:musicgame-song:blinfeel_bass2'),
                      'b': ('Wing', 'Jimi', 'JimiWing', 'urn:application:musicgame-song:other_bass'),
                      'c': ('Other', 'Band', '', 'urn:application:musicgame-song:other2_bass')})
        result = self.library.import_favorites(json.dumps({'FavoritesListRoot': {'FavoritesList': ['blinFeel', 'JimiWing', 'Missing']}}).encode())
        self.assertEqual(self.favorites(), ['Feel/Blind', 'Wing/Jimi'])
        self.assertEqual((result['matched'], result['unmatched']), (2, 1))

    def test_favorite_import_reads_an_encrypted_profile_and_ignores_its_song_lists(self):
        self.catalog({'a': ('Wing', 'Jimi', 'JimiWing', 'urn:x:jimiwing_bass'),
                      'b': ('Feel', 'Blind', 'blinFeel', 'urn:x:blinfeel_bass')})
        payload = json.dumps({'FavoritesListRoot': {'FavoritesList': ['JimiWing']},
                              'SongListsRoot': {'SongLists': [['blinFeel']]}}).encode() + b'\0'
        compressed = zlib.compress(payload)
        compressed += bytes(-len(compressed) % 16)
        profile = b'EVAS' + bytes(12) + struct.pack('<I', len(payload)) + AES.new(PROFILE_KEY, AES.MODE_ECB).encrypt(compressed)
        result = self.library.import_favorites(profile)
        self.assertEqual(self.favorites(), ['Wing/Jimi'])
        self.assertEqual((result['matched'], result['unmatched']), (1, 0))
        with self.assertRaisesRegex(ImportFailure, 'profile'):
            self.library.import_favorites(profile[:-16])
        with self.assertRaisesRegex(ImportFailure, 'profile'):
            self.library.import_favorites(b'not a profile')

    def test_favorites_survive_reindexing_a_changed_file(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.set_favorite(ids['Song/Band'], True)
        file = self.folder / 'a.psarc'
        stamp = file.stat()
        os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
        with patch('tabplayer.scanner.read_metadata', wraps=metadata) as reader:
            self.library.scan()
            self.assertEqual(reader.call_count, 1)
        self.assertEqual(self.favorites(), ['Song/Band'])

    def test_unreadable_file_is_retried_unchanged_and_keeps_its_songs_and_favorites(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.set_favorite(ids['Song/Band'], True)
        (self.folder / 'new.psarc').write_bytes(b'fake')
        file = self.folder / 'a.psarc'
        stamp = file.stat()
        os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
        with patch('tabplayer.scanner.read_metadata', side_effect=PermissionError('locked')):
            self.library.scan()
        self.assertEqual(self.library.status()['skipped'], 2)
        self.assertEqual(self.favorites(), ['Song/Band'])
        # Neither file changed again: the next scan must still read both.
        songs = {'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass'), 'new': ('New', 'Band', 'NewKey', 'urn:x:new_bass')}
        with patch('tabplayer.scanner.read_metadata', lambda path: [dict(metadata(file)[0], title=songs[path.stem][0], selector=songs[path.stem][3])]):
            self.library.scan()
        self.assertEqual(self.library.status()['skipped'], 0)
        self.assertEqual(self.library.page()['total'], 2)
        self.assertEqual(self.favorites(), ['Song/Band'])

    def test_favorites_return_after_a_file_was_briefly_unparseable(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.set_favorite(ids['Song/Band'], True)
        file = self.folder / 'a.psarc'
        for attempt, reader in enumerate((ImportFailure('Invalid PSARC table of contents.'), metadata)):
            stamp = file.stat()
            os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
            with patch('tabplayer.scanner.read_metadata', side_effect=reader):
                self.library.scan()
            self.assertEqual(self.favorites(), ['Song/Band'] if attempt else [])
        self.assertEqual(self.library.page()['total'], 1)

    def test_favorites_from_an_older_catalog_are_migrated(self):
        ids, _ = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        with self.library.connect() as db:
            db.executescript("""DROP TABLE favorites;
              CREATE TABLE favorites (song TEXT PRIMARY KEY REFERENCES songs(id) ON DELETE CASCADE);""")
            db.execute('INSERT INTO favorites VALUES (?)', (ids['Song/Band'],))
        reopened = Library(self.base / 'catalog.sqlite3', self.base / 'media')
        with reopened.connect() as db:
            self.assertNotIn('REFERENCES', db.execute("SELECT sql FROM sqlite_master WHERE name='favorites'").fetchone()[0])
        self.assertEqual([s['title'] for s in reopened.page(favorites=True)['items']], ['Song'])
        reopened.close()

    def test_odd_manifest_values_never_stop_the_files_after_them(self):
        def metadata(path):
            names = dict(title=None, artist=None, album=1979) if path.stem == 'a' else dict(title='Later', artist='Band', album='')
            # Two songs sharing one selector cannot both be stored.
            return [dict(selector='', duration=1, tuning=['E', 'A', 'D', 'G'], format='Rocksmith 2014', cover=None, **names)] * (2 if path.stem == 'b' else 1)
        self.source.unlink()
        for stem in 'abc':
            (self.folder / f'{stem}.psarc').write_bytes(b'fake')
        self.library.add_root(str(self.folder))
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()
        status = self.library.status()
        self.assertEqual((status['error'], status['skipped']), ('', 1))
        self.assertEqual(sorted((s['title'], s['artist'], s['album']) for s in self.library.page()['items']),
                         [('Later', 'Band', ''), ('a', '', '1979')])
        self.assertEqual(self.library.page(query='1979')['total'], 1)

    def test_every_column_sorts_both_ways_with_unknown_values_last(self):
        songs = {  # stem: (year, duration, pitches)
            'a': (1999, 30, [28, 33, 38, 43]), 'b': ('1971', 10, [23, 28, 33, 38, 43]), 'c': (None, 20, [26, 33, 38, 43]),
            'd': (0, 40, None), 'e': ('unknown', 50, [28, 33, 38, 43]), 'f': (1971.0, 60, [26, 31, 36, 41])}

        def metadata(path):
            year, duration, pitches = songs[path.stem]
            return [dict(selector='', title=path.stem.upper(), artist='Band' if path.stem < 'd' else 'Act', album='',
                         year=year, duration=duration, tuning=['E', 'A', 'D', 'G'], pitches=pitches,
                         format='Rocksmith 2014', cover=None)]
        self.source.unlink()
        for stem in songs:
            (self.folder / f'{stem}.psarc').write_bytes(b'fake')
        self.library.add_root(str(self.folder))
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()

        def order(sort, descending=False):
            return ''.join(s['title'] for s in self.library.page(sort=sort, descending=descending)['items'])
        self.assertEqual([(s['title'], s['year']) for s in self.library.page(sort='year')['items']],
                         [('F', 1971), ('B', 1971), ('A', 1999), ('D', None), ('E', None), ('C', None)])
        self.assertEqual(order('year', True), 'AFBDEC')
        self.assertEqual(order('title'), 'ABCDEF')
        self.assertEqual(order('title', True), 'FEDCBA')
        self.assertEqual(order('nonsense'), 'ABCDEF')
        self.assertEqual(order('artist'), 'DEFABC')
        self.assertEqual(order('artist', True), 'ABCDEF')
        self.assertEqual(order('duration'), 'BCADEF')
        self.assertEqual(order('duration', True), 'FEDACB')
        # Five-string B, then D standard, drop D, E standard; no known tuning last.
        self.assertEqual(order('tuning'), 'BFCEAD')
        self.assertEqual(order('tuning', True), 'EACFBD')
        self.assertEqual(self.library.page(query='1971')['total'], 2)

    def test_creation_dates_sort_newest_first_with_unknown_dates_last(self):
        _, metadata = self.catalog({'a': ('Old', 'Band', '', 'a'), 'b': ('New', 'Band', '', 'b'), 'c': ('Middle', 'Band', '', 'c')})
        # Like files copied here from elsewhere: created just now, last changed years ago.
        # The earlier of the two counts.
        for stem, stamp in {'a': 1_600_000_000, 'b': 1_700_000_000, 'c': 1_650_000_000}.items():
            os.utime(self.folder / f'{stem}.psarc', (stamp, stamp))
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()

        def order(descending):
            return [(s['title'], s['created']) for s in self.library.page(sort='created', descending=descending)['items']]
        self.assertEqual(order(True), [('New', 1_700_000_000), ('Middle', 1_650_000_000), ('Old', 1_600_000_000)])
        self.assertEqual(order(False), [('Old', 1_600_000_000), ('Middle', 1_650_000_000), ('New', 1_700_000_000)])
        with self.library.connect() as db:
            db.execute("UPDATE files SET created=NULL WHERE path LIKE '%b.psarc'")
        self.assertEqual([title for title, _ in order(True)], ['Middle', 'Old', 'New'])
        self.assertEqual([title for title, _ in order(False)], ['Old', 'Middle', 'New'])

    def test_catalogs_without_creation_dates_get_them_without_reading_files_again(self):
        ids, _ = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.close()
        with self.library.connect() as db:
            db.execute('ALTER TABLE files DROP COLUMN created')
            db.execute('PRAGMA user_version=3')
        reopened = Library(self.base / 'catalog.sqlite3', self.base / 'media')
        self.assertIsNone(reopened.page()['items'][0]['created'])
        revision = reopened.status()['revision']
        with patch('tabplayer.scanner.read_metadata', side_effect=AssertionError('Unchanged files must not be parsed')):
            reopened.scan()
            self.assertGreater(reopened.status()['revision'], revision)
            revision = reopened.status()['revision']
            reopened.scan()  # Once filled in, an unchanged file changes nothing.
        self.assertEqual(reopened.status()['revision'], revision)
        stat = (self.folder / 'a.psarc').stat()
        expected = int(min(getattr(stat, 'st_birthtime', stat.st_mtime), stat.st_mtime))
        self.assertEqual([(s['id'], s['created']) for s in reopened.page()['items']], [(ids['Song/Band'], expected)])
        reopened.close()

    def test_catalogs_without_release_years_are_migrated_and_files_read_again(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.close()
        with self.library.connect() as db:
            db.execute('DROP INDEX songs_year')
            db.execute('ALTER TABLE songs DROP COLUMN year')
            db.execute('UPDATE files SET version=1')
            db.execute('PRAGMA user_version=1')
        reopened = Library(self.base / 'catalog.sqlite3', self.base / 'media')
        self.assertIsNone(reopened.page()['items'][0]['year'])
        with patch('tabplayer.scanner.read_metadata', lambda path: [dict(metadata(path)[0], year=2003)]):
            reopened.scan()
        self.assertEqual([(s['id'], s['year']) for s in reopened.page(sort='year')['items']], [(ids['Song/Band'], 2003)])
        reopened.close()

    def test_revision_only_moves_when_the_catalog_changes(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        revision = self.library.status()['revision']
        self.assertEqual(self.library.page()['revision'], revision)
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()
        self.assertEqual(self.library.status()['revision'], revision)
        self.assertEqual(self.library.set_favorite(ids['Song/Band'], True)['revision'], revision + 1)
        self.assertEqual(self.library.set_favorite(ids['Song/Band'], True)['revision'], revision + 1)
        (self.folder / 'b.psarc').write_bytes(b'fake')
        with patch('tabplayer.scanner.read_metadata', lambda path: [dict(metadata(self.folder / 'a.psarc')[0], title='New', selector='n')]):
            self.library.scan()
        self.assertGreater(self.library.status()['revision'], revision + 1)
        self.assertEqual(self.library.page()['total'], 2)

    def test_reindexed_and_removed_songs_leave_no_stale_search_rows(self):
        ids, metadata = self.catalog({'a': ('Oldname', 'Band', 'SongKey', 'urn:x:song_bass')})
        file = self.folder / 'a.psarc'
        stamp = file.stat()
        os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
        with patch('tabplayer.scanner.read_metadata', lambda path: [dict(metadata(path)[0], title='Newname')]):
            self.library.scan()
        self.assertEqual((self.library.page(query='oldname')['total'], self.library.page(query='newname')['total']), (0, 1))
        with self.library.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM song_search').fetchone()[0], 1)

    def test_search_rows_from_an_older_catalog_are_migrated(self):
        ids, metadata = self.catalog({'a': ('Oldname', 'Band', 'SongKey', 'urn:x:song_bass')})
        with self.library.connect() as db:
            db.execute('DELETE FROM song_search')
            db.execute('INSERT INTO song_search(rowid,id,words) VALUES (7,?,?)', (ids['Oldname/Band'], 'Oldname Band'))
            db.execute('PRAGMA user_version=0')
        reopened = Library(self.base / 'catalog.sqlite3', self.base / 'media')
        self.assertEqual(reopened.page(query='oldname')['total'], 1)
        file = self.folder / 'a.psarc'
        stamp = file.stat()
        os.utime(file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000000))
        with patch('tabplayer.scanner.read_metadata', lambda path: [dict(metadata(path)[0], title='Newname')]):
            reopened.scan()
        self.assertEqual((reopened.page(query='oldname')['total'], reopened.page(query='newname')['total']), (0, 1))
        reopened.close()

    def test_removed_folders_leave_no_rows_and_favorites_return_with_the_folder(self):
        ids, metadata = self.catalog({'a': ('Song', 'Band', 'SongKey', 'urn:x:song_bass')})
        self.library.set_favorite(ids['Song/Band'], True)
        self.library.remove_root(self.library.status()['roots'][0]['id'])
        self.library.scan()
        with self.library.connect() as db:
            counts = [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('files', 'songs', 'song_search')]
        self.assertEqual(counts, [0, 0, 0])
        self.library.add_root(str(self.folder))
        with patch('tabplayer.scanner.read_metadata', metadata):
            self.library.scan()
        self.assertEqual(self.favorites(), ['Song/Band'])
        self.assertEqual(self.library.page(query='song')['total'], 1)

    def test_only_old_leftovers_of_a_killed_run_are_removed(self):
        media = self.base / 'media'
        old, recent, clip = media / 'preview-old', media / 'preview-recent', media / 'kept.wav'
        for folder in (old, recent):
            folder.mkdir()
            (folder / 'source.wem').write_bytes(b'partial')
        clip.write_bytes(b'clip')
        for item in (old, clip):
            os.utime(item, (time.time() - 7200, time.time() - 7200))
        remove_leftovers(media, 'preview-*', '*.tmp')
        self.assertEqual(sorted(p.name for p in media.iterdir()), ['kept.wav', 'preview-recent'])

    def wait_job(self, jobs, key):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = jobs.get(key)
            if job['state'] in ('ready', 'error', 'cancelled'):
                self.assertNotEqual(job['state'], 'error', job.get('error'))
                return job
            time.sleep(.01)
        self.fail('Media job did not finish')


class PipeTests(unittest.TestCase):
    def test_wave_can_parse_a_pipe_without_system_seeking(self):
        data = io.BytesIO()
        with wave.open(data, 'wb') as output:
            output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
            output.writeframes(b'\0' * 48000 * 4)

        class Pipe:
            def read(self, size=-1):
                return source.read(size)
        source = io.BytesIO(data.getvalue())
        with wave.open(ForwardReader(Pipe()), 'rb') as clip:
            self.assertEqual(clip.getframerate(), 48000)
            self.assertEqual(len(clip.readframes(24000)), 96000)

    def test_pack_audio_follows_the_selected_song_and_its_preview_bank(self):
        class Archive:
            files = dict.fromkeys(['audio/a.bnk', 'audio/a_preview.bnk', 'audio/b.bnk',
                                  'audio/100.wem', 'audio/101.wem', 'audio/200.wem'])

            def read(self, name):
                audio_id = {'audio/a.bnk': 100, 'audio/a_preview.bnk': 101, 'audio/b.bnk': 200}[name]
                return b'DIDX' + struct.pack('<IIII', 12, audio_id, 0, 1)
        archive = Archive()
        self.assertEqual(rocksmith_audio(archive, {'SongBank': 'b.bnk'}), 'audio/200.wem')
        self.assertEqual(rocksmith_audio(archive, {'PreviewBankPath': 'a_preview.bnk'}, preview=True), 'audio/101.wem')

    def test_rs1_compatibility_audio_comes_from_the_game_songs_archive(self):
        class Archive:
            def __init__(self, path, banks):
                self.path, self.banks = path, banks
                self.files = dict.fromkeys([f'audio/{b}' for b in banks] + [f'audio/{i}.wem' for i in banks.values()])
                self.entries = {}

            def read(self, name):
                return b'DIDX' + struct.pack('<IIII', 12, self.banks[Path(name).name], 0, 1)
        with tempfile.TemporaryDirectory() as temp:
            game = Path(temp)
            (game / 'dlc').mkdir()
            (game / 'songs.psarc').touch()
            pack = Archive(game / 'dlc' / 'rs1compatibilitydlc_p.psarc', {'song_two.bnk': 7})
            songs = Archive(game / 'songs.psarc', {'song_one.bnk': 100, 'song_one_preview.bnk': 101})
            with patch('tabplayer.rocksmith.Psarc', return_value=songs), \
                 patch('tabplayer.rocksmith.rocksmith_bass', return_value=[{'SongKey': 'one'}, {'SongKey': 'two'}]):
                attrs = {'SongBank': 'song_one.bnk', 'PreviewBankPath': 'song_one_preview.bnk'}
                self.assertEqual(find_audio(pack, attrs), (songs, 'audio/100.wem'))
                self.assertEqual(find_audio(pack, attrs, preview=True), (songs, 'audio/101.wem'))
                # A song's own bank always wins over the game's.
                self.assertEqual(find_audio(pack, {'SongBank': 'song_two.bnk'}), (pack, 'audio/7.wem'))
                self.assertIsNone(find_audio(pack, {'SongBank': 'song_missing.bnk'}))
                (game / 'songs.psarc').unlink()
                self.assertIsNone(find_audio(pack, attrs))

    def test_mac_rocksmith_archives_are_not_indexed(self):
        self.assertTrue(is_song_file('artist_song_v1_p.psarc'))
        self.assertTrue(is_song_file('Track.SONG'))
        self.assertFalse(is_song_file('artist_song_v1_m.psarc'))
        self.assertFalse(is_song_file('CHERUBROCK_M.PSARC'))
