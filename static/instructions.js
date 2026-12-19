import { $ } from './dom.js';

// The standing instructions for every AI Overhaul. The AI Overhaul and New
// transcription dialogs each have the controls, named after their prefix
// (`overhaul-guidance`, `overhaul-guidance-text`, …); both edit the same text.

async function request(path, body) {
  const response = await fetch(`/api/review/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The instructions could not be changed.');
  return result;
}

export class StandingInstructions {
  constructor(prefix) {
    this.part = name => $(`${prefix}-guidance${name}`);
    this.current = null; // The instructions as last loaded or saved.
    this.part('').addEventListener('toggle', () => { if (this.part('').open) this.load(); });
    this.part('-text').addEventListener('input', () => this.status(this.changed() ? 'Not saved yet. Starting the pass saves it.' : this.describe()));
    this.part('-save').addEventListener('click', () => this.save(this.text()));
    this.part('-reset').addEventListener('click', () => this.save(''));
  }

  text() { return this.part('-text').value.trim(); }
  changed() { return this.current !== null && this.text() !== this.current.guidance.trim(); }
  status(text) { this.part('-status').textContent = text; }
  describe() { return this.current?.is_default ? 'Using the default instructions.' : 'Your instructions.'; }

  // Fresh each time they are opened: the other dialog may have changed them.
  async load() {
    try { this.show(await request('guidance?mode=overhaul')); }
    catch (error) { this.status(error.message); }
  }

  show(guidance, text) {
    this.current = guidance;
    this.part('-text').value = guidance.guidance;
    this.part('-reset').disabled = guidance.is_default;
    this.status(text ?? this.describe());
  }

  async store(text) {
    this.show(await request('guidance', { mode: 'overhaul', text }), text ? 'Saved. Used from the next overhaul on.' : 'Back to the default instructions.');
  }

  async save(text) {
    try { await this.store(text); } catch (error) { this.status(error.message); }
  }

  // A pass that starts now follows edits that were not saved yet. Throws when saving fails.
  async saveChanges() {
    if (this.changed()) await this.store(this.text());
  }
}
