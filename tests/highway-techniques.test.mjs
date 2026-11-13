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
  globalThis.document = { createElement: () => ({ getContext: () => ({ strokeText() {}, fillText() {} }) }) };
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

test('combined technique labels fit allocated batches and ordinary open notes retain their bars', () => {
  const notes = [{ time: 1, end: 2, fret: 0, string: 0 },
    { time: 1, end: 2, fret: 5, string: 1, techniques: ['slap', 'pop', 'ghost', 'harmonic', 'pinch_harmonic', 'palm_mute'], slide_to: 36, slide_unpitched_to: 3 }];
  const highway = highwayFor(notes);
  highway.render(1);
  assert.equal(highway.maxFret, 36);
  assert.ok(highway.noteLabels.count <= highway.noteLabels.mesh.geometry.attributes.labelPosition.count);
  assert.equal(highway.noteLabels.count, 9); // combined head, seven markers, destination; the open bar has no number
  const matrix = new THREE.Matrix4(), scale = new THREE.Vector3();
  highway.heads.getMatrixAt(1, matrix);
  matrix.decompose(new THREE.Vector3(), new THREE.Quaternion(), scale);
  assert.equal(scale.x, 4);
  highway.setSong({ notes: [], strings: ['E', 'A', 'D', 'G'], beats: [] });
  highway.render(0);
  assert.equal(highway.heads.count, 0);
  assert.equal(highway.noteLabels.count, 0);
});
