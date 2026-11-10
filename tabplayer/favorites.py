"""Match an imported favorites list (a Rocksmith profile or JSON) to catalog songs."""

from __future__ import annotations

import json
import re

from .chart import ImportFailure
from .rocksmith import read_profile

TITLE_FIELDS = ("Title", "title", "SongName", "song")
ARTIST_FIELDS = ("Artist", "artist", "ArtistName")
KEY_FIELDS = ("SongKey", "song_key")


def favorite_records(content: bytes) -> list[tuple[str, str, str]]:
    """The (title, artist, song_key) of every song an uploaded file names."""
    if content[:4] == b"EVAS":
        data = read_profile(content)
    else:
        try:
            data = json.loads(content.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError):
            raise ImportFailure("Choose a Rocksmith profile (*_PRFLDB) or a JSON song list.") from None
    # A profile also holds song lists and other SongKey lists; use only favorites.
    favorites = data.get("FavoritesListRoot") if isinstance(data, dict) else None
    if isinstance(favorites, dict) and isinstance(favorites.get("FavoritesList"), list):
        data = favorites["FavoritesList"]
    records = []
    collect(data, records)
    if not records:
        raise ImportFailure("The JSON export contains no recognizable songs.")
    return records


def collect(value, records: list):
    """Song objects are recognized by their fields. A bare string is only a
    song when it is a list member (a list of SongKeys or titles), never an
    unrelated field value."""
    if isinstance(value, dict):
        title, artist, song_key = (first_text(value, fields) for fields in (TITLE_FIELDS, ARTIST_FIELDS, KEY_FIELDS))
        if title or song_key:
            records.append((title, artist, song_key))
        else:
            for child in value.values():
                collect(child, records)
    elif isinstance(value, list):
        for child in value:
            if not isinstance(child, str):
                collect(child, records)
            elif child.strip():
                records.append((child.strip(), "", child.strip()))


def first_text(song: dict, fields: tuple[str, ...]) -> str:
    value = next((song[field] for field in fields if song.get(field)), "")
    return value.strip() if isinstance(value, str) else ""


def normalized(value: str) -> str:
    return re.sub(r"[^\w]+", " ", value.casefold()).strip()


def asset_key(value: str) -> str:
    """A SongKey as it appears inside an arrangement URN: 'urn:…:BlinFeel_Bass2' → 'blinfeel'."""
    name = re.sub(r"_(bass|lead|rhythm|combo)\d*$", "", value.rsplit(":", 1)[-1], flags=re.I)
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def match_favorites(records: list[tuple[str, str, str]], songs: list[dict]) -> tuple[set[str], int]:
    """Song ids matching the records, and how many records matched nothing.

    Each song is a dict of id, title, artist, song_key and selector.
    """
    by_key, by_asset, by_name, by_title = {}, {}, {}, {}
    for song in songs:
        if song["song_key"]:
            by_key.setdefault(song["song_key"].casefold(), []).append(song["id"])
        if song["selector"]:
            by_asset.setdefault(asset_key(song["selector"]), []).append(song["id"])
        by_name.setdefault((normalized(song["title"]), normalized(song["artist"])), []).append(song["id"])
        by_title.setdefault(normalized(song["title"]), []).append(song["id"])
    matched, unmatched = set(), 0
    for title, artist, song_key in records:
        hits = []
        if song_key:
            hits = by_key.get(song_key.casefold()) or by_asset.get(asset_key(song_key)) or []
        if not hits and title:
            # With an artist, require it to match: titles are shared across
            # artists. Title-only lookups apply without one.
            hits = by_name.get((normalized(title), normalized(artist)), []) if artist else by_title.get(normalized(title), [])
        if hits:
            matched.update(hits)
        else:
            unmatched += 1
    return matched, unmatched
