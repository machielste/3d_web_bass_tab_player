import test from 'node:test';
import assert from 'node:assert/strict';
import { followUps, transcriptionRequest } from '../static/transcribe.js';

test('a new transcription defaults to four strings in EADG, Combined', () => {
  assert.deepEqual(transcriptionRequest({ path: ' "C:\Music\Song.mp3" ', tuning: 'EADG', style: '', agent: 'astra' }),
    { path: 'C:\Music\Song.mp3', tuning: 'EADG', style: 'combined', agent: 'astra', request: '' });
  assert.deepEqual(transcriptionRequest({ path: 'D:\a.flac', tuning: 'BEADG', style: 'balanced', agent: '' }),
    { path: 'D:\a.flac', tuning: 'BEADG', style: 'balanced', agent: '', request: '' });
  assert.equal(transcriptionRequest({ path: 'x', tuning: 'DADG' }).tuning, 'DADG');
  assert.equal(transcriptionRequest({ path: 'x', tuning: 'seven' }).tuning, 'EADG');
  assert.equal(transcriptionRequest({ path: 'x' }).tuning, 'EADG');
});

test('a request steers the AI pass, so it goes only with an agent', () => {
  assert.equal(transcriptionRequest({ path: 'x', agent: 'astra', request: ' The intro is slapped. ' }).request, 'The intro is slapped.');
  assert.equal(transcriptionRequest({ path: 'x', agent: '', request: 'The intro is slapped.' }).request, '');
});

test('after transcribing, an agent or nothing can follow', () => {
  const choices = followUps([{ id: 'astra', name: 'GPT-6.3 Astra', available: false }]);
  assert.deepEqual(choices.map(choice => choice.id), ['astra', '']);
  assert.ok(choices.at(-1).available);
});
