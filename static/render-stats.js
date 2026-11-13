import { FrameDiagnostics } from './frame-diagnostics.js';

const REFRESH_MS = 1000;

// The on-stage timing overlay for investigating frame pacing, shown while
// "Show performance debug overlay" is ticked in the library.
export class RenderStats {
  constructor() {
    this.rawClock = false;
    this.trace = new FrameDiagnostics();
    this.root = document.createElement('div');
    this.element = document.createElement('pre');
    this.toggle = document.createElement('input');
    this.since = 0;
  }

  // Hiding also returns to the smoothed clock, so the raw clock can never stay
  // on without its checkbox being visible.
  setVisible(visible) {
    this.root.hidden = !visible;
    if (!visible) { this.rawClock = false; this.toggle.checked = false; }
    this.reset();
  }

  // `reportContext()` describes the session for a saved report; `onClockChange()`
  // runs after the raw/smooth clock toggle changes. Installing twice is harmless.
  install(stage, { reportContext, onClockChange }) {
    if (this.root.isConnected) return;
    this.trace.observeBrowser();
    this.root.className = 'render-stats';
    this.root.setAttribute('aria-label', 'Rendering performance');
    const controls = document.createElement('div'); controls.className = 'render-stats-controls';
    const label = document.createElement('label'), toggle = this.toggle;
    toggle.type = 'checkbox'; toggle.checked = this.rawClock;
    label.append(toggle, document.createTextNode('Raw audio clock'));
    toggle.addEventListener('change', () => { this.rawClock = toggle.checked; onClockChange(); });
    const save = document.createElement('button'); save.type = 'button'; save.textContent = 'Save timing report';
    save.addEventListener('click', () => this.save(reportContext()));
    controls.append(label, save);
    const reference = document.createElement('div'); reference.className = 'render-reference';
    reference.title = 'CSS timing reference: compare this moving dot with highway motion.';
    reference.setAttribute('aria-label', 'CSS timing reference');
    reference.append(document.createElement('i'));
    this.root.append(this.element, controls, reference);
    stage.append(this.root);
  }

  save(context) {
    const report = this.trace.report(performance.now(), { clock: this.rawClock ? 'raw' : 'smooth', ...context });
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
    const link = document.createElement('a'); link.href = url; link.download = 'tab-player-timing.json'; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  reset() { this.trace.reset(); }

  // Note a transport or display event. A discontinuity also restarts interval
  // measurement, so a seek is not reported as one very long frame.
  mark(name, media, discontinuity = true) {
    this.trace.mark(name, performance.now(), media, discontinuity);
  }

  // Redraw the text on the next frame instead of waiting for the next interval.
  invalidate() { this.since = -Infinity; }

  frame(now, before, mediaTime, visualTime, cpuMs, running, rate, drawCalls, footer) {
    if (running) this.trace.record(now, before, mediaTime, visualTime, cpuMs, drawCalls, rate);
    else this.trace.previous = null;
    if (now - this.since < REFRESH_MS && running) return;
    const summary = this.trace.summary(before);
    this.element.textContent = [
      `${summary.callbackHz.toFixed(0)} callbacks/s · raw motion ${summary.rawMotionHz.toFixed(0)}/s · ${this.rawClock ? 'RAW' : 'SMOOTH'} clock`,
      `Frame p95 ${summary.frameMs.p95.toFixed(1)} · p99 ${summary.frameMs.p99.toFixed(1)} · max ${summary.frameMs.max.toFixed(1)} ms`,
      `${summary.lateFrames} late (>${summary.lateThresholdMs.toFixed(1)} ms) · ${summary.repeatedMedia} repeated media samples`,
      `Clock step error p95 ${summary.mediaStepErrorMs.p95.toFixed(2)} ms · dispatch lag p95 ${summary.callbackLagMs.p95.toFixed(1)} ms`,
      `Visual step error p95 ${summary.visualStepErrorMs.p95.toFixed(2)} ms · media offset ${((visualTime - mediaTime) * 1000).toFixed(1)} ms`,
      `CPU p95 ${summary.cpuMs.p95.toFixed(2)} ms · ${drawCalls} draw calls`,
      `Main thread: ${summary.longTasks} long tasks · ${summary.longFrames} long frames (2 s)`,
      footer
    ].join('\n');
    this.since = now;
  }
}
