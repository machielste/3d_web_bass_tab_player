import test from 'node:test';
import assert from 'node:assert/strict';
import { followUps, transcriptionRequest } from '../static/transcribe.js';

test('a new transcription defaults to four strings in EADG, Combined', () => {
  assert.deepEqual(transcriptionRequest({ path: ' "C:\Music\Song.mp3" ', tuning: 'EADG', style: '', agent: 'astra' }),
    { path: 'C:\Music\Song.mp3', tuning: 'EADG', style: 'combined', agent: 'astra', request: '', video: '' });
  assert.deepEqual(transcriptionRequest({ path: 'D:\a.flac', tuning: 'BEADG', style: 'balanced', agent: '' }),
    { path: 'D:\a.flac', tuning: 'BEADG', style: 'balanced', agent: '', request: '', video: '' });
  assert.equal(transcriptionRequest({ path: 'x', tuning: 'DADG' }).tuning, 'DADG');
  assert.equal(transcriptionRequest({ path: 'x', tuning: 'seven' }).tuning, 'EADG');
  assert.equal(transcriptionRequest({ path: 'x' }).tuning, 'EADG');
});

test('a request and a cover video steer the AI pass, so they go only with an agent', () => {
  const steered = transcriptionRequest({ path: 'x', agent: 'astra', request: ' The intro is slapped. ', video: ' "D:/Covers/Stay.mp4" ' });
  assert.equal(steered.request, 'The intro is slapped.');
  assert.equal(steered.video, 'D:/Covers/Stay.mp4');
  const alone = transcriptionRequest({ path: 'x', agent: '', request: 'The intro is slapped.', video: 'D:/Covers/Stay.mp4' });
  assert.deepEqual([alone.request, alone.video], ['', '']);
});

test('after transcribing, an agent or nothing can follow', () => {
  const choices = followUps([{ id: 'astra', name: 'GPT-6.3 Astra', available: false }]);
  assert.deepEqual(choices.map(choice => choice.id), ['astra', '']);
  assert.ok(choices.at(-1).available);
});
