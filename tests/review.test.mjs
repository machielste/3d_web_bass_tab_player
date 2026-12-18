import test from 'node:test';
import assert from 'node:assert/strict';
import { changedNotes, changeTimes } from '../static/review.js';

const note = (time, string, fret) => ({ time, end: time + .25, string, fret });

test('changed notes are found by time, lane and fret, with who made the change', () => {
  const notes = [note(1, 0, 3), note(1, 1, 3), note(2.000003, 2, 5), note(3, 0, 7)];
  const changes = [
    { kind: 'changed', origin: 'requested', before: { time: 1, lane: 0, fret: 1 }, after: { time: 1, lane: 1, fret: 3 } },
    { kind: 'added', origin: 'own', after: { time: 2, lane: 2, fret: 5 } },
    { kind: 'removed', origin: 'own', before: { time: 3, lane: 0, fret: 7 } },
    { kind: 'refingered', after: { time: 4, lane: 3, fret: 0 } }
  ];
  assert.deepEqual([...changedNotes(notes, changes)], [[notes[1], 'requested'], [notes[2], 'own']]);
});

test('native notes are found by id, also when only a technique changed or a neighbour is identical', () => {
  const notes = [{ id: 'n1', ...note(1, 0, 3) }, { id: 'n2', ...note(1, 0, 3) }, { id: 'n3', ...note(2, 0, 3) }];
  const changes = [{ kind: 'technique', origin: 'requested', before: { id: 'n2' }, after: { id: 'n2', time: 1, lane: 0, fret: 3 } },
    { kind: 'changed', origin: 'own', after: { id: 'n3', time: 99, lane: 2, fret: 9 } },
    { kind: 'removed', origin: 'own', before: { id: 'n9' } }, { kind: 'added', after: { id: 'gone', time: 1, lane: 0, fret: 3 } }];
  assert.deepEqual([...changedNotes(notes, changes)], [[notes[1], 'requested'], [notes[2], 'own']]);
});

test('changes from versions without origins count as requested', () => {
  const notes = [note(1, 0, 3)];
  assert.deepEqual([...changedNotes(notes, [{ kind: 'added', after: { time: 1, lane: 0, fret: 3 } }]).values()], ['requested']);
});

test('change times are sorted and nearby changes merge into one stop', () => {
  const changes = [
    { after: { time: 12 } }, { before: { time: 3 } }, { after: { time: 3.1 } }, { after: { time: 7 } }
  ];
  assert.deepEqual(changeTimes(changes), [3, 7, 12]);
  assert.deepEqual(changeTimes([]), []);
});
