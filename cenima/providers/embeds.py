"""Embeds: a catalogue from Cinemeta, videos from embed players (Vidrift).

Cinemeta (``v3-cinemeta.strem.io``) needs no key: it searches, and its meta
records carry the IMDb id, the year and rating, and the TMDB id the embed
players use. Series meta lists every episode with its season and number.

Each film or episode is one server: the Vidrift embed page for that TMDB id
(or episode). The shared extractor in ``processor.py`` reads the direct HLS
link from that page, and the existing online subtitle search (which matches
by title and year, then IMDb id) adds soft subtitles of your choice. Nothing
is burned into these pictures.
"""
import random
import re
from urllib.parse import quote, urlsplit

from ..config import CONFIG_DIR
from ..public_data import DAY, cached_json, remove_old
from .base import Provider, ProviderProblem
from . import hosts

SITE = 'https://v3-cinemeta.strem.io'
HOME = 'https://embeds.cenima'
VIDRIFT = 'https://embed.vidrift.net/embed'
SLOW = 30
PAGE_SIZE = 20


def _year(value):
    match = re.search(r'(18|19|20)\d\d', str(value or ''))
    return int(match.group(0)) if match else None


def _rating(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Embeds(Provider):
    id = 'embeds'
    name = 'Embeds'
    about = 'Films and series with no text in the picture; subtitles you choose are added'
    features = frozenset(('categories', 'discover'))
    base_url = HOME
    picture_language = ''
    extra_subtitles = True
    anime = True
    popular, best = 'movie/top', 'movie/top_imdb'
    decades = ()
    categories = (
        ('Popular movies', 'movie/top'),
        ('Best rated movies', 'movie/top_imdb'),
        ('Popular series', 'series/top'),
        ('Best rated series', 'series/top_imdb'),
    )

    def __init__(self, folder=None):
        self.folder = folder or CONFIG_DIR / 'embeds'
        remove_old(self.folder)

    @classmethod
    def owns(cls, url):
        try:
            parts = urlsplit(str(url))
        except ValueError:
            return False
        if not cls.accepts_host(parts.hostname):
            return False
        if re.match(r'/(movie|series)/tt\d+', parts.path):
            return True
        return bool(re.match(r'/meta/(movie|series)/tt\d+', parts.path))

    @classmethod
    def accepts_host(cls, host):
        return (host or '').lower() in ('embeds.cenima', 'v3-cinemeta.strem.io')

    @staticmethod
    def prepare(url, server, base_url=''):
        return hosts.prepare(url, (server or {}).get('embed_url'), base_url)

    # --- Requests ---

    def _json(self, url, max_age=DAY):
        try:
            return cached_json(url, self.folder, max_age, SLOW)
        except Exception as exc:
            raise ProviderProblem('The Embeds catalogue did not answer',
                                  'Wait a moment, then retry.') from exc

    @staticmethod
    def _address(kind, imdb):
        return f'{HOME}/{kind}/{imdb}'

    @staticmethod
    def _kind_of(url):
        match = re.search(r'/(movie|series)/(tt\d+)', str(url or ''))
        return (match.group(1), match.group(2)) if match else (None, None)

    def _catalogue(self, kind, search='', skip=0):
        """(results, more) of one Cinemeta catalogue page."""
        if search:
            # Search and skip cannot share one path segment; searches page
            # with a query string instead (verified against the live API).
            address = f'{SITE}/catalog/{kind}/top/search={quote(search)}.json?skip={skip}'
        else:
            address = f'{SITE}/catalog/{kind}/top/skip={skip}.json'
        metas = self._json(address).get('metas') or []
        results = []
        for meta in metas:
            imdb = str(meta.get('id') or meta.get('imdb_id') or '')
            title = str(meta.get('name') or '').strip()
            if not imdb.startswith('tt') or not title:
                continue
            results.append({'title': title, 'type': 'series' if kind == 'series' else 'movie',
                            'provider': self.id, 'url': self._address(kind, imdb),
                            'metadata': {'year': _year(meta.get('releaseInfo') or meta.get('year')),
                                         'rating': _rating(meta.get('imdbRating')),
                                         'poster': meta.get('poster')}})
        return results, len(metas) >= PAGE_SIZE

    def _meta(self, kind, imdb):
        data = self._json(f'{SITE}/meta/{kind}/{imdb}.json').get('meta') or {}
        return data or None

    @staticmethod
    def _tmdb(meta):
        value = meta.get('moviedb_id')
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    # --- What every provider offers ---

    def search_page(self, query, page=1, content_type=None, quick=False):
        query = ' '.join(str(query or '').split())
        if not query:
            return {'results': [], 'more': False}
        kinds = ('series', 'movie') if content_type == 'series' else ('movie', 'series')
        if content_type == 'movie':
            kinds = ('movie',)
        skip = (max(page, 1) - 1) * PAGE_SIZE
        results, more = [], False
        for kind in kinds:
            found, has_more = self._catalogue(kind, query, skip)
            results.extend(found)
            more = more or has_more
        return {'results': results[:PAGE_SIZE] if page == 1 and len(kinds) > 1 else results,
                'more': more}

    def get_category(self, address):
        shelf, _, page_text = str(address).partition('?page=')
        page = int(page_text) if page_text.isdigit() else 1
        kind = 'series' if shelf.startswith('series') else 'movie'
        extra = '/top_imdb' if 'top_imdb' in shelf else '/top'
        skip = (page - 1) * PAGE_SIZE
        url = f'{SITE}/catalog/{kind}{extra}/skip={skip}.json'
        metas = self._json(url).get('metas') or []
        results = []
        for meta in metas:
            imdb = str(meta.get('id') or meta.get('imdb_id') or '')
            title = str(meta.get('name') or '').strip()
            if not imdb.startswith('tt') or not title:
                continue
            results.append({'title': title, 'type': 'series' if kind == 'series' else 'movie',
                            'provider': self.id, 'url': self._address(kind, imdb),
                            'metadata': {'year': _year(meta.get('releaseInfo') or meta.get('year')),
                                         'rating': _rating(meta.get('imdbRating')),
                                         'poster': meta.get('poster')}})
        more = len(metas) >= PAGE_SIZE
        return {'results': results, 'next': f'{shelf}?page={page + 1}' if more else None}

    def surprise(self, known=()):
        known = set(known or ())
        for address in random.sample(list(self.categories), len(self.categories)):
            films = [film for film in self.get_category(address)['results'] if film['url'] not in known]
            if films:
                return random.choice(films)
        return None

    def get_show_details(self, url):
        kind, imdb = self._kind_of(url)
        if not kind or not imdb:
            return None
        meta = self._meta(kind, imdb)
        if meta is None:
            return None
        tmdb = self._tmdb(meta)
        details = {'title': str(meta.get('name') or imdb), 'url': self._address(kind, imdb),
                   'provider': self.id, 'year': _year(meta.get('releaseInfo') or meta.get('year')),
                   'type': 'series' if kind == 'series' else 'movie',
                   'description': meta.get('description') or '',
                   'rating': _rating(meta.get('imdbRating')),
                   'poster': meta.get('poster') or meta.get('background'),
                   'genres': [str(g) for g in (meta.get('genres') or [])],
                   'cast': [str(c) for c in (meta.get('cast') or [])][:10]}
        if kind == 'movie':
            details['servers'] = self._servers(tmdb, None, None)
            return details
        seasons = {}
        for video in meta.get('videos') or []:
            try:
                season, number = int(video.get('season')), int(video.get('episode'))
            except (TypeError, ValueError):
                continue
            seasons.setdefault(season, {})[number] = video
        details['seasons'] = [
            {'season_number': number, 'display_label': f'Season {number}', 'provider': self.id,
             'url': f'{self._address(kind, imdb)}?season={number}'}
            for number in sorted(seasons)]
        return details

    def fetch_season_episodes(self, season):
        kind, imdb = self._kind_of(season.get('url') or '')
        wanted = season.get('season_number')
        if wanted is None:
            match = re.search(r'[?&]season=(\d+)', str(season.get('url') or ''))
            wanted = int(match.group(1)) if match else None
        if not kind or wanted is None:
            return []
        meta = self._meta(kind, imdb)
        if meta is None:
            return []
        episodes = []
        for video in meta.get('videos') or []:
            try:
                if int(video.get('season')) != int(wanted):
                    continue
                number = int(video.get('episode'))
            except (TypeError, ValueError):
                continue
            episodes.append({'episode_number': str(number), 'display_number': str(number),
                             'title': str(video.get('name') or f'Episode {number}'),
                             'provider': self.id,
                             'url': f'{self._address(kind, imdb)}?season={wanted}&episode={number}'})
        return sorted(episodes, key=lambda item: int(item['episode_number']))

    def fetch_episode_servers(self, item):
        kind, imdb = self._kind_of(item.get('url') or '')
        if not kind or not imdb:
            return []
        meta = self._meta(kind, imdb)
        if meta is None:
            return []
        tmdb = self._tmdb(meta)
        if kind == 'movie':
            return self._servers(tmdb, None, None)
        season = episode = None
        match = re.search(r'[?&]season=(\d+)', str(item.get('url') or ''))
        if match:
            season = int(match.group(1))
        match = re.search(r'[?&]episode=(\d+)', str(item.get('url') or ''))
        if match:
            episode = int(match.group(1))
        if season is None or episode is None:
            return []
        return self._servers(tmdb, season, episode)

    @staticmethod
    def _servers(tmdb, season, episode):
        if not tmdb:
            return []
        if season is None:
            embed = f'{VIDRIFT}/movie/{tmdb}'
        else:
            embed = f'{VIDRIFT}/tv/{tmdb}/{season}/{episode}'
        return [{'name': 'Vidrift', 'server_number': 1, 'provider': 'embeds', 'embed_url': embed}]
