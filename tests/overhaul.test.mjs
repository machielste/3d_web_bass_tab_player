import test from 'node:test';
import assert from 'node:assert/strict';
import { agentNote, jobText, resultText, transcriptionOutcome } from '../static/overhaul.js';

test('a background pass names its song and where it is', () => {
  const job = { mode: 'overhaul', title: 'Stay', state: 'running', messages: ['Starting', 'Reading the notes'] };
  assert.equal(jobText(job), 'AI Overhaul · Stay · Reading the notes');
  assert.equal(jobText({ ...job, state: 'done', result: { version: 4 } }), 'AI Overhaul · Stay · v4 is ready');
  assert.equal(jobText({ ...job, state: 'done', result: { version: null } }), 'AI Overhaul · Stay · no changes');
  assert.equal(jobText({ ...job, state: 'failed' }), 'AI Overhaul · Stay · failed');
  assert.equal(jobText({ ...job, mode: 'revise' }), 'AI revision · Stay · Reading the notes');
});

test('a result says what happened, also when nothing did', () => {
  assert.equal(resultText({ version: 3, kinds: { added: 2, technique: 5 } }), 'Version 3 is ready. Notes: 2 added, 5 given other techniques.');
  assert.equal(resultText({ version: 3 }), 'Version 3 is ready.');
  assert.match(resultText({ version: null }), /no new version/);
});

test('a new song names its stage, its new versions and a failed pass', () => {
  const job = { mode: 'transcribe', title: 'Twilight River', state: 'running', messages: ['Starting', 'Separating bass (3%)'] };
  assert.equal(jobText(job), 'New song · Twilight River · Separating bass (3%)');
  const done = { ...job, state: 'done', source: 's', result: { notes: 977, overhaul: { version: 2, kinds: { changed: 254 } } } };
  assert.equal(jobText(done), 'New song · Twilight River · v2 is ready');
  assert.equal(transcriptionOutcome(done), 'Version 1 is ready with 977 notes. Version 2 is ready. Notes: 254 retimed or repitched.');
  const failedPass = { ...done, result: { notes: 977, overhaul: null, overhaul_error: 'Codex stopped with an error: usage limit' } };
  assert.equal(jobText(failedPass), 'New song · Twilight River · v1 is ready, the AI pass failed');
  assert.match(transcriptionOutcome(failedPass), /^Version 1 is ready with 977 notes\. The AI pass did not work: Codex/);
  const stopped = { ...done, result: { overhaul: null, overhaul_error: 'Cancelled. Nothing was changed.' } };
  assert.equal(transcriptionOutcome(stopped), 'Version 1 is ready. The AI pass was cancelled.');
  assert.equal(jobText({ ...done, result: { overhaul: null } }), 'New song · Twilight River · v1 is ready');
  assert.equal(transcriptionOutcome({ ...job, state: 'cancelled' }), 'Cancelled. No song was made.');
  assert.equal(transcriptionOutcome({ ...job, state: 'failed', error: 'CUDA out of memory' }), 'It did not work: CUDA out of memory');
});

test('an agent says whether it hears the recording', () => {
  assert.match(agentNote({ name: 'GPT-6.3 Astra', hears: true }), /^GPT-6\.3 Astra listens to excerpts/);
  assert.match(agentNote({ name: 'Claude', hears: false }), /^Claude can neither hear/);
  assert.equal(agentNote(undefined), '');
});
