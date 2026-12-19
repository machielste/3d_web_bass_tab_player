import test from 'node:test';
import assert from 'node:assert/strict';
import { followUps, transcriptionRequest } from '../static/transcribe.js';

test('a new transcription defaults to four strings, Combined', () => {
  assert.deepEqual(transcriptionRequest({ path: ' "C:\Music\Song.mp3" ', strings: '4', style: '', agent: 'astra' }),
    { path: 'C:\Music\Song.mp3', strings: 4, style: 'combined', agent: 'astra' });
  assert.deepEqual(transcriptionRequest({ path: 'D:\a.flac', strings: '5', style: 'balanced', agent: '' }),
    { path: 'D:\a.flac', strings: 5, style: 'balanced', agent: '' });
  assert.equal(transcriptionRequest({ path: 'x', strings: 'seven' }).strings, 4);
});

test('after transcribing, an agent or nothing can follow', () => {
  const choices = followUps([{ id: 'astra', name: 'GPT-6.3 Astra', available: false }]);
  assert.deepEqual(choices.map(choice => choice.id), ['astra', '']);
  assert.ok(choices.at(-1).available);
});
