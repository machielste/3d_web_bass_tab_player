import { CoverVideo, coverNote } from './cover-video.js';
import { $, node } from './dom.js';
import { StandingInstructions } from './instructions.js';
import { agentNote, agentOptions, transcriptionOutcome } from './overhaul.js';

// New transcription: a recording on this computer becomes a new song. MuScriptor
// makes version 1; an AI can then go over the whole song and make version 2. It
// runs in the background like an AI Overhaul, and the library header follows it.

async function request(path, body) {
  const response = await fetch(`/api/review/${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'The transcription request failed.');
  return result;
}

// Open strings from low to high: standard four and five strings, and four-string drop D.
export const TUNINGS = ['EADG', 'DADG', 'BEADG'];

// What the dialog asks the engine for. Four-string EADG, Combined is the default.
// The request and cover video steer the AI pass, so they go only with an agent.
export function transcriptionRequest({ path, tuning, style, agent, request, video }) {
  return { path: path.trim().replace(/^"|"$/g, ''), tuning: TUNINGS.includes(tuning) ? tuning : 'EADG', style: style || 'combined',
    agent: agent || '', request: agent ? (request ?? '').trim() : '', video: agent ? (video ?? '').trim().replace(/^"|"$/g, '') : '' };
}

// The "Then" choices: the agents that can make version 2, or nothing.
export function followUps(agents) {
  return [...agents, { id: '', name: 'Nothing, version 1 only', available: true }];
}

export class NewSong {
  // `overhaul` shows a finished pass; `play(song)` opens a song.
  constructor({ overhaul, play }) {
    Object.assign(this, { overhaul, play });
    this.plan = null; this.job = null;
    const dialog = $('transcribe-dialog');
    $('new-song').addEventListener('click', () => this.open());
    $('transcribe-close').addEventListener('click', () => dialog.close());
    // A native picker left open would outlive the dialog that asked for it.
    dialog.addEventListener('close', () => request('transcribe/pick/cancel', {}).catch(() => {}));
    $('transcribe-setup').addEventListener('submit', event => { event.preventDefault(); this.start(); });
    $('transcribe-browse').addEventListener('click', () => this.browse());
    $('transcribe-agent').addEventListener('change', () => this.showAgent());
    this.instructions = new StandingInstructions('transcribe');
    this.video = new CoverVideo('transcribe', text => this.message(text));
    $('transcribe-cancel').addEventListener('click', () => this.cancel());
    $('transcribe-again').addEventListener('click', () => { this.job = null; this.show(); });
    $('transcribe-play').addEventListener('click', () => this.listen());
    $('transcribe-details').addEventListener('click', () => { $('transcribe-dialog').close(); this.overhaul.openPass(this.job); });
    overhaul.onJobs = jobs => this.follow(jobs);
    overhaul.onTranscription = job => this.open(job);
  }

  message(text) { $('transcribe-message').textContent = text; }

  // Opens the form, or a transcription that is running or finished.
  async open(job = null) {
    this.job = job;
    this.message(job ? '' : 'Looking for the transcriber…');
    if (!$('transcribe-dialog').open) $('transcribe-dialog').showModal();
    try {
      this.plan = await request('transcribe');
      this.job ??= this.plan.job;
      this.message(this.plan.available ? '' : this.plan.reason);
    } catch (error) { this.message(error.message); this.plan = null; }
    this.show();
  }

  show() {
    const job = this.job, running = job?.state === 'running', finished = job && !running;
    $('transcribe-setup').hidden = Boolean(job) || !this.plan?.available;
    $('transcribe-progress').hidden = !running;
    $('transcribe-result').hidden = !finished;
    if (running) $('transcribe-steps').replaceChildren(...(job.messages ?? []).map(text => node('li', '', text)));
    else if (finished) this.showResult(job);
    else if (this.plan?.available) this.showSetup();
  }

  showSetup() {
    const agents = followUps(this.plan.agents ?? []);
    $('transcribe-agent').replaceChildren(...agentOptions(agents));
    $('transcribe-agent').value = (agents.find(agent => agent.available) ?? agents.at(-1)).id;
    $('transcribe-folder').textContent = this.plan.in_library === false
      ? 'Its folder will be added to your library.' : '';
    $('transcribe-folder').title = this.plan.folder;
    this.showAgent();
  }

  agent() { return (this.plan?.agents ?? []).find(item => item.id === $('transcribe-agent').value); }

  showAgent() {
    const agent = this.agent();
    $('transcribe-steering').hidden = !agent;
    $('transcribe-cover').hidden = !agent?.watches;
    $('transcribe-video-note').textContent = agent?.watches ? coverNote(agent) : '';
    $('transcribe-note').textContent = agent
      ? `Transcribing takes a few minutes on the graphics card. Then ${agentNote(agent)} It uses your ${agent.usage} usage.`
      : 'Transcribing takes a few minutes on the graphics card.';
  }

  showResult(job) {
    $('transcribe-outcome').textContent = transcriptionOutcome(job);
    $('transcribe-outcome').classList.toggle('error', job.state === 'failed');
    const pass = job.result?.overhaul;
    $('transcribe-play').hidden = !job.source || job.state === 'failed';
    $('transcribe-play').textContent = `▶ Play v${pass?.version ?? 1}`;
    $('transcribe-details').hidden = !job.source || !(pass || job.result?.overhaul_error);
  }

  // Keeps the dialog's job current while the library polls.
  follow(jobs) {
    if (!this.job || !$('transcribe-dialog').open) return;
    const current = jobs.find(job => job.id === this.job.id);
    if (!current) return;
    this.job = current;
    this.show();
  }

  // Actions

  async start() {
    const button = $('transcribe-start');
    button.disabled = true;
    this.message('');
    try {
      if (this.agent()) await this.instructions.saveChanges();
      this.job = await request('transcribe', transcriptionRequest({
        path: $('transcribe-path').value, tuning: $('transcribe-tuning').value, style: $('transcribe-style').value,
        agent: $('transcribe-agent').value, request: $('transcribe-request').value,
        video: this.agent()?.watches ? this.video.path() : '' }));
      $('transcribe-request').value = ''; this.video.clear(); // They were about this recording.
      this.show();
      this.overhaul.refreshJobs();
    } catch (error) { this.message(error.message); }
    finally { button.disabled = false; }
  }

  async browse() {
    $('transcribe-browse').disabled = true;
    this.message('Choose a recording…');
    try {
      const result = await request('transcribe/pick', {});
      if (result.path) $('transcribe-path').value = result.path;
      this.message('');
    } catch (error) { this.message(`${error.message} You can also paste the path.`); }
    finally { $('transcribe-browse').disabled = false; }
  }

  async cancel() {
    $('transcribe-cancel').disabled = true;
    try { this.job = await request('transcribe/cancel', { id: this.job.id }); this.message('Stopping…'); }
    catch (error) { this.message(error.message); }
    finally { $('transcribe-cancel').disabled = false; this.overhaul.refreshJobs(); }
  }

  listen() {
    $('transcribe-dialog').close();
    this.play(this.overhaul.songOf(this.job));
  }
}
