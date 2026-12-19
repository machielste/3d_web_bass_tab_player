import { $ } from './dom.js';

// An optional cover video for Astra's pass, in the AI Overhaul and New transcription
// dialogs: `${prefix}-video`, its Browse… button and a note. Only its path goes to the
// player's server; the transcriber copies the video into the pass's folder.

// What the dialog says about a cover video for the chosen agent.
export function coverNote(agent) {
  if (!agent) return '';
  return agent.watches
    ? `${agent.name} can look at stills from it, for example to see the fingering in a tricky passage. They are sent like the excerpts it hears. A link is downloaded first, at up to 1080p with the highest frame rate it has; the pass's copy is deleted afterwards.`
    : `${agent.name} cannot watch video, so its pass leaves the video out. A prepared folder for another agent includes it.`;
}

export class CoverVideo {
  // `message(text)` reports in the dialog.
  constructor(prefix, message) {
    Object.assign(this, { message, input: $(`${prefix}-video`), button: $(`${prefix}-video-browse`) });
    this.button.addEventListener('click', () => this.browse());
  }

  path() { return this.input.value.trim().replace(/^"|"$/g, ''); }
  clear() { this.input.value = ''; }

  async browse() {
    this.button.disabled = true;
    try {
      const response = await fetch('/api/review/video/pick', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'The video picker could not open.');
      if (result.path) this.input.value = result.path;
    } catch (error) { this.message(`${error.message} You can also paste the path.`); }
    finally { this.button.disabled = false; }
  }
}
