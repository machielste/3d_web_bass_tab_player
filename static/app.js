import { api, upload, waitJob } from './api.js';
import { $ } from './dom.js';
import { SongLibrary } from './library.js';
import { formatTime } from './virtual-list.js';
import { RenderLoop } from './render-loop.js';
import { PlaybackClock } from './playback-clock.js';
import { RenderStats } from './render-stats.js';
import { resolutionMode } from './render-resolution.js';
import { ReviewPanel } from './review.js';

const HUD_INTERVAL_MS = 100;
const CHECK_LEAD = 3;  // Seconds of run-up before a place worth checking.
const audio = $('audio');
// `request` numbers each attempt to open a song; a newer attempt or leaving
// the player abandons the older ones.
let highway, highwayPromise, chart = null, loading = false, request = 0, seeking = false, buffering = true;
let lastHudTime = -Infinity;
let lastResolution = null, resolutionText = '';
const motionClock = new PlaybackClock();
// `renderStats` is `stats` while the debug overlay is switched on, otherwise null.
const stats = new RenderStats();
let renderStats = null;
const renderLoop = new RenderLoop({
  draw: drawFrame,
  isPlaying: canAnimate,
  isVisible: () => highway && !document.hidden && !$('playback').hidden
});
const review = new ReviewPanel({ audio, highway: () => highway, switchChart, seek: seekTo, play, message });
const library = new SongLibrary(async (song, seconds) => {
  await openSong(`Opening ${song.title}…`, 'Could not open this song.', async current => {
    const { job } = await api('play', { id: song.id });
    return waitJob(job, current);
  });
  if (seconds !== undefined && chart?.source === song.id) seekTo(Math.max(0, seconds - CHECK_LEAD));
});

function message(text = '', error = false) {
  $('message').textContent = text;
  $('message').classList.toggle('error', error);
  $('message').hidden = !text;
}

// Views and navigation

const playerUrl = song => `?${new URLSearchParams({ song: song.id,
  ...(song.source ? { source: song.source, version: song.version ?? 1 } : {}) })}`;

function setView(player) {
  resetPlaybackTiming(player ? 'player-view' : 'library-view');
  $('library').hidden = player; $('playback').hidden = !player;
  document.body.classList.toggle('playing-view', player);
  $('player-more').open = false;
  library.setVisible(!player);
  if (!player) { audio.pause(); history.replaceState({}, '', '/'); }
  else {
    if (chart) {
      history.replaceState({}, '', playerUrl(chart));
      document.title = `${chart.title} — Tab Player`;
    }
    highway?.resize();
  }
  renderLoop.invalidate();
}

function showLibrary() {
  ++request; loading = false; message(); review.cancelComment(false); setView(false); updateState();
  document.title = 'Song Library — Tab Player';
}

function updateState() {
  const playing = chart && !audio.paused && !audio.ended;
  $('state').textContent = loading ? 'Opening…' : playing ? 'Playing' : audio.ended ? 'Finished' : chart ? 'Paused' : 'Ready';
  $('state').className = `state${loading ? ' loading' : playing ? ' playing' : ''}`;
  $('play-icon').textContent = playing ? 'Ⅱ' : '▶';
  $('play').setAttribute('aria-label', playing ? 'Pause' : 'Play');
  for (const id of ['play', 'seek', 'restart']) $(id).disabled = !chart || loading;
  for (const id of ['open', 'player-open']) $(id).disabled = loading;
  lastHudTime = -Infinity;
  renderLoop.invalidate();
}

// Opening songs

async function ensureHighway() {
  if (!highwayPromise) highwayPromise = import('./highway.js').then(({ Highway }) => {
    highway = new Highway($('stage'), () => renderLoop.invalidate());
    highway.setResolution($('render-resolution').value);
    if (renderStats) installStats();
    highway.renderer.domElement.addEventListener('webglcontextlost', event => {
      event.preventDefault(); audio.pause(); message('The graphics connection was lost. Reload the page to continue.', true);
    });
    return highway;
  }).catch(error => { highwayPromise = null; throw error; });
  return highwayPromise;
}

function installStats() {
  stats.install($('stage'), {
    reportContext: diagnosticsContext,
    onClockChange: () => resetPlaybackTiming(stats.rawClock ? 'raw-clock' : 'smooth-clock')
  });
}

function setDebugOverlay() {
  const enabled = $('debug-overlay').checked;
  try { localStorage.setItem('debug-overlay', enabled ? 'on' : 'off'); } catch { /* The current session still works. */ }
  renderStats = enabled ? stats : null;
  if (enabled && highway) installStats();
  stats.setVisible(enabled);
  resetPlaybackTiming('debug-overlay');
}

function diagnosticsContext() {
  const canvas = highway.renderer.domElement;
  return {
    userAgent: navigator.userAgent, song: chart?.title,
    visibility: document.visibilityState, focused: document.hasFocus(), devicePixelRatio,
    viewport: [highway.width, highway.height], drawingBuffer: [canvas.width, canvas.height],
    rendering: { mode: highway.resolutionMode, ...highway.resolution, deviceRatio: highway.deviceRatio }
  };
}

// Show the player in its loading state, then the chart that `load` resolves
// to. `load(current)` may resolve to null when the request was abandoned.
async function openSong(opening, failure, load) {
  const id = ++request, current = () => id === request;
  audio.pause(); loading = true; setView(true); updateState();
  message(opening);
  try {
    const loaded = await load(current);
    // A reviewed song continues at its latest version.
    const song = await review.preferred(loaded);
    if (!song || !current()) return;
    await showSong(song, true, current);
  } catch (error) {
    if (current()) message(error.message || failure, true);
  } finally {
    if (current()) { loading = false; updateState(); }
  }
}

async function showSong(song, autoplay = true, current = () => true) {
  await ensureHighway();
  // The first song also loads the renderer; the request can be abandoned meanwhile.
  if (!current()) return;
  highway.setSong(song);
  chart = song;
  motionClock.reset();
  renderStats?.reset();
  $('empty').hidden = true;
  $('title').textContent = chart.title;
  $('eyebrow').textContent = 'BASS';
  $('subtitle').textContent = chart.artist || '';
  $('song-source').textContent = `${chart.format} · ${chart.strings.length}-string bass`;
  $('note-techniques').hidden = chart.format === 'ToneLib';  // ToneLib scores carry no techniques.
  $('legend').replaceChildren(...chart.strings.map((name, i) => {
    const element = document.createElement('span');
    const dot = document.createElement('i'); dot.style.setProperty('--string', highway.colors[i]);
    element.append(dot, document.createTextNode(name)); return element;
  }));
  document.title = `${chart.title} — Tab Player`;
  history.replaceState({}, '', playerUrl(chart));
  audio.src = chart.audio_url;
  audio.load();
  $('seek').value = '0';
  loading = false;
  updateState();
  review.load(chart);
  if (autoplay) await play();
}

// Show another version of the open song at the same moment, still playing if it was.
async function switchChart(next) {
  const id = ++request, current = () => id === request;
  const time = audio.currentTime, resume = !audio.paused && !audio.ended;
  audio.pause(); loading = true; updateState();
  try {
    await showSong(next, false, current);
    if (!current()) return;
    if (audio.readyState < 1) {
      await new Promise(resolve => {
        audio.addEventListener('loadedmetadata', resolve, { once: true });
        audio.addEventListener('error', resolve, { once: true });
      });
    }
    if (!current()) return;
    seekTo(Math.min(time, Number.isFinite(audio.duration) ? audio.duration : time));
    if (resume) await play();
  } catch (error) {
    if (current()) message(error.message || 'This version could not be opened.', true);
  } finally {
    if (current()) { loading = false; updateState(); }
  }
}

async function openFile() {
  const file = $('file').files[0];
  if (!file) return;
  await openSong(`Opening ${file.name}…`, 'Could not open the selected file.',
    () => upload(`/api/open?name=${encodeURIComponent(file.name)}`, file, 'This song could not be opened.'));
  $('file').value = '';
}

async function openPreloaded() {
  const { song: key, source, version } = Object.fromEntries(new URL(location.href).searchParams);
  if (!key || !/^[a-f0-9]{64}$/.test(key)) return;
  setView(true);
  if (source) {
    // Ask for the song itself, so that a reload also works after the server
    // restarted or its prepared audio was cleaned up.
    const result = await fetch('/api/review/open', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ song: source, version: Number(version) || 1 }) });
    if (result.ok) { await showSong(await result.json(), false); return; }
  }
  const response = await fetch(`/songs/${key}/chart.json`);
  if (!response.ok) throw new Error('The preloaded song is no longer available.');
  await showSong(await response.json(), false);
}

// Transport

async function play() {
  try {
    if (audio.ended) audio.currentTime = 0;
    await audio.play();
    message();
  } catch (error) {
    const blocked = error.name === 'NotAllowedError';
    message(blocked ? 'Ready. Press Play to begin.' : 'Audio could not start. Try opening the song again.', !blocked);
  }
}

const togglePlay = () => audio.paused ? play() : audio.pause();

function restart() {
  audio.currentTime = 0;
  resetPlaybackTiming('restart');
  $('seek').value = '0'; $('elapsed').textContent = formatTime(0);
  renderLoop.invalidate(); updateState();
}

function seekTo(seconds) {
  audio.currentTime = seconds;
  resetPlaybackTiming('review-jump');
  $('seek').value = String(seconds); $('elapsed').textContent = formatTime(seconds);
  renderLoop.invalidate();
}

function seek() {
  seeking = true;
  audio.currentTime = Number($('seek').value);
  resetPlaybackTiming('seek-input');
  $('elapsed').textContent = formatTime(audio.currentTime);
  renderLoop.invalidate();
}

function setVolume() {
  audio.volume = Number($('volume').value); library.preview.audio.volume = audio.volume * .6;
  $('volume-level').textContent = `${Math.round(audio.volume * 100)}%`;
}

function setResolution() {
  const mode = resolutionMode($('render-resolution').value);
  try { localStorage.setItem('render-resolution', mode); } catch { /* The current session still works. */ }
  renderStats?.mark(`resolution-${mode}`, audio.currentTime, false);
  renderStats?.invalidate();
  highway?.setResolution(mode);
}

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch {
    message('Fullscreen could not start. You can also use your browser’s fullscreen command.', true);
  }
}

function keydown(event) {
  if ($('playback').hidden || document.querySelector('dialog[open]') ||
      event.target.closest('input, select, textarea, [contenteditable]')) return;
  const modified = event.ctrlKey || event.altKey || event.metaKey;
  if (chart && !loading && review.keydown(event)) {
    event.preventDefault();
  } else if (event.code === 'Space' && chart && !loading && !event.target.closest('button, a, summary')) {
    event.preventDefault();
    if (!event.repeat) togglePlay();
  } else if (event.key.toLowerCase() === 'f' && !modified && !event.repeat && document.fullscreenEnabled) {
    event.preventDefault(); toggleFullscreen();
  }
}

// Rendering

function canAnimate() { return !audio.paused && !audio.ended && !audio.seeking && !loading && !buffering; }

// Any transport or visibility change breaks the continuity the smoothed clock
// and the frame statistics assume; start both afresh and redraw.
function resetPlaybackTiming(event) {
  motionClock.reset();
  renderStats?.mark(event, audio.currentTime);
  renderStats?.invalidate();
  lastHudTime = -Infinity;
  renderLoop.invalidate();
}

function drawFrame(now) {
  const before = performance.now();
  const mediaTime = audio.currentTime;
  const running = canAnimate();
  const smoothTime = motionClock.sample(mediaTime, now, before, running, audio.playbackRate,
    Number.isFinite(audio.duration) ? audio.duration : Infinity);
  const visualTime = renderStats?.rawClock ? mediaTime : smoothTime;
  highway.render(visualTime, running ? now : null);
  const cpuMs = performance.now() - before;
  if (highway.resolution !== lastResolution) {
    lastResolution = highway.resolution;
    const canvas = highway.renderer.domElement;
    const scale = Math.round(highway.renderer.getPixelRatio() / highway.deviceRatio * 100);
    resolutionText = `${canvas.width} × ${canvas.height} · ${scale}%${highway.resolution?.limited ? ' · GPU limit' : ''}`;
    $('render-resolution-size').textContent = resolutionText;
  }
  renderStats?.frame(now, before, mediaTime, visualTime, cpuMs, running, audio.playbackRate,
    highway.renderer.info.render.calls, `${resolutionText} · ${highway.resolutionMode}`);
  if (now - lastHudTime >= HUD_INTERVAL_MS) {
    lastHudTime = now;
    if (!seeking) $('seek').value = String(audio.currentTime);
    const elapsed = formatTime(audio.currentTime);
    if ($('elapsed').textContent !== elapsed) $('elapsed').textContent = elapsed;
  }
}

// Wiring

function listen() {
  $('player-library').addEventListener('click', showLibrary);
  for (const id of ['open', 'player-open']) $(id).addEventListener('click', () => $('file').click());
  $('file').addEventListener('change', openFile);
  $('play').addEventListener('click', togglePlay);
  $('restart').addEventListener('click', restart);
  $('seek').addEventListener('input', seek);
  $('seek').addEventListener('change', () => { seeking = false; });
  $('volume').addEventListener('input', setVolume);
  $('render-resolution').addEventListener('change', setResolution);
  $('debug-overlay').addEventListener('change', setDebugOverlay);
  $('fullscreen').hidden = !document.fullscreenEnabled;
  $('fullscreen').addEventListener('click', toggleFullscreen);
  document.addEventListener('fullscreenchange', () => {
    $('fullscreen-label').textContent = document.fullscreenElement ? 'Exit fullscreen' : 'Fullscreen';
    highway?.resize();
  });
  document.addEventListener('keydown', keydown);
  document.addEventListener('visibilitychange', () => {
    resetPlaybackTiming(document.hidden ? 'hidden' : 'visible');
    if (document.hidden) library.stopPreview();
  });
  for (const event of ['focus', 'blur']) window.addEventListener(event, () => renderStats?.mark(event, audio.currentTime, false));

  for (const event of ['play', 'pause', 'ended', 'loadedmetadata']) audio.addEventListener(event, updateState);
  for (const event of ['loadstart', 'waiting', 'playing', 'pause', 'ended', 'seeking', 'seeked', 'ratechange', 'emptied', 'loadedmetadata']) {
    audio.addEventListener(event, () => {
      // Hold the highway still until audio is actually advancing.
      if (['loadstart', 'waiting', 'emptied'].includes(event)) buffering = true;
      if (event === 'playing') buffering = false;
      resetPlaybackTiming(event);
    });
  }
  audio.addEventListener('loadedmetadata', () => {
    $('duration').textContent = formatTime(audio.duration);
    $('seek').max = String(audio.duration);
  });
  audio.addEventListener('error', () => message('The backing audio could not be played. Try another song.', true));
}

audio.volume = Number($('volume').value);
try { $('render-resolution').value = resolutionMode(localStorage.getItem('render-resolution')); } catch { /* Use native if storage is unavailable. */ }
try { $('debug-overlay').checked = localStorage.getItem('debug-overlay') === 'on'; } catch { /* Stay off if storage is unavailable. */ }
listen();
setDebugOverlay();
try {
  updateState();
  await openPreloaded();
} catch (error) {
  message(error.message || 'The 3D player needs a browser with WebGL 2 support.', true);
  updateState();
}
