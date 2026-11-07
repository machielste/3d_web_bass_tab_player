import test from 'node:test';
import assert from 'node:assert/strict';
import { fretAt, noteAppearance, slideTarget } from '../static/note-techniques.js';
import { HandPositionTrack, NoteIndex } from '../static/timeline.js';

test('technique combinations retain all markers and distinguish ghost notes and harmonics', () => {
  assert.deepEqual(noteAppearance({ fret: 5 }), { label: '5', harmonic: false, markers: [] });
  assert.deepEqual(noteAppearance({ fret: 5, techniques: ['slap', 'ghost', 'palm_mute'] }),
    { label: '×', harmonic: false, markers: ['S', 'PM'] });
  assert.deepEqual(noteAppearance({ fret: 12, techniques: ['pop', 'harmonic', 'pinch_harmonic'] }),
    { label: '12', harmonic: true, markers: ['P', 'H', 'PH'] });
  assert.deepEqual(noteAppearance({ fret: 7, slide_to: 12, slide_unpitched_to: 15 }).markers, ['SL', 'US']);
});

test('slide paths keep absolute fret positions before playback and after arbitrary seeks', () => {
  const up = { time: 10, end: 14, fret: 5, slide_to: 13 };
  assert.deepEqual([9, 10, 11, 12, 14, 15].map(time => fretAt(up, time)), [5, 5, 7, 9, 13, 13]);
  const down = { ...up, fret: 12, slide_to: 0 };
  assert.equal(slideTarget(down), 0);
  assert.equal(fretAt(down, 12), 6);
  assert.equal(fretAt(down, 14), 0);
  const unpitched = { time: 10, end: 14, fret: 12, slide_unpitched_to: 4 };
  assert.equal(slideTarget(unpitched), 4);
  assert.equal(fretAt(unpitched, 12), 8);
  assert.equal(fretAt({ time: 1, end: 1, fret: 5, slide_to: 12 }, 1), 5);
  assert.equal(fretAt({ time: 1, end: 2, fret: 5 }, 1.5), 5);
});

test('seeking into a long slide retains its trail and moves the hand corridor along it', () => {
  const slide = { time: 2, end: 10, fret: 3, string: 0, slide_to: 19 };
  const index = new NoteIndex([slide]), track = new HandPositionTrack([slide]);
  assert.deepEqual(index.visible(6, 3), [slide]);
  assert.ok(track.startAt(6) > track.startAt(2) + 3);
  assert.ok(track.startAt(10) > track.startAt(6) + 3);
  const mid = track.startAt(6);
  track.startAt(10);
  assert.equal(track.startAt(6), mid);
});
