import { node } from './dom.js';
import { formatCreated, formatTime } from './virtual-list.js';

export function cover(song, className) {
  const element = node('div', `cover ${className}`);
  element.setAttribute('aria-hidden', 'true');
  element.append(node('span', 'cover-symbol', '≋'));
  if (song.art_url) {
    const img = document.createElement('img');
    img.alt = ''; img.src = song.art_url; img.decoding = 'async';
    img.addEventListener('error', () => img.remove(), { once: true });
    element.append(img);
  }
  return element;
}

// A catalog row, or a skeleton while its page is loading (no song yet).
// Handlers: onSelect(), onPlay(), onFavorite().
export function createRow(song, index, handlers) {
  const row = node('div', `song-row${song ? '' : ' row-loading'}`);
  row.dataset.index = index;
  row.setAttribute('role', 'option');
  row.id = `song-row-${index}`;
  if (!song) {
    row.append(node('div', 'row-skeleton'));
    return row;
  }
  row.dataset.song = song.id;
  const info = node('div', 'row-info');
  info.append(node('span', 'row-title', song.title),
    node('span', 'row-artist', [song.artist || 'Unknown artist', song.album].filter(Boolean).join(' · ')));
  const favorite = node('button', 'favorite-button');
  favorite.type = 'button';
  favorite.addEventListener('click', event => { event.stopPropagation(); handlers.onFavorite(); });
  const created = node('span', 'row-created', formatCreated(song.created));
  created.title = formatCreated(song.created, { time: true });
  row.append(cover(song, 'row-cover'), info, node('span', 'row-tuning', song.tuning.join(' ')),
    node('span', 'row-year', song.year ? String(song.year) : '—'),
    node('span', 'row-duration', formatTime(song.duration)), created, favorite);
  row.classList.toggle('unavailable', !(song.available || song.personal));
  row.addEventListener('click', handlers.onSelect);
  row.addEventListener('dblclick', handlers.onPlay);
  return row;
}

// The parts of a mounted row that change without the song changing.
export function updateRow(row, song, selected) {
  const favorite = row.querySelector('.favorite-button');
  if (favorite) {
    favorite.classList.toggle('is-favorite', !!song.favorite);
    favorite.textContent = song.favorite ? '♥' : '♡';
    favorite.title = song.favorite ? 'Remove from favorites' : 'Add to favorites';
    favorite.setAttribute('aria-label', favorite.title);
    favorite.setAttribute('aria-pressed', String(!!song.favorite));
  }
  row.classList.toggle('selected', selected);
  row.setAttribute('aria-selected', String(selected));
}
