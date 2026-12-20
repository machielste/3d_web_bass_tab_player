import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import * as THREE from 'three';

// Resolve browser vendor URLs to the installed build, retaining the actual
// rendering code. Only the canvas and GPU submission are replaced below.
const modules = new Map();
async function browserModule(file) {
  if (modules.has(file)) return modules.get(file);
  let source = await fs.readFile(new URL(`../static/${file}`, import.meta.url), 'utf8');
  for (const [, path] of source.matchAll(/from '([^']+)'/g)) {
    const url = path === '/vendor/three.module.js'
      ? new URL('../node_modules/three/build/three.module.js', import.meta.url).href
      : path.startsWith('/vendor/lines/')
        ? new URL(`../node_modules/three/examples/jsm/lines/${path.split('/').at(-1)}`, import.meta.url).href
        : await browserModule(path.slice(2));
    source = source.replaceAll(`from '${path}'`, `from '${url}'`);
  }
  const url = `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
  modules.set(file, url);
  return url;
}
const { Highway } = await import(await browserModule('highway.js'));
const { RenderQuality } = await import(await browserModule('render-loop.js'));

function highwayFor(notes) {
  // A canvas context that accepts every drawing call.
  const context = new Proxy({}, { get: (target, name) => target[name] ?? (() => {}) });
  globalThis.document = { createElement: () => ({ getContext: () => context }) };
  const highway = Object.create(Highway.prototype);
  Object.assign(highway, {
    container: { clientWidth: 1280, clientHeight: 720 }, invalidate() {},
    quality: new RenderQuality(), resolutionMode: 'native', resolutionLimits: { width: 8192, height: 8192 },
    renderer: { getPixelRatio: () => 1, setDrawingBufferSize() {}, setViewport() {}, render() {} },
    board: new THREE.Group(), road: new THREE.Group(), scene: new THREE.Scene(),
    camera: new THREE.PerspectiveCamera(39, 1280 / 720, .1, 300), referencePosition: new THREE.Vector3(2, 4, 8),
    visibleNotes: [], box: new THREE.BoxGeometry(1, 1, 1), matrix: new THREE.Matrix4(),
    rotation: new THREE.Quaternion(), euler: new THREE.Euler(), position: new THREE.Vector3(),
    scale: new THREE.Vector3(), color: new THREE.Color(), projected: new THREE.Vector3()
  });
  highway.scene.fog = new THREE.Fog(0, 60, 85);
  highway.setSong({ notes, strings: ['E', 'A', 'D', 'G'], beats: [] });
  return highway;
}

function endpoint(mesh, z) {
  const matrix = new THREE.Matrix4();
  mesh.getMatrixAt(0, matrix);
  return new THREE.Vector3(0, 0, z).applyMatrix4(matrix);
}

test('the rendered diagonal trail reaches the authored fret and clips correctly after seeks', () => {
  const note = { time: 10, end: 18, fret: 5, string: 1, slide_to: 21 };
  const highway = highwayFor([note]);
  const positions = highway.noteLabels.mesh.geometry.attributes.labelPosition.array;
  for (const time of [14, 17, 9, 14]) {
    highway.render(time);
    const headTime = Math.max(time, note.time), tailTime = Math.min(time + highway.timing.spawnSeconds, note.end);
    const head = endpoint(highway.heads, 0), tailNear = endpoint(highway.tails, .5), tailFar = endpoint(highway.tails, -.5);
    const headFret = 5 + (headTime - 10) * 2, tailFret = 5 + (tailTime - 10) * 2;
    assert.ok(Math.abs(head.x - headFret) < 1e-5);
    assert.ok(Math.abs(tailNear.x - headFret) < 1e-5);
    assert.ok(Math.abs(tailFar.x - tailFret) < 1e-5);
    assert.ok(Math.abs(tailFar.z - (time - tailTime) * highway.timing.spacing) < 1e-5);
    assert.equal(highway.noteLabels.mesh.geometry.attributes.labelPosition.array, positions);
    const cells = highway.noteLabels.mesh.geometry.attributes.labelCell;
    assert.deepEqual([cells.getX(0), cells.getY(0)], highway.atlas.inkCells.get(String(Math.round(headFret))));
  }
  assert.equal(highway.maxFret, 24);
});

// What the note label batch drew this frame: each label's glyph, style and position.
function drawnLabels(highway) {
  const { labelCell, labelPosition } = highway.noteLabels.mesh.geometry.attributes;
  const glyphs = new Map();
  for (const [ink, cells] of [[false, highway.atlas.cells], [true, highway.atlas.inkCells]]) {
    for (const [text, [column, row]] of cells) glyphs.set(`${column},${row}`, { text, ink });
  }
  return Array.from({ length: highway.noteLabels.count }, (_, i) => ({
    ...glyphs.get(`${labelCell.getX(i)},${labelCell.getY(i)}`), x: labelPosition.getX(i), z: labelPosition.getZ(i)
  }));
}

function headScales(highway) {
  const matrix = new THREE.Matrix4(), scale = new THREE.Vector3();
  return Array.from({ length: highway.heads.count }, (_, i) => {
    highway.heads.getMatrixAt(i, matrix);
    matrix.decompose(new THREE.Vector3(), new THREE.Quaternion(), scale);
    return scale.clone();
  });
}

test('combined techniques print in ink on the note and fit the allocated batches', () => {
  const notes = [{ time: 1, end: 2, fret: 0, string: 0 },
    { time: 1, end: 2, fret: 5, string: 1, techniques: ['slap', 'pop', 'ghost', 'harmonic', 'pinch_harmonic', 'palm_mute', 'bend'], slide_to: 36, slide_unpitched_to: 3 }];
  const highway = highwayFor(notes);
  highway.render(1);
  assert.equal(highway.maxFret, 36);
  assert.ok(highway.noteLabels.count <= highway.noteLabels.mesh.geometry.attributes.labelPosition.count);
  assert.ok(highway.heads.count <= highway.heads.instanceMatrix.count);
  // The slapped ghost head keeps its number, then five icons (the slap on a
  // chip in the playing colour) and the destination; the open bar has no number.
  assert.deepEqual(drawnLabels(highway).map(label => label.text),
    ['5', 'slap@#e9fff6', 'pop', 'palm_mute', 'bend', 'pinch_harmonic', '36']);
  assert.ok(drawnLabels(highway).every(label => label.ink));
  // Icons run rightwards from the head; none sits above it as before.
  const xs = drawnLabels(highway).slice(1, 6).map(label => label.x);
  assert.ok(xs.every((x, i) => x > 5 && (i === 0 || x > xs[i - 1])));
  // Bar, head, icon tab and the slide's end tab.
  assert.deepEqual(headScales(highway).map(scale => scale.x > 3.9).sort(), [false, false, false, true]);
  highway.setSong({ notes: [], strings: ['E', 'A', 'D', 'G'], beats: [] });
  highway.render(0);
  assert.equal(highway.heads.count, 0);
  assert.equal(highway.noteLabels.count, 0);
});

test('a pitched slide into a note does not print the destination twice', () => {
  const slide = { time: 1, end: 2, fret: 5, string: 1, techniques: ['slap'], slide_to: 7 };
  const landing = { time: 2, end: 2.5, fret: 7, string: 1 };
  const highway = highwayFor([slide, landing]);
  for (const time of [0, 1.5, 1.99]) {
    highway.render(time);
    const labels = drawnLabels(highway);
    assert.ok(labels.every(label => label.ink), 'no light labels on notes');
    // At the very end the sliding head meets the landing note exactly.
    const sevens = labels.filter(label => label.text === '7');
    assert.equal(sevens.length, time < 1.9 ? 1 : 2);
    // A number sits a little left of its fret when a mark follows it.
    assert.ok(sevens.every(label => Math.abs(label.x - 7) < .3));
    assert.ok(!labels.some(label => ['SL', 'US', 'S'].includes(label.text)));
  }
  // Without the landing note, the trail ends on a small tab with the destination.
  const alone = highwayFor([slide]);
  alone.render(0);
  const end = drawnLabels(alone).find(label => label.text === '7');
  assert.ok(Math.abs(end.x - 7) < 1e-6);
  assert.equal(headScales(alone).length, 2);  // The head with its slap mark, and the end tab.
  // The head covers the tab as it arrives, rather than doubling the number.
  alone.render(1.99);
  assert.equal(drawnLabels(alone).filter(label => label.text === '7').length, 1);
  assert.equal(headScales(alone).length, 1);
});

test('slides to and from open strings never print a 0', () => {
  for (const note of [{ time: 1, end: 2, fret: 7, string: 0, slide_to: 0 },
    { time: 1, end: 2, fret: 0, string: 0, slide_to: 5 }, { time: 1, end: 2, fret: 6, string: 0, slide_unpitched_to: 0 }]) {
    const highway = highwayFor([note]);
    for (const time of [0, 1, 1.05, 1.5, 1.95, 2]) {
      highway.render(time);
      assert.ok(!drawnLabels(highway).some(label => label.text === '0'), `${JSON.stringify(note)} at ${time}`);
    }
  }
});

test('marks on an open string sit on a tile at the centre of its bar', () => {
  const highway = highwayFor([{ time: 1, end: 1, fret: 0, string: 0, techniques: ['ghost', 'palm_mute'] },
    { time: 1, end: 1, fret: 0, string: 1 }]);
  highway.render(1);
  const labels = drawnLabels(highway), centre = highway.handTrack.startAt(1) + 2;
  assert.deepEqual(labels.map(label => [label.text, label.ink]), [['×', true], ['palm_mute', true]]);
  assert.ok(labels[0].x < centre && labels[1].x > centre);
  // Two bars and one tile; the plain open string gets nothing else.
  assert.deepEqual(headScales(highway).map(scale => scale.x > 3.9).sort(), [false, true, true]);
  // A slapped ghost open string is a single chip at the centre, with no ×.
  const slapped = highwayFor([{ time: 1, end: 2, fret: 0, string: 0, techniques: ['ghost', 'slap'] }]);
  slapped.render(0);
  const [chip] = drawnLabels(slapped);
  assert.equal(drawnLabels(slapped).length, 1);
  assert.equal(chip.text, 'slap@#f87989');
  assert.ok(Math.abs(chip.x - (slapped.handTrack.startAt(1) + 2)) < 1e-6);
});

test('a plain note has a standard width; marks widen a note, centred on its fret', () => {
  const notes = [[5, []], [15, []], [5, ['slap']], [5, ['slap', 'ghost']], [15, ['pop', 'ghost']], [7, ['ghost']]]
    .map(([fret, techniques], string) => ({ time: 1, end: 1, fret, string: string % 4, techniques }));
  const widths = notes.map(note => {
    const highway = highwayFor([note]);
    highway.render(1);
    const [head] = headScales(highway), labels = drawnLabels(highway);
    assert.equal(headScales(highway).length, 1, 'one block, no separate tab');
    // The number comes first, any mark after it, around the fret.
    assert.equal(labels[0].text, note.techniques.includes('ghost') && note.techniques.length === 1 ? '×' : String(note.fret));
    if (labels.length > 1) assert.ok(labels[0].x < note.fret && labels[1].x > note.fret);
    return head.x / highway.noteSize(0);
  });
  const [five, fifteen, slap, slapGhost, popGhost, ghost] = widths;
  const plain = .44;
  for (const width of [five, fifteen, ghost]) assert.ok(Math.abs(width - plain) < 1e-6, 'plain notes share one width');
  assert.ok(slap > plain && Math.abs(slap - slapGhost) < 1e-9, 'the chip takes the place of the mark');
  assert.ok(popGhost > slapGhost && slapGhost < plain + .23, 'narrower than a note with a tab');
});

test('a slide path bends its trail at each point and keeps the head on it after seeks', () => {
  const scoop = { time: 10, end: 14, fret: 7, string: 1, slide_to: 7,
    slide_path: [{ at: .25, fret: 11 }, { at: .5, fret: 7 }] };
  const plain = { time: 20, end: 22, fret: 3, string: 0, slide_to: 5 };
  const highway = highwayFor([scoop, plain]);
  assert.equal(highway.tailsPerNote, 3);
  assert.ok(highway.tails.instanceMatrix.count >= highway.capacity * 3);
  const spacing = highway.timing.spacing, matrix = new THREE.Matrix4();
  const ends = index => {
    highway.tails.getMatrixAt(index, matrix);
    return [.5, -.5].map(z => new THREE.Vector3(0, 0, z).applyMatrix4(matrix));
  };
  for (const time of [9, 10.5, 11.5, 13, 10.5]) {
    highway.render(time);
    const head = endpoint(highway.heads, 0);
    const expected = { 9: 7, 10.5: 9, 11.5: 9, 13: 7 }[time];
    assert.ok(Math.abs(head.x - expected) < 1e-6, `head at ${time}`);
    // Pieces join end to end from the head to the end, one per stretch still ahead.
    const pieces = Array.from({ length: highway.tails.count }, (_, i) => ends(i));
    assert.equal(pieces.length, { 9: 3, 10.5: 3, 11.5: 2, 13: 1 }[time]);
    assert.ok(Math.abs(pieces[0][0].x - head.x) < 1e-6 && Math.abs(pieces[0][0].z - head.z) < 1e-6);
    for (let i = 1; i < pieces.length; i++) {
      assert.ok(pieces[i - 1][1].distanceTo(pieces[i][0]) < 1e-3, `joined at ${time}`);  // Float32 matrices.
    }
    const last = pieces.at(-1)[1];
    assert.ok(Math.abs(last.x - 7) < 1e-3 && Math.abs(last.z - Math.max(time - 14, -highway.timing.spawnSeconds) * spacing) < 1e-3);
  }
  // The point at a quarter of the note reaches fret 11 at 11 s.
  highway.render(10);
  assert.ok(Math.abs(ends(0)[1].x - 11) < 1e-3 && Math.abs(ends(0)[1].z + spacing) < 1e-3);
});

test('hammer-on and pull-off letters sit on the destination, also on an open string', () => {
  const notes = [{ time: 1, end: 1.2, fret: 2, string: 1, techniques: ['pop'] },
    { time: 1.2, end: 1.4, fret: 4, string: 1, techniques: ['hammer_on'] },
    { time: 1.4, end: 1.8, fret: 0, string: 1, techniques: ['pull_off'] }];
  const highway = highwayFor(notes);
  highway.render(1);
  const texts = drawnLabels(highway).map(label => label.text);
  assert.deepEqual(texts.filter(text => ['pop', 'hammer_on', 'pull_off'].includes(text)).sort(),
    ['hammer_on', 'pop', 'pull_off']);
  assert.ok(highway.noteLabels.count <= highway.noteLabels.mesh.geometry.attributes.labelPosition.count);
  const open = drawnLabels(highway).find(label => label.text === 'pull_off');
  assert.ok(Math.abs(open.x - (highway.handTrack.startAt(1.4) + 2)) < .3);
});

test('an unpitched trail holds, turns and ends on an arrow, not a fret, also after seeks', () => {
  // E7 held to 11 s, down to 2 at 12.8 s, then trailing up towards 3.
  const turn = { time: 10, end: 14, fret: 7, string: 0, slide_unpitched_to: 3,
    slide_path: [{ at: .25, fret: 7 }, { at: .7, fret: 2 }] };
  const highway = highwayFor([turn]);
  assert.equal(highway.tailsPerNote, 3);
  const matrix = new THREE.Matrix4();
  const ends = index => {
    highway.tails.getMatrixAt(index, matrix);
    return [.5, -.5].map(z => new THREE.Vector3(0, 0, z).applyMatrix4(matrix));
  };
  const cases = { 9: [7, '7'], 10.5: [7, '7'], 12: [7 - 5 / 1.8, '4'], 13.4: [2.5, '2'], 10.6: [7, '7'] };
  for (const [time, [fret, label]] of Object.entries(cases).map(([t, v]) => [Number(t), v])) {
    highway.render(time);
    const head = endpoint(highway.heads, 0);
    assert.ok(Math.abs(head.x - fret) < 1e-6, `head at ${time}`);
    // The head counts frets while the pitch is definite, then keeps the fret it trails from.
    const texts = drawnLabels(highway).map(drawn => drawn.text);
    assert.equal(texts[0], label, `label at ${time}`);
    assert.ok(!texts.includes('3'), 'no destination fret is printed');
    // One piece per stretch still ahead, joined end to end.
    const headTime = Math.max(time, 10), tailEnd = Math.min(time + highway.timing.spawnSeconds, 14);
    const pieces = 1 + [11, 12.8].filter(point => point > headTime && point < tailEnd).length;
    assert.equal(highway.tails.count, pieces, `pieces at ${time}`);
    for (let i = 1; i < pieces; i++) assert.ok(ends(i - 1)[1].distanceTo(ends(i)[0]) < 1e-3);
    if (tailEnd === 14) assert.ok(Math.abs(ends(pieces - 1)[1].x - 3) < 1e-3, `trail end at ${time}`);
  }
  // Two seconds ahead, the trail ends on an up arrow at fret 3.
  highway.render(12);
  const arrow = drawnLabels(highway).find(drawn => drawn.text === 'slide_up');
  assert.ok(arrow && Math.abs(arrow.x - 3) < 1e-3);
  assert.ok(!drawnLabels(highway).some(drawn => drawn.text === 'slide_down'));
});
