import { api, waitJob } from './api.js';

const START_DELAY_MS = 300;

// Short audio excerpts for the selected song. Every selection change advances
// `selection`; the server and any request still in flight use it to recognise
// work that is no longer wanted.
export class SongPreview {
  constructor({ audio, isVisible, status }) {
    Object.assign(this, { audio, isVisible, status });
    this.client = crypto.randomUUID();
    this.selection = 0;
    this.audio.volume = .4;
    try { this.enabled = localStorage.getItem('song-previews') !== 'off'; } catch { this.enabled = true; }
    this.audio.addEventListener('ended', () => this.status('Preview finished'));
  }

  setEnabled(enabled) {
    this.enabled = enabled;
    try { localStorage.setItem('song-previews', enabled ? 'on' : 'off'); } catch { /* The current session still works. */ }
  }

  stop() {
    clearTimeout(this.timer);
    this.selection++;
    if (this.audio.hasAttribute('src')) { this.audio.pause(); this.audio.removeAttribute('src'); this.audio.load(); }
    // Arrowing through the list requests nothing, so there is nothing to cancel.
    if (!this.requested) return;
    this.requested = false;
    api('preview/cancel', { client: this.client, selection: this.selection }).catch(() => {});
  }

  // Start once the selection has settled, so arrowing through the list stays quiet.
  playSoon(song) {
    const selection = this.selection;
    this.timer = setTimeout(() => this.play(song, selection), START_DELAY_MS);
  }

  async play(song, selection = this.selection, force = false) {
    if ((!this.enabled && !force) || !(song.available || song.personal) || !this.isVisible()) return;
    const current = () => this.isVisible() && selection === this.selection;
    this.status('Loading preview…');
    try {
      this.requested = true;
      const { job } = await api('preview', { id: song.id, client: this.client, selection });
      if (!current()) return;
      const result = await waitJob(job, current);
      if (!result || !current()) return;
      this.audio.src = result.audio_url;
      await this.audio.play();
      if (!current()) { this.audio.pause(); return; }
      this.status('Playing preview');
    } catch (error) {
      if (current()) this.status(error.name === 'NotAllowedError' ? 'Press Preview to listen' : `Preview unavailable: ${error.message}`);
    }
  }
}
