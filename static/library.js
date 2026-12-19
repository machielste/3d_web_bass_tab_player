import { api, upload } from './api.js';
import { $, node, fileName } from './dom.js';
import { Overhaul } from './overhaul.js';
import { SongFolders } from './song-folders.js';
import { SongPreview } from './song-preview.js';
import { NewSong } from './transcribe.js';
import { cover, createRow, updateRow } from './song-row.js';
import { visibleRange, liveSong, ROW_HEIGHT, PAGE_SIZE, formatCreated, formatTime } from './virtual-list.js';

const SEARCH_DELAY_MS = 120;
const MAX_CACHED_PAGES = 8;
const VISIBLE_POLL_MS = 1500, HIDDEN_POLL_MS = 10000;
const SCAN_REFRESH_MS = 10000;
const NAVIGATION_KEYS = ['ArrowUp', 'ArrowDown', 'Home', 'End', 'PageDown', 'PageUp'];
const SORT_NAMES = { title: 'song title', artist: 'artist', tuning: 'tuning', year: 'release year', duration: 'length', created: 'creation date' };
// Columns whose first click puts the newest songs at the top.
const NEWEST_FIRST = new Set(['created']);

// A song you edited still plays from your own copy when its file is out of reach.
const playable = song => Boolean(song?.available || song?.personal);

// The remembered column sort, e.g. "year:desc".
function savedSort() {
  let saved = '';
  try { saved = localStorage.getItem('library-sort') || ''; } catch { /* Use the default order. */ }
  const [key, direction] = saved.split(':');
  return key in SORT_NAMES ? { key, descending: direction === 'desc' } : { key: 'title', descending: false };
}

// The library view: a virtual list over a server-side snapshot of the search
// results, the selected-song panel, and the status of the folder scan.
export class SongLibrary {
  constructor(onPlay) {
    this.onPlay = onPlay;
    this.pages = new Map(); this.pending = new Map();
    this.generation = 0; this.total = 0; this.snapshot = '';
    this.selected = null; this.selectedIndex = -1; this.visible = true;
    this.sort = savedSort();
    this.preview = new SongPreview({
      audio: $('preview-audio'), isVisible: () => this.visible, status: text => this.previewMessage(text)
    });
    this.folders = new SongFolders({
      onAdded: () => this.pollStatus(),
      onRemoved: async () => { this.clearSelection(); await this.refresh(); this.pollStatus(); },
      onError: message => this.notice(message, true)
    });
    this.overhaul = new Overhaul({ play: (song, seconds) => { this.stopPreview(); this.onPlay(song, seconds); } });
    this.overhaul.findSong = id => [...this.pages.values()].flat().find(song => song?.id === id);
    this.newSong = new NewSong({ overhaul: this.overhaul, play: song => { this.stopPreview(); this.onPlay(song); } });
    this.listen();
    this.refresh(); this.pollStatus();
  }

  listen() {
    const list = $('song-list');
    list.addEventListener('scroll', () => this.scheduleRender(), { passive: true });
    new ResizeObserver(() => this.scheduleRender()).observe(list);
    list.addEventListener('keydown', event => this.keydown(event));
    $('library-search').addEventListener('input', () => {
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => this.refresh(), SEARCH_DELAY_MS);
    });
    for (const id of ['library-format', 'library-favorites']) $(id).addEventListener('change', () => this.refresh());
    for (const button of $('catalog-columns').querySelectorAll('.sort-button')) {
      button.addEventListener('click', () => this.sortBy(button.dataset.sort));
    }
    this.showSort();
    $('import-favorites').addEventListener('click', () => $('favorites-file').click());
    $('favorites-file').addEventListener('change', () => this.importFavorites());
    $('refresh-library').addEventListener('click', () => this.refresh(true));
    $('preview-enabled').checked = this.preview.enabled;
    $('preview-enabled').addEventListener('change', () => {
      this.preview.setEnabled($('preview-enabled').checked);
      this.stopPreview();
      if (this.preview.enabled && this.selected) this.preview.play(this.selected);
      else this.previewMessage('Previews off');
    });
    $('preview-replay').addEventListener('click', () => {
      this.stopPreview();
      if (this.selected) this.preview.play(this.selected, this.preview.selection, true);
    });
    $('play-selected').addEventListener('click', () => this.playSelected());
    $('overhaul-selected').addEventListener('click', () => { if (playable(this.selected)) { this.stopPreview(); this.overhaul.open(this.selected); } });
  }

  // A column header click: a new column sorts ascending (creation dates newest
  // first), the same one reverses.
  sortBy(key) {
    this.sort = { key, descending: this.sort.key === key ? !this.sort.descending : NEWEST_FIRST.has(key) };
    try { localStorage.setItem('library-sort', `${key}:${this.sort.descending ? 'desc' : 'asc'}`); } catch { /* The current session still works. */ }
    this.showSort();
    this.refresh();
  }

  showSort() {
    for (const button of $('catalog-columns').querySelectorAll('.sort-button')) {
      const active = button.dataset.sort === this.sort.key;
      button.classList.toggle('active', active);
      button.classList.toggle('descending', active && this.sort.descending);
      button.setAttribute('aria-pressed', String(active));
      const name = SORT_NAMES[button.dataset.sort];
      button.title = active ? `Sorted by ${name}, ${this.sort.descending ? 'descending' : 'ascending'}. Click to reverse.` : `Sort by ${name}`;
    }
  }

  notice(text = '', error = false) {
    $('library-message').textContent = text;
    $('library-message').classList.toggle('error', error);
  }

  previewMessage(text) { $('preview-status').textContent = text; }

  setVisible(visible) {
    this.visible = visible;
    if (!visible) this.stopPreview();
    else { this.scheduleRender(); this.pollStatus(); }
  }

  stopPreview() {
    this.preview.stop();
    if (this.selected) this.previewMessage('Preview paused');
  }

  // Selection

  select(song, index, user = true) {
    if (!song) return;
    this.stopPreview();
    this.selected = song; this.selectedIndex = index;
    this.showDetail(song);
    this.scheduleRender();
    if (user) this.preview.playSoon(song);
  }

  clearSelection() {
    this.stopPreview(); this.selected = null;
    $('song-detail').hidden = true; $('no-selection').hidden = false;
  }

  showDetail(song) {
    $('selected-cover').replaceChildren(cover(song, 'detail-cover'));
    $('selected-title').textContent = song.title;
    $('selected-artist').textContent = song.artist || 'Unknown artist';
    $('selected-album').textContent = song.album || '—';
    $('selected-year').textContent = song.year || '—';
    $('selected-duration').textContent = formatTime(song.duration);
    $('selected-format').textContent = (song.format || '—') + (song.personal ? ' · your copy' : '');
    $('selected-created').textContent = formatCreated(song.created, { time: true });
    $('selected-tuning').replaceChildren(...song.tuning.map(name => node('span', 'tuning-note', name)));
    $('selected-file').textContent = fileName(song.path);
    $('selected-file').title = song.path || '';
    $('song-detail').hidden = false; $('no-selection').hidden = true;
    $('play-selected').disabled = $('overhaul-selected').disabled = !playable(song);
    $('preview-replay').disabled = !playable(song);
    this.previewMessage(!playable(song) ? 'File unavailable. Check its folder.' : this.preview.enabled ? 'Preview ready' : 'Previews off');
  }

  async playSelected() {
    if (!playable(this.selected)) return;
    this.stopPreview();
    await this.onPlay(this.selected);
  }

  async keydown(event) {
    if (event.key === 'Enter') { event.preventDefault(); this.playSelected(); return; }
    if (!NAVIGATION_KEYS.includes(event.key) || !this.total) return;
    event.preventDefault();
    const list = $('song-list');
    const jump = Math.max(1, Math.floor(list.clientHeight / ROW_HEIGHT));
    let index = Math.max(0, this.selectedIndex);
    if (event.key === 'Home') index = 0;
    else if (event.key === 'End') index = this.total - 1;
    else index += ({ ArrowUp: -1, ArrowDown: 1, PageUp: -jump, PageDown: jump })[event.key];
    index = Math.max(0, Math.min(this.total - 1, index));
    if (index * ROW_HEIGHT < list.scrollTop) list.scrollTop = index * ROW_HEIGHT;
    else if ((index + 1) * ROW_HEIGHT > list.scrollTop + list.clientHeight) list.scrollTop = (index + 1) * ROW_HEIGHT - list.clientHeight;
    await this.fetchPage(Math.floor(index / PAGE_SIZE));
    this.select(this.item(index), index);
  }

  // Favorites

  async toggleFavorite(song) {
    try {
      const result = await api('favorites', { id: song.id, favorite: !song.favorite });
      song.favorite = result.favorite;
      if (this.selected?.id === song.id) this.selected.favorite = song.favorite;
      // Only a favorites-only view changes its rows; elsewhere the heart is enough.
      if ($('library-favorites').checked) { await this.refresh(true); return; }
      // Nothing else changed meanwhile, so this view is still up to date.
      if (result.revision === this.revision + 1) this.revision = result.revision;
      this.scheduleRender();
    } catch (error) { this.notice(error.message, true); }
  }

  async importFavorites() {
    const input = $('favorites-file'), file = input.files[0];
    if (!file) return;
    try {
      const result = await upload('/api/library/favorites/import', file, 'The favorites could not be imported.');
      this.notice(`Imported ${result.matched} favorites; ${result.unmatched} songs did not match the library.`);
      await this.refresh(true);
    } catch (error) { this.notice(error.message, true); }
    finally { input.value = ''; }
  }

  // Results

  // Run the search again. `preserve` keeps the scroll position and selection
  // (a background update); otherwise this is a new view starting at the top.
  async refresh(preserve = false) {
    const list = $('song-list');
    const position = list.scrollTop, remainder = position % ROW_HEIGHT;
    const anchor = preserve ? this.item(Math.floor(position / ROW_HEIGHT))?.id || '' : '';
    if (!preserve) this.clearSelection();
    const generation = ++this.generation;
    this.refreshing = true;
    if (!preserve) this.notice('Loading library…');
    try {
      const params = new URLSearchParams({
        q: $('library-search').value, sort: this.sort.key, dir: this.sort.descending ? 'desc' : 'asc', format: $('library-format').value,
        favorites: $('library-favorites').checked ? '1' : '', anchor, selected: this.selected?.id || ''
      });
      const result = await api(`songs?${params}`);
      if (generation !== this.generation) return;
      this.pages.clear(); this.pending.clear();
      this.pageError = false; this.refreshing = false;
      this.snapshot = result.snapshot; this.total = result.total; this.revision = result.revision;
      this.selectedIndex = result.selected_index;
      this.pages.set(0, result.items);
      $('catalog-spacer').style.height = `${this.total * ROW_HEIGHT}px`;
      // Without a known top row (still loading, or removed) a preserving refresh stays put.
      list.scrollTop = result.anchor_index >= 0 ? result.anchor_index * ROW_HEIGHT + remainder : preserve ? position : 0;
      $('result-count').textContent = `${this.total.toLocaleString()} ${this.total === 1 ? 'song' : 'songs'}`;
      $('library-empty').hidden = this.total > 0;
      this.notice();
      this.reconcileSelection(result);
      this.render();
    } catch (error) {
      if (generation === this.generation) { this.refreshing = false; this.notice(error.message, true); }
    }
  }

  // Keep the selection in step with fresh results: drop it if the song left
  // the list, update its details if they changed, and default to the first song.
  reconcileSelection(result) {
    if (this.selected && result.selected_index < 0) this.clearSelection();
    if (this.selected && result.selected_item && JSON.stringify(this.selected) !== JSON.stringify(result.selected_item)) {
      this.select(result.selected_item, result.selected_index, false);
    }
    if (!this.selected && result.items.length) this.select(result.items[0], 0, false);
  }

  item(index) { return this.pages.get(Math.floor(index / PAGE_SIZE))?.[index % PAGE_SIZE]; }

  async fetchPage(page) {
    if (this.pending.has(page)) return this.pending.get(page);
    if (this.refreshing || this.pageError || !this.snapshot || this.pages.has(page)) return;
    const generation = this.generation;
    const work = (async () => {
      try {
        const result = await api(`songs?${new URLSearchParams({ snapshot: this.snapshot, offset: page * PAGE_SIZE })}`);
        if (generation !== this.generation) return;
        this.pages.set(page, result.items);
        this.evictPages(page);
        this.scheduleRender();
      } catch (error) {
        if (generation === this.generation) { this.pageError = true; this.notice(`${error.message} Use Refresh list to retry.`, true); }
      } finally {
        if (generation === this.generation) { this.pending.delete(page); this.scheduleRender(); }
      }
    })();
    this.pending.set(page, work);
    return work;
  }

  // Keep the page just loaded and its neighbours; drop others beyond the cache size.
  evictPages(page) {
    while (this.pages.size > MAX_CACHED_PAGES) {
      const candidate = [...this.pages.keys()].find(p => p !== page && Math.abs(p - page) > 1);
      if (candidate === undefined) break;
      this.pages.delete(candidate);
    }
  }

  // Rendering

  scheduleRender() {
    if (this.renderQueued) return;
    this.renderQueued = true;
    requestAnimationFrame(() => { this.renderQueued = false; if (this.visible) this.render(); });
  }

  render() {
    const list = $('song-list'), container = $('catalog-rows');
    const { start, end } = visibleRange(list.scrollTop, list.clientHeight, this.total);
    container.style.transform = `translateY(${start * ROW_HEIGHT}px)`;
    const mounted = new Map([...container.children].map(child => [child.dataset.index, child]));
    const rows = [];
    for (let index = start; index < end; index++) {
      const song = this.item(index);
      let row = mounted.get(String(index));
      if (!row || row.dataset.song !== song?.id) row = this.createRow(song, index);
      updateRow(row, song, !!song && song.id === this.selected?.id);
      rows.push(row);
    }
    // Reuse covers and rows during scrolling; avoid re-requesting decoded images.
    container.replaceChildren(...rows);
    if (this.selectedIndex >= start && this.selectedIndex < end) list.setAttribute('aria-activedescendant', `song-row-${this.selectedIndex}`);
    else list.removeAttribute('aria-activedescendant');
    const wanted = new Set();
    for (let i = start; i < end; i++) wanted.add(Math.floor(i / PAGE_SIZE));
    // Two visible pages at most for a normal viewport; scrolling never queues
    // the pages between the old and new scroll positions.
    for (const page of wanted) if (this.pending.size < 2) this.fetchPage(page);
  }

  createRow(song, index) {
    // A refresh replaces the page objects while this row stays mounted.
    const live = () => liveSong(this.item(index), song);
    return createRow(song, index, {
      onSelect: () => { $('song-list').focus({ preventScroll: true }); this.select(live(), index); },
      onPlay: () => { this.select(live(), index); this.playSelected(); },
      onFavorite: () => this.toggleFavorite(live())
    });
  }

  // Scan status

  async pollStatus() {
    clearTimeout(this.statusTimer);
    if (this.polling) return;
    this.polling = true;
    try {
      const status = await api('status');
      $('scan-status').textContent = status.error ? `Folder check failed: ${status.error}`
        : status.scanning ? `Checking folders · ${status.checked.toLocaleString()} files · ${status.indexed.toLocaleString()} updated`
        : `${status.total.toLocaleString()} songs in your library`;
      this.folders.update(status);
      if (this.resultsChanged(status)) {
        if (this.visible) { await this.refresh(true); this.lastCatalogRefresh = Date.now(); }
        else this.needsRefresh = true;
      }
      if (this.visible && this.needsRefresh) { this.needsRefresh = false; await this.refresh(true); }
    } catch (error) { if (this.visible) this.notice(error.message, true); }
    this.polling = false;
    this.statusTimer = setTimeout(() => this.pollStatus(), this.visible ? VISIBLE_POLL_MS : HIDDEN_POLL_MS);
  }

  // Whether the list is older than the catalog and should be reloaded now.
  // While a scan runs, new songs appear at most every few seconds.
  resultsChanged(status) {
    if (this.refreshing || status.revision === this.revision) return false;
    if (!status.scanning || !this.total) return true;
    return Date.now() - (this.lastCatalogRefresh || 0) > SCAN_REFRESH_MS;
  }
}
