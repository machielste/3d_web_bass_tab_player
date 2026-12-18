import { $, node } from './dom.js';
import { formatTime } from './virtual-list.js';

// AI Overhaul: one pass over a whole song, started from the library. The dialog
// shows what a pass gets before anything is sent. It runs in the background, so
// the dialog can be closed and other songs played; the library header keeps
// showing it.

const POLL_MS = 1500;

async function request(path, body) {
  const response = await fetch(`/api/review/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The overhaul request failed.');
  return result;
}

// One line for a pass in the library header.
export function jobText(job) {
  const what = job.mode === 'overhaul' ? 'AI Overhaul' : 'AI revision';
  if (job.state === 'running') return `${what} · ${job.title} · ${job.messages?.at(-1) ?? 'Working'}`;
  if (job.state === 'failed') return `${what} · ${job.title} · failed`;
  if (job.state === 'cancelled') return `${what} · ${job.title} · cancelled`;
  const version = job.result?.version;
  return `${what} · ${job.title} · ${version ? `v${version} is ready` : 'no changes'}`;
}

// What a finished pass did, as a sentence.
export function resultText(result) {
  if (!result?.version) return 'It found nothing to change, so there is no new version.';
  const names = { added: 'added', removed: 'removed', changed: 'retimed or repitched', refingered: 're-fingered', technique: 'given other techniques' };
  const parts = Object.entries(result.kinds ?? {}).map(([kind, count]) => `${count} ${names[kind] ?? kind}`);
  return `Version ${result.version} is ready${parts.length ? `. Notes: ${parts.join(', ')}` : ''}.`;
}

export class Overhaul {
  // `play(song, seconds)` opens the song's newest version, optionally at a time.
  constructor({ play }) {
    this.play = play;
    this.song = null; this.plan = null; this.seen = new Set(); this.jobs = [];
    const dialog = $('overhaul-dialog');
    $('overhaul-close').addEventListener('click', () => dialog.close());
    $('overhaul-start').addEventListener('click', () => this.start());
    $('overhaul-cancel').addEventListener('click', () => this.act($('overhaul-cancel'), () => request('cancel', { song: this.song.id })));
    $('overhaul-play').addEventListener('click', () => this.listen());
    $('overhaul-again').addEventListener('click', () => { this.finished = null; this.show(); });
    $('overhaul-prepare').addEventListener('click', () => this.prepare());
    $('overhaul-publish').addEventListener('click', () => this.publish());
    $('overhaul-guidance').addEventListener('toggle', () => { if ($('overhaul-guidance').open) this.loadGuidance(); });
    $('overhaul-guidance-save').addEventListener('click', () => this.saveGuidance($('overhaul-guidance-text').value.trim()));
    $('overhaul-guidance-reset').addEventListener('click', () => this.saveGuidance(''));
    this.poll();
  }

  async open(song) {
    this.song = song; this.plan = null; this.finished = null;
    $('overhaul-title').textContent = song.title;
    $('overhaul-request').value = ''; $('overhaul-video').value = '';
    this.message('Looking at this song…');
    for (const id of ['overhaul-setup', 'overhaul-progress', 'overhaul-result']) $(id).hidden = true;
    if (!$('overhaul-dialog').open) $('overhaul-dialog').showModal();
    await this.reload();
  }

  async reload() {
    const song = this.song;
    try {
      const plan = await request(`overhaul?song=${song.id}`);
      if (song !== this.song) return;
      this.plan = plan;
      this.message(plan.available ? '' : plan.reason);
      this.finished ??= plan.job?.mode === 'overhaul' && ['done', 'failed', 'cancelled'].includes(plan.job.state) ? plan.job : null;
      this.show();
    } catch (error) { if (song === this.song) this.message(error.message); }
  }

  message(text) { $('overhaul-message').textContent = text; }

  // Run a button's request once at a time and report its error in the dialog.
  async act(button, work) {
    button.disabled = true;
    this.message('');
    try { return await work(); }
    catch (error) { this.message(error.message); return null; }
    finally { button.disabled = false; this.refreshJobs(); }
  }

  // The dialog's three states: choose, running, finished

  show() {
    const plan = this.plan;
    if (!plan?.available) return;
    const running = plan.job?.state === 'running', finished = !running && this.finished;
    $('overhaul-setup').hidden = running || Boolean(finished);
    $('overhaul-progress').hidden = !running;
    $('overhaul-result').hidden = !finished;
    if (running) this.showProgress(plan.job);
    else if (finished) this.showResult(finished);
    else this.showSetup();
  }

  showSetup() {
    const { versions, inputs, last_minutes: minutes, prepared, copies_on_edit: copies } = this.plan;
    $('overhaul-version').replaceChildren(...versions.map(version => {
      const option = node('option', '', `v${version.number}${version.number === 1 ? ' · original' : ` · ${version.summary || 'revision'}`}`);
      option.value = version.number;
      return option;
    }));
    $('overhaul-version').value = versions.at(-1).number;
    $('overhaul-facts').textContent = `${this.song.tuning.join(' ')} · ${formatTime(this.song.duration)}`;
    const list = (id, sent) => $(id).replaceChildren(...inputs.filter(input => input.sent === sent).map(input => node('li', '', input.detail)));
    list('overhaul-sent', true); list('overhaul-kept', false);
    $('overhaul-copy').hidden = !copies;
    $('overhaul-usage').textContent = `Uses your normal ${this.plan.runner} usage.${minutes ? ` The last one for this song took ${minutes} minutes.` : ' A whole song can take many minutes.'}`;
    this.showPrepared(prepared[0]);
  }

  showPrepared(folder) {
    $('overhaul-prepared').hidden = !folder;
    if (folder) { $('overhaul-folder').textContent = folder.folder; $('overhaul-publish').dataset.name = folder.name; }
  }

  showProgress(job) {
    $('overhaul-steps').replaceChildren(...(job.messages ?? []).map(text => node('li', '', text)));
  }

  showResult(job) {
    const result = job.result ?? {}, done = job.state === 'done';
    $('overhaul-outcome').textContent = done ? resultText(result)
      : job.state === 'cancelled' ? 'Cancelled. Nothing was changed.' : `It did not work: ${job.error} Nothing was changed.`;
    $('overhaul-outcome').classList.toggle('error', job.state === 'failed');
    $('overhaul-play').hidden = !result.version;
    $('overhaul-play').textContent = `▶ Play v${result.version}`;
    const section = (id, items, row) => { $(id).hidden = !items?.length; $(`${id}-list`).replaceChildren(...(items ?? []).map(row)); };
    section('overhaul-report', done && result.report, item => {
      const row = node('li', '');
      row.append(node('span', 'review-own-where', item.where), node('p', '', item.what));
      return row;
    });
    section('overhaul-unsure', done && result.uncertain, item => {
      const row = node('li', ''), time = node('button', 'review-time', formatTime(item.time));
      time.type = 'button'; time.title = 'Play from just before this';
      time.addEventListener('click', () => this.listen(item.time));
      row.append(time, node('span', 'review-text', item.note));
      return row;
    });
    const notes = done ? [result.media && `Could inspect: ${result.media}`, result.missing && `Missed: ${result.missing}`,
      result.rejected_lines?.length && `${result.rejected_lines.length} bars could not be read and were left as they were.`,
      result.protected?.length && 'Notes you asked for were kept.'].filter(Boolean) : [];
    $('overhaul-notes').replaceChildren(...notes.map(text => node('p', 'muted', text)));
    if (result.version) this.seen.add(job.id);
  }

  listen(seconds) {
    $('overhaul-dialog').close();
    this.play(this.song, seconds);
  }

  // Actions

  async start() {
    const job = await this.act($('overhaul-start'), () => {
      this.message(this.plan.copies_on_edit ? 'Making your copy…' : '');
      return request('overhaul/start', { song: this.song.id, version: Number($('overhaul-version').value), request: $('overhaul-request').value });
    });
    if (!job) return;
    this.message('');
    this.finished = null;
    this.plan = { ...this.plan, job, copies_on_edit: false };
    this.show();
  }

  async prepare() {
    const folder = await this.act($('overhaul-prepare'), () => request('overhaul/prepare', {
      song: this.song.id, version: Number($('overhaul-version').value), request: $('overhaul-request').value, video: $('overhaul-video').value }));
    if (folder) this.showPrepared(folder);
  }

  async publish() {
    const result = await this.act($('overhaul-publish'), () => request('overhaul/publish', { song: this.song.id, name: $('overhaul-publish').dataset.name }));
    if (result) { this.finished = { state: 'done', result }; await this.reload(); }
  }

  async loadGuidance() {
    try { this.showGuidance(await request('guidance?mode=overhaul')); }
    catch (error) { $('overhaul-guidance-status').textContent = error.message; }
  }

  showGuidance(guidance, text) {
    $('overhaul-guidance-text').value = guidance.guidance;
    $('overhaul-guidance-reset').disabled = guidance.is_default;
    $('overhaul-guidance-status').textContent = text ?? (guidance.is_default ? 'Using the default instructions.' : 'Your instructions.');
  }

  async saveGuidance(text) {
    try { this.showGuidance(await request('guidance', { mode: 'overhaul', text }), text ? 'Saved. Used from the next overhaul on.' : 'Back to the default instructions.'); }
    catch (error) { $('overhaul-guidance-status').textContent = error.message; }
  }

  // Background passes, for every song

  async poll() {
    await this.refreshJobs();
    const busy = this.jobs.some(job => job.state === 'running');
    setTimeout(() => this.poll(), busy ? POLL_MS : POLL_MS * 6);
  }

  async refreshJobs() {
    try { this.jobs = (await request('jobs')).jobs; } catch { return; }
    this.showJobs();
    if (!this.plan?.available || !$('overhaul-dialog').open) return;
    const job = this.jobs.find(item => item.source === this.song.id && item.mode === 'overhaul');
    if (!job || this.plan.job?.state !== 'running') return;
    this.plan.job = job;
    if (job.state === 'running') this.showProgress(job);
    else { this.finished = job; await this.reload(); }
  }

  showJobs() {
    const shown = this.jobs.filter(job => job.state === 'running' || (job.mode === 'overhaul' && !this.seen.has(job.id)));
    $('library-jobs').hidden = !shown.length;
    $('library-jobs').replaceChildren(...shown.slice(0, 3).map(job => {
      const row = node('button', `library-job ${job.state}`, jobText(job));
      row.type = 'button';
      row.addEventListener('click', () => {
        if (job.state !== 'running') this.seen.add(job.id);
        this.open(this.songOf(job));
      });
      return row;
    }));
  }

  // A pass names its song; the library fills in the rest when that row is loaded.
  songOf(job) { return this.findSong?.(job.source) ?? { id: job.source, title: job.title, tuning: [], duration: 0 }; }
}
