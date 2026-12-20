// How each note technique reaches the highway. Nothing is drawn that the note
// already shows by itself: a harmonic is a diamond, a slide is its diagonal
// trail and an open string is a bar with no number. The remaining techniques
// are dark icons printed on the note beside its fret number, like the fret
// number and the × of a muted note. A slapped or popped ghost note keeps its
// number; its slap or pop mark sits on a dark chip, in the note's colour.
// A hammer-on or pull-off prints a letter H or P on the note it arrives at.
// Harmonics and pops are never letters, so neither can be mistaken for them.

export const INK = '#0a1118';
const SLIDE_LANDING = .1;  // Seconds between a slide's end and a note that continues it.

// Width of each icon's place on the note, relative to the note's size.
// Drawers paint into a 128 × 96 atlas cell centred on (x, y), at the scale of
// the heavy fret digits printed on notes.
export const TECHNIQUE_ICONS = {
  slap: { width: .23, draw: (c, x, y) => polyline(c, [[x - 20, y + 1], [x - 6, y + 17], [x + 21, y - 19]]) },
  pop: { width: .21, draw: (c, x, y) => { polyline(c, [[x, y + 24], [x, y - 6]]); triangle(c, [x - 17, y - 3], [x, y - 26], [x + 17, y - 3]); } },
  palm_mute: { width: .33, draw: (c, x, y) => { c.font = '800 46px "Segoe UI", sans-serif'; c.fillText('PM', x, y + 1); } },
  hammer_on: { width: .22, draw: (c, x, y) => letter(c, 'H', x, y) },
  pull_off: { width: .2, draw: (c, x, y) => letter(c, 'P', x, y) },
  bend: {
    width: .22, draw: (c, x, y) => {
      c.beginPath(); c.moveTo(x - 22, y + 20); c.quadraticCurveTo(x + 6, y + 20, x + 6, y - 6); c.stroke();
      triangle(c, [x - 10, y - 3], [x + 6, y - 26], [x + 22, y - 3]);
    }
  },
  pinch_harmonic: { width: .22, draw: (c, x, y) => star(c, x, y, 26, 10) },
  // An unpitched slide's arrow continues its trail, which runs away from the
  // player: up and right towards higher frets, up and left towards lower ones.
  slide_up: { width: .2, draw: (c, x, y) => arrow(c, x - 15, y + 15, x + 15, y - 15) },
  slide_down: { width: .2, draw: (c, x, y) => arrow(c, x + 15, y + 15, x - 15, y - 15) }
};
// Icons on a note, in a fixed order: how it is sounded, then muting, pitch and tone.
const NOTE_ICONS = ['hammer_on', 'pull_off', 'slap', 'pop', 'palm_mute', 'bend', 'pinch_harmonic'];
// Techniques whose mark moves onto a dark chip when the note is a ghost note.
export const CHIP_TECHNIQUES = ['slap', 'pop'];
// The chip's size in its atlas cell, where the cell's 96 pixels are .4 note sizes:
// .23 × .21 note sizes, so it fills a note's end inside a thin rim of colour.
// Labels float in front of the note, so they project a little low: lift the chip
// to keep a rim of colour below it as well as above.
const CHIP_WIDTH_PX = 55, CHIP_HEIGHT_PX = 50, CHIP_LIFT_PX = 6, CHIP_MARK_SCALE = .72;

export function drawIcon(context, name, x, y) {
  context.save();
  context.fillStyle = INK; context.strokeStyle = INK;
  context.lineWidth = 11; context.lineCap = 'round'; context.lineJoin = 'round';
  TECHNIQUE_ICONS[name].draw(context, x, y);
  context.restore();
}

// A ghost note's slap or pop mark: the icon in the note's colour on a dark chip.
export function drawChip(context, name, x, y, color) {
  y -= CHIP_LIFT_PX;
  context.save();
  context.fillStyle = INK;
  context.beginPath();
  context.roundRect(x - CHIP_WIDTH_PX / 2, y - CHIP_HEIGHT_PX / 2, CHIP_WIDTH_PX, CHIP_HEIGHT_PX, 5);
  context.fill();
  context.translate(x, y); context.scale(CHIP_MARK_SCALE, CHIP_MARK_SCALE);
  context.fillStyle = color; context.strokeStyle = color;
  context.lineWidth = 13; context.lineCap = 'round'; context.lineJoin = 'round';
  TECHNIQUE_ICONS[name].draw(context, 0, 0);
  context.restore();
}

// The atlas glyph of a chip in a colour.
export const chipGlyph = (name, color) => `${name}@${color}`;

function letter(context, text, x, y) {
  context.font = '800 56px "Segoe UI", sans-serif';
  context.textAlign = 'center'; context.textBaseline = 'middle';
  context.fillText(text, x, y + 2);
}

function polyline(context, points) {
  context.beginPath();
  points.forEach(([x, y], i) => (i ? context.lineTo(x, y) : context.moveTo(x, y)));
  context.stroke();
}

function triangle(context, ...points) {
  context.beginPath();
  points.forEach(([x, y], i) => (i ? context.lineTo(x, y) : context.moveTo(x, y)));
  context.closePath(); context.fill();
}

function arrow(context, x0, y0, x1, y1) {
  const angle = Math.atan2(y1 - y0, x1 - x0), back = (offset) => [x1 - 17 * Math.cos(angle + offset), y1 - 17 * Math.sin(angle + offset)];
  polyline(context, [[x0, y0], back(0)]);
  triangle(context, [x1 + 4 * Math.cos(angle), y1 + 4 * Math.sin(angle)], back(.62), back(-.62));
}

function star(context, x, y, outer, inner) {
  context.beginPath();
  for (let i = 0; i < 8; i++) {
    const radius = i % 2 ? inner : outer, angle = i * Math.PI / 4 - Math.PI / 2;
    const px = x + radius * Math.cos(angle), py = y + radius * Math.sin(angle);
    if (i) context.lineTo(px, py); else context.moveTo(px, py);
  }
  context.closePath(); context.fill();
}

export function slideTarget(note) {
  // A chart can carry both fields. The pitched slide defines the fret path.
  return note.slide_to ?? note.slide_unpitched_to ?? null;
}

// The points a slide passes before its target, as shares of the note. Before an
// unpitched target they are pitched: the slide holds or reaches each of them,
// then trails off from the last one without a pitch to land on.
export function slidePath(note) {
  return slideTarget(note) !== null && note.slide_path?.length ? note.slide_path : null;
}

// The fret an unpitched slide trails off from: its last point, else its own fret.
export function trailStart(note) {
  const path = slidePath(note);
  return path ? path[path.length - 1].fret : note.fret;
}

// When an unpitched slide starts to trail off. Until then its pitch is definite.
export function trailTime(note) {
  const path = slidePath(note);
  return path ? note.time + (note.end - note.time) * path[path.length - 1].at : note.time;
}

// Which way an unpitched slide trails off: the last step alone decides, so a slide
// from 7 down to 2 that trails off towards 3 points up. An imported trail that
// would not move falls back to the note's own fret.
export function trailDirection(note) {
  const target = slideTarget(note), from = trailStart(note);
  if (target !== from) return target > from ? 'slide_up' : 'slide_down';
  return target >= note.fret ? 'slide_up' : 'slide_down';
}

// Where a sliding note's head is at a time. The fret moves in straight lines from
// the note's fret through each point of its path to the target, so equal frets hold.
// Runs every frame for visible slides, so it allocates nothing.
export function fretAt(note, time) {
  const target = slideTarget(note);
  if (target === null || note.end <= note.time) return note.fret;
  const progress = Math.max(0, Math.min(1, (time - note.time) / (note.end - note.time)));
  const path = slidePath(note);
  let fromAt = 0, fromFret = note.fret;
  if (path) {
    for (let i = 0; i < path.length; i++) {
      const point = path[i];
      if (progress <= point.at) return fromFret + (point.fret - fromFret) * (progress - fromAt) / (point.at - fromAt);
      fromAt = point.at; fromFret = point.fret;
    }
  }
  return fromFret + (target - fromFret) * (progress - fromAt) / (1 - fromAt);
}

// A slide's corners in time, from the attack to the end, as [seconds, fret] pairs.
export function slideCorners(note) {
  const target = slideTarget(note), span = note.end - note.time;
  if (target === null || span <= 0) return [[note.time, note.fret]];
  return [[note.time, note.fret], ...(slidePath(note) ?? []).map(point => [note.time + span * point.at, point.fret]),
    [note.end, target]];
}

// The number printed on a note at a fret. Open strings have none.
export function fretLabel(fret) {
  return fret === 0 ? null : String(fret);
}

// Build these once per song. Playback reuses the glyphs and instance buffers.
// `landed` says that another note starts where a pitched slide ends, so that
// note already shows the destination fret.
// `chip` names the icon drawn on a dark chip: a slapped or popped ghost note
// keeps its number. Any other ghost note shows an × instead of its number.
export function noteAppearance(note, landed = false) {
  const techniques = note.techniques ?? [];
  const ghost = techniques.includes('ghost');
  const icons = NOTE_ICONS.filter(name => techniques.includes(name));
  const chip = ghost ? icons.find(name => CHIP_TECHNIQUES.includes(name)) ?? null : null;
  const target = slideTarget(note);
  let slideEnd = null;
  if (note.slide_to != null) slideEnd = landed ? null : fretLabel(note.slide_to);
  else if (target !== null) slideEnd = trailDirection(note);
  return {
    label: ghost && !chip ? '×' : fretLabel(note.fret),
    ghost,
    harmonic: techniques.includes('harmonic') || techniques.includes('pinch_harmonic'),
    icons,
    chip,
    slideEnd
  };
}

// Appearances for a whole chart, keyed by note.
export function noteAppearances(notes) {
  const starts = new Map();
  for (const note of notes) {
    const key = `${note.string}:${note.fret}`;
    if (!starts.has(key)) starts.set(key, []);
    starts.get(key).push(note.time);
  }
  const landed = note => note.slide_to != null && (starts.get(`${note.string}:${note.slide_to}`) ?? [])
    .some(time => Math.abs(time - note.end) <= SLIDE_LANDING);
  return new Map(notes.map(note => [note, noteAppearance(note, landed(note))]));
}
