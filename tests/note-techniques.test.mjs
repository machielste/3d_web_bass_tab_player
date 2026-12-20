import test from 'node:test';
import assert from 'node:assert/strict';
import {
  TECHNIQUE_ICONS, chipGlyph, drawChip, drawIcon, fretAt, noteAppearance, noteAppearances, slideCorners, slideTarget,
  trailDirection, trailStart, trailTime
} from '../static/note-techniques.js';
import { HandPositionTrack, NoteIndex } from '../static/timeline.js';

test('techniques become icons on the note, and nothing the note already shows is repeated', () => {
  assert.deepEqual(noteAppearance({ fret: 5 }), { label: '5', ghost: false, harmonic: false, icons: [], chip: null, slideEnd: null });
  // Icons keep a fixed order, whatever order the chart lists them in. A
  // slapped ghost note keeps its number and its slap mark goes on a dark chip.
  assert.deepEqual(noteAppearance({ fret: 5, techniques: ['palm_mute', 'ghost', 'slap'] }),
    { label: '5', ghost: true, harmonic: false, icons: ['slap', 'palm_mute'], chip: 'slap', slideEnd: null });
  assert.equal(noteAppearance({ fret: 15, techniques: ['ghost', 'pop'] }).chip, 'pop');
  // Any other ghost note shows an × instead of its number.
  assert.deepEqual(noteAppearance({ fret: 5, techniques: ['palm_mute', 'ghost'] }),
    { label: '×', ghost: true, harmonic: false, icons: ['palm_mute'], chip: null, slideEnd: null });
  assert.equal(noteAppearance({ fret: 5, techniques: ['slap'] }).chip, null);
  // The diamond is the harmonic mark; only a pinch harmonic adds an icon.
  assert.deepEqual(noteAppearance({ fret: 12, techniques: ['pinch_harmonic', 'harmonic', 'pop', 'bend'] }),
    { label: '12', ghost: false, harmonic: true, icons: ['pop', 'bend', 'pinch_harmonic'], chip: null, slideEnd: null });
  assert.deepEqual(noteAppearance({ fret: 7, techniques: ['harmonic'] }).icons, []);
  // Slides have no label or icon: the diagonal trail is the slide mark.
  assert.deepEqual(noteAppearance({ fret: 7, slide_to: 12, slide_unpitched_to: 15 }).icons, []);
  assert.ok(Object.keys(TECHNIQUE_ICONS).every(name => TECHNIQUE_ICONS[name].width > 0));
});

test('open strings and slides to them never print a 0', () => {
  assert.equal(noteAppearance({ fret: 0 }).label, null);
  assert.equal(noteAppearance({ fret: 0, techniques: ['ghost'] }).label, '×');
  assert.equal(noteAppearance({ fret: 0, slide_to: 5 }).label, null);
  assert.equal(noteAppearance({ fret: 7, slide_to: 0 }).slideEnd, null);
});

test('a slide shows its end only where no note already does', () => {
  const pitched = { time: 1, end: 2, string: 1, fret: 5, slide_to: 7 };
  assert.equal(noteAppearance(pitched).slideEnd, '7');
  assert.equal(noteAppearance(pitched, true).slideEnd, null);
  assert.equal(noteAppearance({ fret: 12, slide_unpitched_to: 3 }).slideEnd, 'slide_down');
  assert.equal(noteAppearance({ fret: 3, slide_unpitched_to: 12 }).slideEnd, 'slide_up');
  // A pitched slide defines the path when a chart carries both kinds.
  assert.equal(noteAppearance({ fret: 3, slide_to: 5, slide_unpitched_to: 12 }).slideEnd, '5');
  const landing = { time: 2.04, end: 3, string: 1, fret: 7 };
  const elsewhere = [{ time: 2, end: 3, string: 2, fret: 7 }, { time: 2, end: 3, string: 1, fret: 8 },
    { time: 2.5, end: 3, string: 1, fret: 7 }];
  assert.equal(noteAppearances([pitched, landing]).get(pitched).slideEnd, null);
  assert.equal(noteAppearances([pitched, ...elsewhere]).get(pitched).slideEnd, '7');
  assert.equal(noteAppearances([pitched, landing]).get(landing).label, '7');
});

test('icons are painted in ink with their own canvas paths', () => {
  const calls = [];
  const context = new Proxy({}, {
    get: (target, name) => (name in target ? target[name] : (...args) => calls.push([name, ...args])),
    set: (target, name, value) => { target[name] = value; return true; }
  });
  for (const name of Object.keys(TECHNIQUE_ICONS)) {
    calls.length = 0;
    drawIcon(context, name, 64, 49);
    assert.ok(calls.some(([call]) => call === 'fill' || call === 'stroke' || call === 'fillText'), name);
    assert.equal(calls[0][0], 'save'); assert.equal(calls.at(-1)[0], 'restore');
  }
  assert.equal(context.fillStyle, '#0a1118');
});

test('a chip is a dark rounded square with the icon in the note colour on top', () => {
  const calls = [], styles = [];
  const context = new Proxy({}, {
    get: (target, name) => (name in target ? target[name] : (...args) => calls.push([name, ...args])),
    set: (target, name, value) => { if (name === 'fillStyle') styles.push(value); target[name] = value; return true; }
  });
  drawChip(context, 'pop', 64, 49, '#66b7f1');
  assert.deepEqual(styles, ['#0a1118', '#66b7f1']);
  const names = calls.map(([name]) => name);
  assert.ok(names.indexOf('roundRect') < names.indexOf('fill'));
  assert.ok(names.lastIndexOf('fill') > names.indexOf('scale'));
  assert.equal(names[0], 'save'); assert.equal(names.at(-1), 'restore');
  assert.equal(chipGlyph('pop', '#66b7f1'), 'pop@#66b7f1');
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

test('hammer-ons and pull-offs print H and P on the note they arrive at, open strings too', () => {
  assert.deepEqual(noteAppearance({ fret: 9, techniques: ['hammer_on'] }).icons, ['hammer_on']);
  assert.deepEqual(noteAppearance({ fret: 7, techniques: ['palm_mute', 'pull_off'] }).icons, ['pull_off', 'palm_mute']);
  const open = noteAppearance({ fret: 0, techniques: ['pull_off'] });
  assert.deepEqual([open.label, open.icons], [null, ['pull_off']]);
  // A hammer-on that slides keeps both marks: the letter and the trail.
  assert.deepEqual(noteAppearance({ time: 1, end: 2, fret: 5, techniques: ['hammer_on'], slide_to: 7 }),
    { label: '5', ghost: false, harmonic: false, icons: ['hammer_on'], chip: null, slideEnd: '7' });
  const calls = [];
  const context = new Proxy({}, {
    get: (target, name) => (name in target ? target[name] : (...args) => calls.push([name, ...args])),
    set: (target, name, value) => { target[name] = value; return true; }
  });
  drawIcon(context, 'hammer_on', 64, 49);
  drawIcon(context, 'pull_off', 64, 49);
  assert.deepEqual(calls.filter(([name]) => name === 'fillText').map(([, text]) => text), ['H', 'P']);
});

test('a slide path waits, arrives early, holds and turns back, and seeking lands on it', () => {
  const wait = { time: 10, end: 14, fret: 5, slide_to: 9, slide_path: [{ at: .5, fret: 5 }] };
  assert.deepEqual([9, 11, 12, 13, 14, 15].map(time => fretAt(wait, time)), [5, 5, 5, 7, 9, 9]);
  const early = { time: 10, end: 14, fret: 5, slide_to: 7, slide_path: [{ at: .25, fret: 7 }] };
  assert.deepEqual([10, 10.5, 11, 13].map(time => fretAt(early, time)), [5, 6, 7, 7]);
  const scoop = { time: 0, end: 4, fret: 7, slide_to: 7, slide_path: [{ at: .25, fret: 9 }, { at: .5, fret: 7 }] };
  assert.deepEqual([0, .5, 1, 1.5, 2, 3, 4].map(time => fretAt(scoop, time)), [7, 8, 9, 8, 7, 7, 7]);
  assert.deepEqual(slideCorners(scoop), [[0, 7], [1, 9], [2, 7], [4, 7]]);
  // Old single-target slides are unchanged, and so are unpitched slides without points.
  assert.deepEqual(slideCorners({ time: 1, end: 3, fret: 5, slide_to: 9 }), [[1, 5], [3, 9]]);
  const trail = { time: 0, end: 4, fret: 5, slide_unpitched_to: 9 };
  assert.equal(fretAt(trail, 2), 7);
  assert.deepEqual(slideCorners(trail), [[0, 5], [4, 9]]);
  // The hand follows the scoop up and back, wherever playback starts.
  const track = new HandPositionTrack([{ ...scoop, time: 10, end: 18, fret: 3, slide_to: 3,
    slide_path: [{ at: .25, fret: 15 }, { at: .5, fret: 3 }], string: 0 }]);
  const top = track.startAt(12);
  assert.ok(top > track.startAt(10) + 6 && top > track.startAt(16) + 6);
  assert.equal(track.startAt(12), top);
});

test('an unpitched slide holds or moves at its points, then trails off the way its last step goes', () => {
  // E7 held for 40% of the note, then trailing down towards 1, as Astra wrote it.
  const hold = { time: 0, end: 4, fret: 7, string: 0, slide_unpitched_to: 1, slide_path: [{ at: .4, fret: 7 }] };
  assert.deepEqual([-1, 0, 1, 1.6, 2.8, 4, 5].map(time => fretAt(hold, time)), [7, 7, 7, 7, 4, 1, 1]);
  assert.deepEqual([trailStart(hold), trailTime(hold), trailDirection(hold)], [7, 1.6, 'slide_down']);
  assert.deepEqual(slideCorners(hold), [[0, 7], [1.6, 7], [4, 1]]);
  // Held on 7, down to 2, then trailing up towards 3: the last step sets the arrow.
  const turn = { time: 0, end: 4, fret: 7, string: 0, slide_unpitched_to: 3,
    slide_path: [{ at: .25, fret: 7 }, { at: .7, fret: 2 }] };
  assert.deepEqual([1, 2.8, 4].map(time => Math.round(fretAt(turn, time) * 1e9) / 1e9), [7, 2, 3]);
  assert.equal(noteAppearance(turn).slideEnd, 'slide_up');
  assert.equal(noteAppearance(hold).slideEnd, 'slide_down');
  // Neither shows a destination fret, only the arrow.
  assert.deepEqual([noteAppearance(turn).label, noteAppearance(turn).icons], ['7', []]);
  // Without points the direction is from the note's own fret, as before.
  assert.equal(noteAppearance({ time: 0, end: 1, fret: 7, slide_unpitched_to: 3 }).slideEnd, 'slide_down');
  assert.equal(noteAppearance({ time: 0, end: 1, fret: 3, slide_unpitched_to: 7 }).slideEnd, 'slide_up');
  // An imported trail that would not move falls back to the note's fret.
  assert.equal(trailDirection({ time: 0, end: 1, fret: 7, slide_unpitched_to: 2, slide_path: [{ at: .5, fret: 2 }] }),
    'slide_down');
  // A hammer-on into a held trail keeps its letter and gets the arrow.
  assert.deepEqual(noteAppearance({ ...hold, techniques: ['hammer_on'] }).icons, ['hammer_on']);
});

test('the hand follows a held trail and its turn, wherever playback starts', () => {
  const turn = { time: 10, end: 18, fret: 12, string: 0, slide_unpitched_to: 15,
    slide_path: [{ at: .25, fret: 12 }, { at: .6, fret: 2 }] };
  const track = new HandPositionTrack([turn]);
  const held = track.startAt(11.5), low = track.startAt(14.9);
  assert.ok(held > low + 6, 'the hold stays high, the turn goes low');
  assert.ok(track.startAt(17.9) > low + 3, 'the trail climbs again');
  track.startAt(17.9);
  assert.equal(track.startAt(11.5), held);
  assert.equal(track.startAt(14.9), low);
  const index = new NoteIndex([turn]);
  assert.deepEqual(index.visible(15, 3), [turn]);
});
