// Review mode: pause, say what is wrong, let an AI pass revise the song, listen again.
// Comments, AI passes and versions are handled by the server (and the bass
// transcriber behind it). This module only shows them and records comments.
import { $ } from './dom.js';
import { formatTime } from './virtual-list.js';

const Recognition = globalThis.SpeechRecognition || globalThis.webkitSpeechRecognition;
const POLL_MS = 1200;
const TIME_TOLERANCE = .004;  // Seconds; changes and chart notes share one timing source.
const JUMP_LEAD = 1.5;        // Seconds of run-up before a change.
const COMMENT_LEAD = 4;       // A comment usually refers to what was just heard.
const STATUS_TEXT = { done: 'Done', partly: 'Partly done', not_done: 'Not done', question: 'Question' };

async function request(path, body) {
  const response = await fetch(`/api/review/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The review request failed.');
  return result;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Chart notes a version changed, mapped to who made the change: "requested" (a
// comment asked for it) or "own" (Claude's fix). Native notes are found by id;
// ToneLib versions have none, so those match by time, lane and fret.
export function changedNotes(notes, changes) {
  const found = new Map();
  const byId = new Map(notes.filter(note => note.id !== undefined).map(note => [note.id, note]));
  for (const change of changes) {
    const target = change.after;
    if (!target) continue;
    const origin = change.origin === 'own' ? 'own' : 'requested';
    if (byId.size) {
      if (byId.has(target.id)) found.set(byId.get(target.id), origin);
      continue;
    }
    for (const note of notes) {
      if (note.string === target.lane && note.fret === target.fret && Math.abs(note.time - target.time) < TIME_TOLERANCE) {
        found.set(note, origin);
        break;
      }
    }
  }
  return found;
}

const countText = (count, noun) => `${count} ${noun}${count === 1 ? '' : 's'}`;

// Distinct change times, for jumping between them.
export function changeTimes(changes) {
  const times = changes.map(change => (change.after ?? change.before).time).sort((a, b) => a - b);
  return times.filter((time, i) => i === 0 || time - times[i - 1] > .25);
}

export class ReviewPanel {
  // `host` gives access to the player: audio, highway(), switchChart(chart),
  // seek(seconds), play() and message(text, error).
  constructor(host) {
    this.host = host;
    this.audio = host.audio;
    this.chart = null;
    this.state = null;
    this.token = 0;
    this.pollTimer = null;
    this.draft = null;
    this.recognition = null;
    this.listening = false;
    this.times = [];
    this.ready = null;
    this.guidance = null;
    this.wire();
  }

  // Song changes

  // The chart to show for a song opened from the library: its latest review
  // version when there is one, so reviewing continues where it stopped.
  async preferred(chart) {
    if (!chart?.source) return chart;
    try {
      const state = await request(`status?song=${chart.source}`);
      const latest = state.session?.versions.at(-1)?.number ?? 1;
      // A personal copy is played from itself, also when the original file changed.
      if (state.available && (latest > 1 || state.personal)) {
        return await request('open', { song: chart.source, version: latest });
      }
    } catch { /* Open the song that was chosen. */ }
    return chart;
  }

  async load(chart) {
    const token = ++this.token;
    this.cancelComment(false);
    this.chart = chart; this.state = null; this.ready = null;
    clearTimeout(this.pollTimer);
    if (!chart.source) this.state = { available: false, reason: 'Open this song from the library to review it.' };
    this.render();
    if (!chart.source) return;
    try {
      const state = await request(`status?song=${chart.source}&version=${chart.version ?? 1}`);
      if (token === this.token) this.apply(state);
    } catch (error) {
      if (token === this.token) { this.state = { available: false, reason: error.message }; this.render(); }
    }
  }

  apply(state) {
    this.state = state;
    if (state.job?.state === 'running') this.poll();
    this.render();
  }

  get available() { return Boolean(this.chart && this.state?.available); }
  get versions() { return this.state?.session?.versions ?? []; }
  get current() { return this.state?.current ?? 1; }
  get currentVersion() { return this.versions.find(v => v.number === this.current); }
  get pending() { return (this.state?.session?.comments ?? []).filter(c => c.status === 'pending'); }

  // Comments

  startComment() {
    if (!this.available || this.draft) return;
    this.draft = { time: this.audio.currentTime, wasPlaying: !this.audio.paused };
    this.audio.pause();
    $('comment-text').value = '';
    $('comment-when').textContent = `at ${formatTime(this.draft.time)} · v${this.current}`;
    $('comment-error').textContent = '';
    $('comment-box').hidden = false;
    $('comment-text').focus();
    this.listen();
  }

  listen() {
    if (!Recognition) {
      $('comment-state').textContent = 'Type your comment (this browser has no speech recognition)';
      return;
    }
    this.stopListening();
    const recognition = new Recognition();
    recognition.lang = navigator.language || 'en-US';
    recognition.continuous = true;
    recognition.interimResults = true;
    const before = $('comment-text').value.trim();
    recognition.onresult = event => {
      let spoken = '';
      for (const result of event.results) spoken += result[0].transcript;
      $('comment-text').value = [before, spoken.trim()].filter(Boolean).join(' ');
    };
    recognition.onerror = event => {
      const text = { 'not-allowed': 'Microphone blocked. Allow it in the address bar, or type.',
        'service-not-allowed': 'Speech recognition is blocked. Type instead.',
        network: 'The speech service is unreachable. Type instead.',
        'no-speech': 'Nothing heard. Press the mic to try again, or type.',
        'audio-capture': 'No microphone found. Type instead.' }[event.error];
      if (text) $('comment-error').textContent = text;
    };
    recognition.onend = () => { if (this.recognition === recognition) { this.recognition = null; this.setListening(false); } };
    try {
      recognition.start();
      this.recognition = recognition;
      this.setListening(true);
    } catch {
      this.setListening(false);
    }
  }

  stopListening() {
    const recognition = this.recognition;
    this.recognition = null;
    recognition?.stop();
    this.setListening(false);
  }

  setListening(listening) {
    this.listening = listening;
    $('comment-box').classList.toggle('listening', listening);
    $('comment-mic').setAttribute('aria-pressed', String(listening));
    $('comment-mic').textContent = listening ? '■ Stop' : '● Speak';
    $('comment-state').textContent = listening ? 'Listening… say what is wrong here' : 'Edit if needed, then save';
  }

  async saveComment() {
    const text = $('comment-text').value.trim();
    if (!this.draft) return;
    if (!text) { this.cancelComment(); return; }
    this.stopListening();
    $('comment-save').disabled = true;
    const token = this.token;
    try {
      const state = await request('comment', { song: this.chart.source, version: this.current, time: this.draft.time, text });
      if (token !== this.token) return;
      const { wasPlaying } = this.draft;
      this.closeComment();
      this.apply(state);
      if (wasPlaying) this.host.play();
    } catch (error) {
      $('comment-error').textContent = error.message;
    } finally {
      $('comment-save').disabled = false;
    }
  }

  cancelComment(resume = true) {
    if (!this.draft) return;
    const { wasPlaying } = this.draft;
    this.stopListening();
    this.closeComment();
    if (resume && wasPlaying) this.host.play();
  }

  closeComment() {
    this.draft = null;
    $('comment-box').hidden = true;
    $('comment-box').classList.remove('listening');
  }

  async deleteComment(id) {
    try { this.apply(await request('comment/delete', { song: this.chart.source, version: this.current, id })); }
    catch (error) { this.host.message(error.message, true); }
  }

  // AI passes and versions

  async revise() {
    try {
      const job = await request('revise', { song: this.chart.source, version: this.current });
      this.state = { ...this.state, job };
      this.ready = null;
      this.render();
      this.poll();
    } catch (error) {
      this.host.message(error.message, true);
    }
  }

  async cancelPass() {
    $('review-cancel').disabled = true;
    try {
      await request('cancel', { song: this.chart.source });
      this.poll();
    } catch (error) {
      this.host.message(error.message, true);
    } finally {
      $('review-cancel').disabled = false;
    }
  }

  // The original file changed after the personal copy was made.
  async resolveOriginal(choice) {
    try {
      await request('original', { song: this.chart.source, choice });
      if (choice === 'replace') await this.host.switchChart(await request('open', { song: this.chart.source, version: 1 }));
      else this.apply(await request(`status?song=${this.chart.source}&version=${this.current}`));
    } catch (error) {
      this.host.message(error.message, true);
    }
  }

  poll() {
    clearTimeout(this.pollTimer);
    const token = this.token;
    this.pollTimer = setTimeout(async () => {
      try {
        const job = await request(`job?song=${this.chart.source}`);
        if (token !== this.token) return;
        if (job.state === 'running') {
          this.state = { ...this.state, job };
          this.renderStatus();
          this.poll();
          return;
        }
        const state = await request(`status?song=${this.chart.source}&version=${this.current}`);
        if (token !== this.token) return;
        this.ready = job.state === 'done' && job.result?.version > this.current ? job.result.version : null;
        this.apply(state);
      } catch {
        if (token === this.token) this.poll();
      }
    }, POLL_MS);
  }

  async openVersion(number) {
    if (!this.chart || number === this.current) return;
    try {
      const chart = await request('open', { song: this.chart.source, version: number });
      await this.host.switchChart(chart);
    } catch (error) {
      this.host.message(error.message, true);
      this.render();
    }
  }

  jump(direction) {
    if (!this.times.length) return false;
    const now = this.audio.currentTime + JUMP_LEAD;
    const target = direction > 0
      ? this.times.find(time => time > now + .3) ?? this.times[0]
      : [...this.times].reverse().find(time => time < now - .3) ?? this.times.at(-1);
    this.host.seek(Math.max(0, target - JUMP_LEAD));
    return true;
  }

  // Keyboard: C comments; [ ] or , . move between this version's changes.
  // Brackets need AltGr on many layouts, so modifiers do not block them.
  keydown(event) {
    if (!this.available || event.repeat || event.metaKey) return false;
    const key = event.key.toLowerCase();
    if (key === 'c' && !event.ctrlKey && !event.altKey) { this.startComment(); return true; }
    if (key === ']' || (key === '.' && !event.ctrlKey)) return this.jump(1);
    if (key === '[' || (key === ',' && !event.ctrlKey)) return this.jump(-1);
    return false;
  }

  // Rendering

  render() {
    const available = this.available;
    $('review').hidden = !available && !(this.chart && this.chart.format !== 'Rocksmith 2014' && this.state?.reason);
    $('review-body').hidden = !available;
    $('review-unavailable').textContent = available ? '' : this.state?.reason ?? '';
    this.highlight();
    this.renderMarks();
    if (!available) return;
    $('review-copy').hidden = !this.state.copies_on_edit;
    $('review-original').hidden = !this.state.source_changed;
    this.renderVersions();
    this.renderComments();
    this.renderStatus();
    this.renderResult();
  }

  renderVersions() {
    const select = $('review-version');
    const versions = this.versions.length ? this.versions : [{ number: 1, summary: '' }];
    select.replaceChildren(...versions.map(version => {
      const option = element('option', '', version.number === 1 ? 'v1 · original' : `v${version.number} · ${version.summary || 'revision'}`);
      option.value = String(version.number);
      option.title = option.textContent;
      return option;
    }));
    select.value = String(this.current);
    select.disabled = versions.length < 2;
    const latest = versions.at(-1).number;
    const newer = this.ready ?? (latest > this.current ? latest : null);
    $('review-newer').hidden = !newer;
    if (newer) {
      $('review-newer').dataset.version = String(newer);
      $('review-newer').textContent = this.ready ? `▶ Listen to v${newer} — it is ready` : `Newest: v${newer} ▸`;
      $('review-newer').classList.toggle('ready', Boolean(this.ready));
    }
    const native = this.state.session?.format === 'basstab' || (this.chart.format === 'BassTab' && !this.state.session);
    $('review-export').hidden = !native;
    $('review-export').href = `/api/review/export?${new URLSearchParams({ song: this.chart.source, version: this.current })}`;
    $('review-export').textContent = `Save v${this.current} as a file`;
  }

  renderComments() {
    const pending = this.pending;
    $('review-comments').replaceChildren(...pending.map(comment => {
      const item = element('li');
      const time = element('button', 'review-time', formatTime(comment.time));
      time.type = 'button'; time.title = 'Listen from just before this comment';
      time.addEventListener('click', () => this.host.seek(Math.max(0, comment.time - COMMENT_LEAD)));
      const text = element('span', 'review-text', comment.text);
      if (comment.answer?.reply) text.title = comment.answer.reply;
      const remove = element('button', 'review-delete', '✕');
      remove.type = 'button'; remove.setAttribute('aria-label', `Delete comment at ${formatTime(comment.time)}`);
      remove.addEventListener('click', () => this.deleteComment(comment.id));
      item.append(time, text, remove);
      return item;
    }));
    $('review-empty').hidden = pending.length > 0;
  }

  renderStatus() {
    const job = this.state?.job ?? { state: 'idle' };
    const status = $('review-status');
    status.className = `review-status ${job.state}`;
    if (job.state === 'running') status.textContent = job.messages?.at(-1) ?? 'Working…';
    else if (job.state === 'failed') status.textContent = `The AI pass failed: ${job.error}`;
    else if (job.state === 'cancelled') status.textContent = 'Cancelled. Nothing was changed.';
    else if (job.state === 'done' && job.result?.state === 'no_changes') status.textContent = 'No changes were made. See the replies below.';
    else status.textContent = '';
    const running = job.state === 'running', pending = this.pending.length;
    $('review-cancel').hidden = !running;
    $('review-revise').disabled = !pending || running;
    $('review-revise').textContent = running ? 'Revising…' : pending ? `Revise with AI (${pending})` : 'Revise with AI';
  }

  renderResult() {
    const version = this.currentVersion;
    const job = this.state?.job;
    // Replies of a pass that changed nothing belong to comments that stay pending.
    const unanswered = job?.state === 'done' && job.result?.state === 'no_changes' ? job.result.replies ?? [] : [];
    const changes = version?.changes ?? [];
    const replies = [...(version?.replies ?? []), ...unanswered];
    const ownFixes = version?.own_fixes ?? [], unsure = version?.uncertain ?? [];
    $('review-result').hidden = !changes.length && !replies.length;
    $('review-unsure').hidden = !unsure.length;
    $('review-unsure-list').replaceChildren(...unsure.map(item => {
      const row = element('li'), time = element('button', 'review-time', formatTime(item.time));
      time.type = 'button'; time.title = 'Listen from just before this';
      time.addEventListener('click', () => this.host.seek(Math.max(0, item.time - COMMENT_LEAD)));
      row.append(time, element('span', 'review-text', item.note));
      return row;
    }));
    const own = changes.filter(change => change.origin === 'own').length;
    $('review-summary').replaceChildren();
    if (version && version.number > 1) {
      const parts = [element('span', 'review-count requested', countText(changes.length - own, 'change')),
        element('span', 'review-count own', `${own} own fix${own === 1 ? '' : 'es'}`)];
      if (version.edits_failed) parts.push(element('span', 'review-count', `${version.edits_failed} rejected`));
      $('review-summary').append(`v${version.number}: `, ...parts);
    }
    $('review-nav').hidden = !this.times.length;
    $('review-own').hidden = !ownFixes.length;
    $('review-own-list').replaceChildren(...ownFixes.map(fix => {
      const item = element('li');
      item.append(element('span', 'review-own-where', fix.where), element('p', '', fix.what));
      return item;
    }));
    const comments = new Map((this.state?.session?.comments ?? []).map(comment => [comment.id, comment]));
    $('review-replies').replaceChildren(...replies.map(reply => {
      const comment = comments.get(reply.comment);
      const item = element('li', `reply ${reply.status}`);
      const head = element('button', 'review-quote', comment ? `${formatTime(comment.time)} “${comment.text}”` : 'Comment');
      head.type = 'button';
      if (comment) head.addEventListener('click', () => this.host.seek(Math.max(0, comment.time - COMMENT_LEAD)));
      item.append(head, element('span', 'review-reply-status', STATUS_TEXT[reply.status] ?? reply.status), element('p', '', reply.reply));
      return item;
    }));
  }

  highlight() {
    const highway = this.host.highway();
    const changes = this.available ? this.currentVersion?.changes ?? [] : [];
    this.times = changeTimes(changes);
    highway?.setHighlights(this.chart ? changedNotes(this.chart.notes, changes) : new Map());
  }

  // Standing instructions for every AI pass; global, so loaded once when first opened.

  async loadGuidance() {
    if (this.guidance) return;
    $('guidance-status').textContent = 'Loading…';
    try {
      this.showGuidance(await request('guidance'));
    } catch (error) {
      $('guidance-status').textContent = error.message;
    }
  }

  showGuidance(guidance) {
    this.guidance = guidance;
    $('guidance-text').value = guidance.guidance;
    $('guidance-status').textContent = guidance.is_default ? 'Using the default instructions.' : 'Your instructions.';
    $('guidance-reset').disabled = guidance.is_default;
  }

  async saveGuidance(text) {
    $('guidance-save').disabled = true;
    try {
      this.showGuidance(await request('guidance', { text }));
      $('guidance-status').textContent = text ? 'Saved. Used from the next pass on.' : 'Back to the default instructions.';
    } catch (error) {
      $('guidance-status').textContent = error.message;
    } finally {
      $('guidance-save').disabled = false;
    }
  }

  renderMarks() {
    const marks = $('review-marks');
    const duration = this.chart?.duration || 0;
    if (!this.available || !duration) { marks.replaceChildren(); return; }
    const mark = (time, kind, title) => {
      const node = element('i', `review-mark ${kind}`);
      node.style.left = `${Math.min(100, Math.max(0, time / duration * 100))}%`;
      node.title = title;
      return node;
    };
    const changes = this.currentVersion?.changes ?? [];
    marks.replaceChildren(
      ...changes.map(change => mark((change.after ?? change.before).time,
        `${change.kind === 'removed' ? 'removed' : 'changed'}${change.origin === 'own' ? ' own' : ''}`,
        `${change.origin === 'own' ? 'Claude’s own fix: ' : ''}${change.kind} ${(change.after ?? change.before).pitch}`)),
      ...this.pending.map(comment => mark(comment.time, 'comment', comment.text)));
  }

  wire() {
    $('review-record').addEventListener('click', () => this.startComment());
    $('review-revise').addEventListener('click', () => this.revise());
    $('review-version').addEventListener('change', event => this.openVersion(Number(event.target.value)));
    $('review-newer').addEventListener('click', event => this.openVersion(Number(event.currentTarget.dataset.version)));
    $('review-cancel').addEventListener('click', () => this.cancelPass());
    $('review-keep-copy').addEventListener('click', () => this.resolveOriginal('keep'));
    $('review-use-changed').addEventListener('click', () => this.resolveOriginal('replace'));
    $('review-prev').addEventListener('click', () => this.jump(-1));
    $('review-next').addEventListener('click', () => this.jump(1));
    $('guidance').addEventListener('toggle', () => { if ($('guidance').open) this.loadGuidance(); });
    $('guidance-save').addEventListener('click', () => this.saveGuidance($('guidance-text').value.trim()));
    $('guidance-reset').addEventListener('click', () => this.saveGuidance(''));
    $('comment-mic').addEventListener('click', () => this.listening ? this.stopListening() : this.listen());
    $('comment-save').addEventListener('click', () => this.saveComment());
    $('comment-cancel').addEventListener('click', () => this.cancelComment());
    // Typing takes over from dictation; Enter saves and Escape cancels.
    $('comment-text').addEventListener('input', () => { if (this.listening) this.stopListening(); });
    $('comment-text').addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); this.saveComment(); }
      else if (event.key === 'Escape') { event.preventDefault(); this.cancelComment(); }
    });
  }
}
