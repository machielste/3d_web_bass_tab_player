const MARKERS = { slap: 'S', pop: 'P', harmonic: 'H', pinch_harmonic: 'PH', palm_mute: 'PM' };

export function slideTarget(note) {
  // A chart can carry both fields. The pitched slide defines the fret path.
  return note.slide_to ?? note.slide_unpitched_to ?? null;
}

export function fretAt(note, time) {
  const target = slideTarget(note);
  if (target === null || note.end <= note.time) return note.fret;
  const progress = Math.max(0, Math.min(1, (time - note.time) / (note.end - note.time)));
  return note.fret + (target - note.fret) * progress;
}

// Build these once per song. Playback reuses the glyphs and instance buffers.
export function noteAppearance(note) {
  const techniques = note.techniques ?? [];
  const markers = techniques.map(name => MARKERS[name]).filter(Boolean);
  if (note.slide_to != null) markers.push('SL');
  if (note.slide_unpitched_to != null) markers.push('US');
  return {
    label: techniques.includes('ghost') ? '×' : String(note.fret),
    harmonic: techniques.includes('harmonic') || techniques.includes('pinch_harmonic'),
    markers
  };
}
