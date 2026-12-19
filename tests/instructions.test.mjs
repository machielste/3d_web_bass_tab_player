import test from 'node:test';
import assert from 'node:assert/strict';
import { StandingInstructions } from '../static/instructions.js';

// Just enough of the page for one set of controls, and a server that records requests.
function page(answers) {
  const elements = {}, sent = [];
  const element = () => ({ value: '', open: false, disabled: false, textContent: '', listeners: {},
    addEventListener(type, listener) { this.listeners[type] = listener; },
    fire(type) { return this.listeners[type]?.(); } });
  globalThis.document = { getElementById: id => (elements[id] ??= element()) };
  globalThis.fetch = async (url, options) => {
    sent.push({ url, body: options?.body ? JSON.parse(options.body) : undefined });
    const answer = answers.shift();
    return { ok: !answer.error, json: async () => answer };
  };
  return { part: name => elements[`transcribe-guidance${name}`], sent };
}

const DEFAULT = { guidance: 'Fix what you hear.', is_default: true };
// Opening the controls loads in the background.
const open = async part => { part('').open = true; part('').fire('toggle'); await new Promise(resolve => setTimeout(resolve)); };

test('opening the standing instructions shows the current text', async () => {
  const { part, sent } = page([DEFAULT]);
  new StandingInstructions('transcribe');
  await open(part);
  assert.equal(sent[0].url, '/api/review/guidance?mode=overhaul');
  assert.equal(part('-text').value, 'Fix what you hear.');
  assert.equal(part('-status').textContent, 'Using the default instructions.');
  assert.ok(part('-reset').disabled);
});

test('an edit nobody saved is saved when a pass starts, and only then', async () => {
  const { part, sent } = page([DEFAULT, { guidance: 'Keep slides.', is_default: false }]);
  const instructions = new StandingInstructions('transcribe');
  await instructions.saveChanges(); // Never opened: nothing to save.
  assert.equal(sent.length, 0);
  await open(part);
  part('-text').value = ' Keep slides. ';
  part('-text').fire('input');
  assert.match(part('-status').textContent, /^Not saved yet/);
  await instructions.saveChanges();
  assert.deepEqual(sent[1], { url: '/api/review/guidance', body: { mode: 'overhaul', text: 'Keep slides.' } });
  assert.equal(part('-status').textContent, 'Saved. Used from the next overhaul on.');
  await instructions.saveChanges();
  assert.equal(sent.length, 2);
});

test('a failed save stops the pass from starting', async () => {
  const { part } = page([DEFAULT, { error: 'The transcriber is busy.' }]);
  const instructions = new StandingInstructions('transcribe');
  await open(part);
  part('-text').value = 'Something else';
  await assert.rejects(instructions.saveChanges(), /busy/);
});
