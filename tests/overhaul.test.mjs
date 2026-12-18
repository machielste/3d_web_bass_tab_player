import test from 'node:test';
import assert from 'node:assert/strict';
import { jobText, resultText } from '../static/overhaul.js';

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
