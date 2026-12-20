import * as THREE from '/vendor/three.module.js';
import {
  HIGHWAY_REFERENCE, CameraFollow, HandPositionTrack, NoteIndex, firstBeatAt, highwayTiming, noteDepth, noteOpacity,
  noteWorldX, stringLaneY
} from './timeline.js';
import { LabelAtlas, LabelBatch, uploadAttribute } from './label-batch.js';
import { RenderQuality } from './render-loop.js';
import { DisplayWatcher, renderResolution, resolutionMode } from './render-resolution.js';
import { ScreenLines } from './screen-lines.js';
import {
  CHIP_TECHNIQUES, TECHNIQUE_ICONS, chipGlyph, drawChip, drawIcon, fretAt, fretLabel, noteAppearances, slidePath,
  slideTarget, trailStart, trailTime
} from './note-techniques.js';

const ROAD_SEGMENTS = 96;
const HAND_SPAN = 4;        // Frets covered by the highlighted hand position.
const MAX_BEATS = 256;
const HUD_HEIGHT = 32;      // CSS pixels kept clear below the 3D viewport.
const NOTE_SCALE = 1.2;     // Note size at the fretboard, relative to the base sizes below.
const FAR_GROWTH = .65;     // Extra size per road length of distance, so far notes stay readable.
const MIN_OPACITY = .002;
const COLORS = ['#f87989', '#f4ca6a', '#66b7f1', '#ed9b61'];
const FIVE_COLORS = ['#b297ed', ...COLORS];
const ACTIVE_COLOR = '#e9fff6';
const GHOST_WIDTH = .22;    // Room for the × of a muted open string, relative to note size.
// A note is as wide as what it prints, relative to note size: side padding,
// the fret number, a gap, its icons and a thin rim of colour after the last.
// A note without marks has a standard width, a rectangle like a Rocksmith gem.
const NOTE_PADDING = .05, MARK_GAP = .035, NOTE_RIM = .025, PLAIN_NOTE_WIDTH = .44;
const CHIP_WIDTH = .23;     // A ghost note's dark slap or pop chip.
const SLIDE_END_CLEARANCE = 1.2;  // World depth below which a slide's end tab would cover its head.
// Per visible note: the head, a technique tab beside it, a slide end tab and
// the rim that marks a note changed by the latest review revision.
const HEAD_PARTS = 4;
const CHANGED_COLOR = '#ff4fe0';  // Changes the player asked for.
const OWN_COLOR = '#45ff8a';      // Fixes Claude made on its own; green stays clear of the blue D string.
const CHANGED_RIM = .16;    // Extra width and height of the rim, relative to note size.
const ICON_DRAWERS = Object.fromEntries(Object.keys(TECHNIQUE_ICONS)
  .map(name => [name, (context, x, y) => drawIcon(context, name, x, y)]));

// A basic material whose instances fade out with distance beyond the road.
function fadingMaterial(timing, options = {}) {
  const material = new THREE.MeshBasicMaterial({ transparent: true, fog: false, alphaTest: MIN_OPACITY, ...options });
  material.onBeforeCompile = shader => {
    shader.uniforms.fadeStart = { value: timing.fadeStartDepth };
    shader.uniforms.fadeEnd = { value: timing.spawnDepth };
    shader.vertexShader = 'varying float vNoteDepth;\n' + shader.vertexShader;
    shader.vertexShader = shader.vertexShader.replace('#include <begin_vertex>',
      '#include <begin_vertex>\nvNoteDepth = -(modelMatrix * instanceMatrix * vec4(transformed, 1.0)).z;');
    shader.fragmentShader = 'uniform float fadeStart; uniform float fadeEnd; varying float vNoteDepth;\n' + shader.fragmentShader;
    shader.fragmentShader = shader.fragmentShader.replace('#include <color_fragment>',
      '#include <color_fragment>\ndiffuseColor.a *= 1.0 - smoothstep(fadeStart, fadeEnd, vNoteDepth);');
  };
  material.customProgramCacheKey = () => 'note-depth-alpha-v2';
  return material;
}

// The 3D note highway. World x is the fret, y the string lane and -z the time
// until a note is played; notes travel towards the fretboard at z = 0.
export class Highway {
  constructor(container, invalidate = () => {}) {
    this.container = container;
    this.invalidate = invalidate;
    this.quality = new RenderQuality();
    this.resolutionMode = 'native';
    this.resizePending = true;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
    const gl = this.renderer.getContext(), viewport = gl.getParameter(gl.MAX_VIEWPORT_DIMS);
    const maxBuffer = Math.min(gl.getParameter(gl.MAX_RENDERBUFFER_SIZE), this.renderer.capabilities.maxTextureSize);
    this.resolutionLimits = { width: Math.min(maxBuffer, viewport[0]), height: Math.min(maxBuffer, viewport[1]) };
    this.renderer.setClearColor(0x0b1018, 0);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    const canvas = this.renderer.domElement;
    canvas.setAttribute('aria-label', 'Perspective bass tablature: lowest string at the top; notes fade in beyond a finite four-fret highway.');
    canvas.setAttribute('role', 'img');
    container.prepend(canvas);
    this.scene = new THREE.Scene();
    this.scene.fog = new THREE.Fog(0x0b1018, 60, 85);
    this.camera = new THREE.PerspectiveCamera(HIGHWAY_REFERENCE.fov, 1, .1, 300);
    const reference = new THREE.Matrix4().fromArray(HIGHWAY_REFERENCE.matrix);
    reference.decompose(this.camera.position, this.camera.quaternion, this.camera.scale);
    this.referencePosition = this.camera.position.clone();
    this.board = new THREE.Group();  // The fretboard: strings, fret lines and their labels.
    this.road = new THREE.Group();   // The highlighted hand position along the highway.
    this.scene.add(this.board, this.road);
    this.visibleNotes = [];
    this.box = new THREE.BoxGeometry(1, 1, 1);
    // Scratch objects, reused every frame so that playback allocates nothing.
    this.matrix = new THREE.Matrix4();
    this.rotation = new THREE.Quaternion();
    this.euler = new THREE.Euler();
    this.position = new THREE.Vector3();
    this.scale = new THREE.Vector3();
    this.color = new THREE.Color();
    this.projected = new THREE.Vector3();
    this.setSong({ notes: [], beats: [], strings: ['E', 'A', 'D', 'G'] });
    this.displayWatcher = new DisplayWatcher(container, () => this.resize());
    this.resize();
  }

  // Song setup

  setSong(chart) {
    this.boardLabels?.dispose();
    this.atlas?.dispose();
    this.clearGroup(this.board); this.clearGroup(this.road);
    this.chart = chart;
    this.index = new NoteIndex(chart.notes);
    this.timing = highwayTiming(chart.beats);
    this.handTrack = new HandPositionTrack(chart.notes);
    this.cameraFollow = new CameraFollow();
    this.lastTime = null;
    this.colors = chart.strings.length === 5 ? FIVE_COLORS : COLORS;
    this.maxFret = Math.max(24, chart.notes.reduce((maximum, n) => Math.max(maximum, n.fret, slideTarget(n) ?? 0,
      ...(slidePath(n) ?? []).map(point => point.fret)), 0));
    // A slide with a path draws one sustain piece per stretch between its points.
    this.tailsPerNote = chart.notes.reduce((maximum, n) => Math.max(maximum, 1 + (slidePath(n)?.length ?? 0)), 1);
    this.fretText = Array.from({ length: this.maxFret + 1 }, (_, fret) => String(fret));
    this.appearances = noteAppearances(chart.notes);
    this.highlights = new Map();
    // Chips are printed in each string's colour and in the colour of a note being played.
    const drawers = { ...ICON_DRAWERS };
    for (const name of CHIP_TECHNIQUES) {
      for (const color of [...this.colors, ACTIVE_COLOR]) {
        drawers[chipGlyph(name, color)] = (context, x, y) => drawChip(context, name, x, y, color);
      }
    }
    this.atlas = new LabelAtlas([...this.fretText, ...chart.strings],
      [...this.fretText, '×', ...Object.keys(drawers)], undefined, drawers);
    // A note shows its fret, its technique icons and possibly a slide end.
    this.labelsPerNote = [...this.appearances.values()].reduce((maximum, a) => Math.max(maximum, 2 + a.icons.length), 1);
    this.buildBoard();
    this.buildRoad();
    // Allocate the peak visible window once, so dense passages never grow GPU
    // buffers or create materials in the animation callback.
    this.setCapacity(Math.max(128, 2 ** Math.ceil(Math.log2(this.index.maximumVisible(this.timing.spawnSeconds) || 1))));
    this.quality.reset();
    this.resize();
  }

  // Notes to outline as changed: a Map from the chart's own note objects to
  // "requested" or "own".
  setHighlights(notes) {
    this.highlights = notes;
    this.invalidate();
  }

  clearGroup(group) {
    group.traverse(item => {
      if (item.geometry) item.geometry.dispose();
      if (item.isLineSegments || item.isMesh) item.material.dispose();
    });
    group.clear();
  }

  buildBoard() {
    const strings = this.chart.strings;
    this.boardLabels = new LabelBatch(this.atlas, this.maxFret + 1 + strings.length);
    this.board.add(this.boardLabels.mesh);
    const top = stringLaneY(0, strings.length);
    const vertices = [], colors = [];
    const line = (a, b, color) => {
      vertices.push(...a, ...b);
      const c = new THREE.Color(color); colors.push(c.r, c.g, c.b, c.r, c.g, c.b);
    };
    strings.forEach((name, i) => {
      const y = stringLaneY(i, strings.length);
      line([-5, y, 0], [this.maxFret + 5, y, 0], this.colors[i]);
    });
    for (let fret = 0; fret <= this.maxFret; fret++) {
      line([fret - .5, -.08, 0], [fret - .5, top + .12, 0], '#324553');
    }
    this.board.add(new ScreenLines(vertices, { colors, linewidth: 1.25, opacity: .72, fog: false }));
    // Absolute fret lanes continue faintly on both sides of the hand corridor.
    // These do not move with the blue guide and give lateral camera travel a
    // visible, numbered neck to move along.
    const depth = this.timing.depth, lanes = [];
    for (let fret = 0; fret <= this.maxFret + 1; fret++) {
      const x = fret - .5;
      lanes.push(x, .003, 0, x, .003, -depth);
    }
    for (let step = 0; step <= 6; step++) {
      const z = -depth * step / 6;
      lanes.push(-.5, .003, z, this.maxFret + .5, .003, z);
    }
    const laneLines = new ScreenLines(lanes, { linewidth: 1, color: '#4d7891', opacity: .28, depthWrite: false });
    laneLines.renderOrder = 1;
    this.board.add(laneLines);
  }

  buildRoad() {
    const floorGeometry = new THREE.BufferGeometry();
    this.floorPositions = new Float32Array((ROAD_SEGMENTS + 1) * 6);
    this.floorAttribute = new THREE.BufferAttribute(this.floorPositions, 3).setUsage(THREE.DynamicDrawUsage);
    floorGeometry.setAttribute('position', this.floorAttribute);
    const triangles = [];
    for (let i = 0; i < ROAD_SEGMENTS; i++) {
      const a = i * 2;
      triangles.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
    }
    floorGeometry.setIndex(triangles);
    const floor = new THREE.Mesh(floorGeometry,
      new THREE.MeshBasicMaterial({ color: '#145487', transparent: true, opacity: .48, depthWrite: false }));
    floor.frustumCulled = false;
    this.road.add(floor);
    this.railPositions = new Float32Array(2 * ROAD_SEGMENTS * 6);
    this.rails = new ScreenLines(this.railPositions, { dynamic: true, linewidth: 1.5, color: '#4ab8e5', opacity: .8 });
    this.road.add(this.rails);
  }

  // (Re)create the instanced note, sustain and beat meshes for `capacity` notes.
  setCapacity(capacity) {
    for (const mesh of [this.heads, this.tails, this.beatMesh]) {
      if (mesh) {
        this.scene.remove(mesh); mesh.dispose(); mesh.material.dispose();
        if (mesh.geometry !== this.box) mesh.geometry.dispose();
      }
    }
    this.noteLabels?.dispose();
    this.capacity = capacity;
    this.heads = new THREE.InstancedMesh(this.box, fadingMaterial(this.timing), capacity * HEAD_PARTS);
    this.tails = new THREE.InstancedMesh(this.box, fadingMaterial(this.timing, { opacity: .42, depthWrite: false }),
      capacity * this.tailsPerNote);
    this.beatMesh = new THREE.InstancedMesh(this.box,
      new THREE.MeshBasicMaterial({ transparent: true, opacity: .4, depthWrite: false }), MAX_BEATS);
    this.noteLabels = new LabelBatch(this.atlas, capacity * this.labelsPerNote);
    this.noteLabels.mesh.renderOrder = 3;
    this.scene.add(this.noteLabels.mesh);
    this.tails.renderOrder = 1; this.heads.renderOrder = 2;
    this.meshes = [this.heads, this.tails, this.beatMesh];
    for (const mesh of this.meshes) {
      mesh.count = 0; mesh.frustumCulled = false;
      mesh.instanceMatrix.setUsage(THREE.DynamicDrawUsage);
      mesh.setColorAt(0, this.color.set('#ffffff'));
      mesh.instanceColor.setUsage(THREE.DynamicDrawUsage);
      this.scene.add(mesh);
    }
  }

  // Resolution and size

  setResolution(mode) {
    this.resolutionMode = resolutionMode(mode);
    this.quality.scale = 1;
    this.resize();
  }

  // Sizes are applied in the next frame, never during layout or an event.
  resize() {
    this.resizePending = true;
    this.quality.reset();
    this.invalidate();
  }

  applyResize() {
    const deviceRatio = globalThis.devicePixelRatio || 1;
    if (!this.resizePending && this.deviceRatio === deviceRatio) return;
    const width = this.container.clientWidth, height = this.container.clientHeight;
    if (!width || !height) return;
    this.resizePending = false;
    this.deviceRatio = deviceRatio;
    this.resolution = renderResolution(width, height, deviceRatio, this.resolutionMode, this.quality.scale, this.resolutionLimits);
    const { ratio } = this.resolution;
    if (width === this.width && height === this.height && ratio === this.renderer.getPixelRatio()) return;
    this.width = width; this.height = height;
    const viewHeight = Math.max(1, height - HUD_HEIGHT);
    this.renderer.setDrawingBufferSize(width, height, ratio);
    this.renderer.setViewport(0, HUD_HEIGHT, width, viewHeight);
    this.camera.aspect = width / viewHeight;
    this.camera.updateProjectionMatrix();
  }

  // Drawing a frame

  render(time, frameTime = null) {
    if (frameTime === null || this.resolutionMode !== 'performance') this.quality.reset();
    else if (this.quality.sample(frameTime)) this.resizePending = true;
    this.applyResize();
    this.lastTime = time;
    const cameraStart = this.updateCamera(time);
    this.updateRoad(time);
    this.updateBoardLabels(cameraStart);
    this.updateNotes(time);
    this.updateBeats(time);
    for (const mesh of this.meshes) {
      uploadAttribute(mesh.instanceMatrix, mesh.count);
      uploadAttribute(mesh.instanceColor, mesh.count);
    }
    this.renderer.render(this.scene, this.camera);
  }

  // Follow the hand position sideways and keep the fog at the end of the road.
  // Returns the lowest fret of the camera's hand position.
  updateCamera(time) {
    const depth = this.timing.depth;
    const cameraStart = this.cameraFollow.update(time, this.handTrack.startAt(time + .18));
    this.camera.position.copy(this.referencePosition); this.camera.position.x += cameraStart;
    this.camera.updateMatrixWorld();
    const centre = cameraStart + HAND_SPAN / 2, view = this.camera.matrixWorldInverse;
    this.scene.fog.near = -this.projected.set(centre, 0, -depth * .76).applyMatrix4(view).z;
    this.scene.fog.far = -this.projected.set(centre, 0, -depth).applyMatrix4(view).z;
    return cameraStart;
  }

  // The hand-position highlight: a floor strip whose edges follow upcoming shifts.
  updateRoad(time) {
    const { depth, spacing } = this.timing;
    const floor = this.floorPositions, rails = this.railPositions;
    for (let i = 0; i <= ROAD_SEGMENTS; i++) {
      const distance = depth * i / ROAD_SEGMENTS;
      const start = this.handTrack.startAt(time + distance / spacing);
      const offset = i * 6;
      floor[offset] = start;
      floor[offset + 1] = -.015;
      floor[offset + 2] = -distance;
      floor[offset + 3] = start + HAND_SPAN;
      floor[offset + 4] = -.015;
      floor[offset + 5] = -distance;
    }
    // Only the highlight's outer edges change lanes. The actual fret rails
    // above remain straight in world space, including inside the blue surface.
    for (let rail = 0; rail < 2; rail++) {
      for (let i = 0; i < ROAD_SEGMENTS; i++) {
        const offset = (rail * ROAD_SEGMENTS + i) * 6;
        rails[offset] = floor[i * 6] + rail * HAND_SPAN;
        rails[offset + 1] = 0;
        rails[offset + 2] = floor[i * 6 + 2];
        rails[offset + 3] = floor[(i + 1) * 6] + rail * HAND_SPAN;
        rails[offset + 4] = 0;
        rails[offset + 5] = floor[(i + 1) * 6 + 2];
      }
    }
    this.floorAttribute.needsUpdate = true;
    this.rails.commit();
  }

  // String names beside the hand position, and numbers for the frets in view.
  updateBoardLabels(cameraStart) {
    const labels = this.boardLabels, strings = this.chart.strings;
    labels.reset();
    for (let i = 0; i < strings.length; i++) {
      labels.add(strings[i], cameraStart - 2.5, stringLaneY(i, strings.length), .06, .37, .28);
    }
    for (let fret = Math.max(0, Math.ceil(cameraStart - 4)); fret <= Math.min(this.maxFret, cameraStart + 8); fret++) {
      const projected = this.projected.set(fret, -.13, .06).project(this.camera);
      if (Math.abs(fret - cameraStart - 2) < 6 && Math.abs(projected.x) < .98 && projected.y > -.98) {
        labels.add(this.fretText[fret], fret, -.13, .06, .43, .28);
      }
    }
    labels.commit();
  }

  updateNotes(time) {
    const visible = this.index.visible(time, this.timing.spawnSeconds, this.visibleNotes);
    this.noteLabels.reset();
    this.heads.count = 0; this.tails.count = 0;
    // Farthest first, so nearer transparent notes blend over those behind.
    for (let i = visible.length - 1; i >= 0; i--) this.drawNote(visible[i], time);
    this.noteLabels.commit();
  }

  drawNote(note, time) {
    const { spawnSeconds, spacing, depth } = this.timing;
    const appearance = this.appearances.get(note), target = slideTarget(note);
    const z = noteDepth(Math.max(time, note.time), time, spacing);
    const open = note.fret === 0 && target === null;
    // A sliding note travels along its fret path while it sounds.
    const x = target === null ? noteWorldX(note, this.handTrack) : fretAt(note, time);
    const y = stringLaneY(note.string, this.chart.strings.length);
    const color = this.colors[note.string], alpha = noteOpacity(-z, depth);
    const active = note.time <= time && note.end >= time;
    const diamond = appearance.harmonic && !open;
    const size = this.noteSize(z), headColor = active ? ACTIVE_COLOR : color;
    const labelHeight = .4 * size, icons = appearance.icons, chip = appearance.chip;
    let label = open ? null : appearance.label;
    // A pitched slide's head counts the frets it passes; open strings show none.
    // An unpitched slide with points counts them too, then keeps the fret it
    // trails off from, since the trail has no pitch to count.
    if (target !== null && note.end > note.time && note.time <= time && label !== '×'
        && (note.slide_to != null || slidePath(note))) {
      const fret = note.slide_to != null || time < trailTime(note) ? Math.round(x) : trailStart(note);
      label = fret === 0 ? null : this.fretText[fret];
    }
    let iconsWidth = 0;
    for (let i = 0; i < icons.length; i++) iconsWidth += (icons[i] === chip ? CHIP_WIDTH : TECHNIQUE_ICONS[icons[i]].width) * size;
    // Marks are printed on the note. A fretted note is one block, sized to its
    // number and icons and centred on its fret. A harmonic's diamond keeps its
    // number and carries icons on a tab to its right. An open bar has no
    // number, so a muted open string's × and its icons share a tile at its centre.
    const numberWidth = label ? this.atlas.inkWidths.get(label) * labelHeight : 0;
    let width = HAND_SPAN, numberX = x, start = 0;
    if (diamond) width = .36 * size;
    else if (!open && icons.length) {
      width = (NOTE_PADDING + MARK_GAP + NOTE_RIM) * size + numberWidth + iconsWidth;
      numberX = x - width / 2 + NOTE_PADDING * size + numberWidth / 2;
      start = numberX + numberWidth / 2 + MARK_GAP * size;
    } else if (!open) width = Math.max(PLAIN_NOTE_WIDTH * size, 2 * NOTE_PADDING * size + numberWidth);
    const height = (open ? .09 : diamond ? .36 : active ? .32 : .26) * size;
    const origin = this.highlights.get(note);
    if (origin) {
      // A rim behind the head, wider and taller than it, so the note keeps its own colour.
      const rim = CHANGED_RIM * size;
      this.instance(this.heads, this.heads.count++, x, y, z - .05, width + rim, height + rim, .06,
        origin === 'own' ? OWN_COLOR : CHANGED_COLOR, 0, diamond ? Math.PI / 4 : 0);
    }
    this.instance(this.heads, this.heads.count++, x, y, z, width, height, .12, headColor, 0, diamond ? Math.PI / 4 : 0);
    const openGhost = open && appearance.label === '×', tile = (active ? .32 : .26) * size;
    if (open && (openGhost || icons.length)) {
      const content = (openGhost ? GHOST_WIDTH * size : 0) + iconsWidth;
      this.instance(this.heads, this.heads.count++, x, y, z, content + .1 * size, tile, .12, headColor);
      start = x - content / 2;
    } else if (diamond && icons.length) {
      start = x + .2 * size;
      const from = x + .1 * size, to = start + iconsWidth + NOTE_RIM * size;
      this.instance(this.heads, this.heads.count++, (from + to) / 2, y, z, to - from, tile, .12, headColor);
    }
    if (alpha > MIN_OPACITY) {
      // Billboards tilt against the note's face, so larger labels sit further forward.
      const labelWidth = labelHeight * 4 / 3, lift = .07 + labelHeight * .17;
      if (label) this.noteLabels.add(label, numberX, y, z + lift, labelWidth, labelHeight, alpha, true);
      if (openGhost) {
        this.noteLabels.add('×', start + GHOST_WIDTH * size / 2, y, z + lift, labelWidth, labelHeight, alpha, true);
        start += GHOST_WIDTH * size;
      }
      for (let i = 0; i < icons.length; i++) {
        const onChip = icons[i] === chip, slot = (onChip ? CHIP_WIDTH : TECHNIQUE_ICONS[icons[i]].width) * size;
        const glyph = onChip ? chipGlyph(icons[i], headColor) : icons[i];
        this.noteLabels.add(glyph, start + slot / 2, y, z + lift, labelWidth, labelHeight, alpha, true);
        start += slot;
      }
    }
    if (note.end - Math.max(time, note.time) <= (target === null ? .09 : 0)) return;
    // The sustain: from the head to the note's end, or to the horizon. A slide
    // with a path bends at each of its points that lies ahead of the head.
    const tailEnd = Math.min(time + spawnSeconds, note.end);
    const tailZ = noteDepth(tailEnd, time, spacing);
    const tailX = target === null ? x : fretAt(note, tailEnd);
    const dz = z - tailZ, tailWidth = open ? HAND_SPAN - .1 : target === null ? .12 : .18;
    const path = slidePath(note);
    let fromX = x, fromZ = z;
    if (path) {
      const headTime = Math.max(time, note.time), span = note.end - note.time;
      for (let i = 0; i < path.length; i++) {
        const pointTime = note.time + span * path[i].at;
        if (pointTime <= headTime) continue;
        if (pointTime >= tailEnd) break;
        const pointZ = noteDepth(pointTime, time, spacing);
        this.tailPiece(fromX, fromZ, path[i].fret, pointZ, y, tailWidth, color);
        fromX = path[i].fret; fromZ = pointZ;
      }
    }
    this.tailPiece(fromX, fromZ, tailX, tailZ, y, tailWidth, color);
    // A pitched slide ends on a small tab with its destination fret, unless a
    // note there already shows it or the destination is an open string.
    // An unpitched slide ends on an arrow. Near the end the head covers it.
    const slideEnd = appearance.slideEnd;
    if (slideEnd && note.end <= time + spawnSeconds && dz > SLIDE_END_CLEARANCE) {
      const endSize = this.noteSize(tailZ), endAlpha = noteOpacity(-tailZ, depth), labelHeight = .3 * endSize;
      this.instance(this.heads, this.heads.count++, tailX, y, tailZ, (slideEnd.length === 2 ? .36 : .28) * endSize,
        .2 * endSize, .08, color);
      if (endAlpha > MIN_OPACITY) {
        this.noteLabels.add(slideEnd, tailX, y, tailZ + .05 + labelHeight * .17, labelHeight * 4 / 3, labelHeight, endAlpha, true);
      }
    }
  }

  // One straight piece of a sustain, rotated to run from one point to the other.
  tailPiece(x0, z0, x1, z1, y, width, color) {
    const dx = x0 - x1, dz = z0 - z1;
    this.instance(this.tails, this.tails.count++, (x0 + x1) / 2, y, (z0 + z1) / 2,
      width, .045, Math.max(.01, Math.hypot(dx, dz)), color, Math.atan2(dx, dz));
  }

  // Perspective shrinks distant notes; growing them in the world halves that.
  noteSize(z) {
    return NOTE_SCALE * (1 + FAR_GROWTH * Math.max(0, Math.min(1.28, -z / this.timing.depth)));
  }

  updateBeats(time) {
    const beats = this.chart.beats, { previewSeconds, spacing } = this.timing;
    let count = 0;
    for (let i = firstBeatAt(beats, time); i < beats.length; i++) {
      const beat = beats[i];
      if (beat.time > time + previewSeconds || count >= MAX_BEATS) break;
      this.instance(this.beatMesh, count++, this.handTrack.startAt(beat.time) + HAND_SPAN / 2, -.005,
        noteDepth(beat.time, time, spacing), HAND_SPAN, .015, beat.bar ? .08 : .025, beat.bar ? '#6d9cad' : '#335a70');
    }
    this.beatMesh.count = count;
  }

  // Write one box instance: its centre, size, colour and rotation.
  instance(mesh, index, x, y, z, width, height, depth, color, slideAngle = 0, headAngle = 0) {
    this.position.set(x, y, z); this.scale.set(width, height, depth);
    this.rotation.setFromEuler(this.euler.set(0, slideAngle, headAngle));
    this.matrix.compose(this.position, this.rotation, this.scale);
    mesh.setMatrixAt(index, this.matrix);
    this.color.set(color); mesh.setColorAt(index, this.color);
  }
}
