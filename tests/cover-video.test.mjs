import test from 'node:test';
import assert from 'node:assert/strict';
import { CoverVideo, coverNote } from '../static/cover-video.js';

// Just enough of the page for one video field, and a picker that answers once.
function page(answer, ok = true) {
  const elements = {}, sent = [];
  const element = () => ({ value: '', disabled: false, listeners: {},
    addEventListener(type, listener) { this.listeners[type] = listener; } });
  globalThis.document = { getElementById: id => (elements[id] ??= element()) };
  globalThis.fetch = async url => { sent.push(url); return { ok, json: async () => answer }; };
  return { part: name => elements[`overhaul-video${name}`], sent };
}

test('only an agent that watches is offered the video', () => {
  assert.match(coverNote({ name: 'GPT-6.3 Astra', watches: true }), /^GPT-6.3 Astra can look at stills/);
  assert.match(coverNote({ name: 'Claude', watches: false }), /^Claude cannot watch video/);
  assert.equal(coverNote(undefined), '');
});

test('Browse fills in the chosen video, and a closed picker changes nothing', async () => {
  const { part, sent } = page({ path: 'D:\\Covers\\Stay.mp4' });
  const video = new CoverVideo('overhaul', () => assert.fail('no message expected'));
  await video.browse();
  assert.deepEqual(sent, ['/api/review/video/pick']);
  assert.equal(video.path(), 'D:\\Covers\\Stay.mp4');
  assert.equal(part('-browse').disabled, false);
  const closed = page({ path: '' }), again = new CoverVideo('overhaul', () => {});
  closed.part('').value = 'D:\\Covers\\Earlier.mp4';
  await again.browse();
  assert.equal(closed.part('').value, 'D:\\Covers\\Earlier.mp4');
});

test('a picker that cannot open says the path can be pasted', async () => {
  page({ error: 'The Windows video picker could not open.' }, false);
  const messages = [];
  await new CoverVideo('overhaul', text => messages.push(text)).browse();
  assert.deepEqual(messages, ['The Windows video picker could not open. You can also paste the path.']);
});
