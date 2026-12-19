// Keep DOM work independent of the catalog size. Shared with the range tests.
export const ROW_HEIGHT = 80;
export const PAGE_SIZE = 100;

export function visibleRange(scrollTop, height, total, overscan = 4) {
  const start = Math.max(0, Math.floor(Math.max(0, scrollTop) / ROW_HEIGHT) - overscan);
  const end = Math.min(total, Math.ceil((Math.max(0, scrollTop) + height) / ROW_HEIGHT) + overscan);
  return { start: Math.min(start, total), end };
}

// A refresh replaces the page objects while matching rows stay mounted. Row
// handlers must act on the current record, not the one the row was built from.
export function liveSong(current, built) {
  return current?.id === built.id ? current : built;
}

export function formatTime(seconds) {
  const safe = Number.isFinite(seconds) ? Math.max(0, seconds) : 0;
  return `${Math.floor(safe / 60)}:${String(Math.floor(safe % 60)).padStart(2, '0')}`;
}

// When a song's file was made (seconds since 1970), e.g. "19 Dec 2026"; with
// `time`, also the time of day. Unknown until the library has checked the file.
export function formatCreated(seconds, { time = false, locale } = {}) {
  if (!Number.isFinite(seconds)) return '—';
  return new Date(seconds * 1000).toLocaleString(locale, { day: 'numeric', month: 'short', year: 'numeric',
    ...(time ? { hour: '2-digit', minute: '2-digit' } : {}) });
}
