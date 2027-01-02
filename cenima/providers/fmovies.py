"""FMovies: a large English catalogue whose videos carry no burned-in text.

Search uses the site's own full index (``/index.json``, about 36,000 titles),
cached for a day and filtered on this computer, because the site's search
endpoint answers only to its JavaScript. Detail pages are plain HTML:
``#mid`` carries the numeric id and whether the page is a film or a series,
server buttons are ``#srv-<number>`` and episode buttons ``#ep-<number>``.

Playback goes through the site's player host (``plyURL`` on the page, today
netoda.tech). Its shell builds the real embed address from the numeric id,
the server and the episode, so the addresses built here are the same ones
the page itself would open.
"""
import base64
import re
from urllib.parse import quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from curl_cffi import requests

from ..config import CONFIG_DIR
from ..models import canonical_content_url
from ..public_data import DAY, cached_json, remove_old
from .base import Provider, ProviderProblem, StreamURL
from . import hosts

# Working mirrors first; the rest were offered by users and are kept as
# fallbacks even while they are down, the way TopCinema keeps its mirrors.
MIRRORS = ('https://ww5.fmovies.co', 'https://ww4.fmovies.co', 'https://fmovies.ps',
           'https://fmovies.hn', 'https://solarmoviez.to', 'https://netflixmovie.cc',
           'https://ww25.0gomovies.sx')
HOSTS = frozenset((urlsplit(mirror).hostname or '') for mirror in MIRRORS)
ROWS = 40
BROWSER = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
           'Chrome/120.0.0.0 Safari/537.36')
SEASON = re.compile(r'\s*-\s*season\s+(\d+)\s*$', re.I)
SLUG_ID = re.compile(r'-(\d+)$')


def _slug(url):
    return unquote(urlsplit(str(url)).path).strip('/').rsplit('/', 1)[-1]


def _season_of(title, slug):
    """(base title, season number or None) of an index entry."""
    match = SEASON.search(str(title or ''))
    if match:
        return str(title)[:match.start()].strip(), int(match[1])
    match = re.search(r'-season-(\d+)-?\d*$', str(slug or ''), re.I)
    if match:
        base = re.sub(r'-season-\d+-?\d*$', '', str(slug), flags=re.I)
        return base.replace('-', ' ').title(), int(match[1])
    return str(title or ''), None


def _words(text):
    return [word for word in re.findall(r'[a-z0-9]+', str(text or '').lower()) if word]


class FMovies(Provider):
    id = 'fmovies'
    name = 'FMovies'
    about = 'A large catalogue of films and series, with the subtitles you choose'
    features = frozenset(('categories',))
    base_url = MIRRORS[0]
    picture_language = ''
    extra_subtitles = True
    anime = True
    popular = '/top-imdb/'
    categories = (
        ('Popular movies', '/movies/'),
        ('Popular series', '/tv-series/'),
        ('Top IMDb', popular),
        ('Action', '/genre/action/'),
        ('Comedy', '/genre/comedy/'),
        ('Drama', '/genre/drama/'),
        ('Horror', '/genre/horror/'),
        ('Science fiction', '/genre/science-fiction/'),
        ('Animation', '/genre/animation/'),
    )

    def __init__(self, folder=None, mirrors=None, session=None):
        self.folder = folder or CONFIG_DIR / 'fmovies'
        self.mirrors = tuple(mirrors or MIRRORS)
        self.session = session or requests.Session(impersonate='chrome120')
        self._base = None
        remove_old(self.folder)

    @classmethod
    def owns(cls, url):
        try:
            saved = canonical_content_url(str(url))
        except Exception:
            return False
        if saved.startswith(cls.id + ':'):
            return True
        parts = urlsplit(str(url))
        return cls.accepts_host(parts.hostname) and parts.path.startswith('/film/')

    @classmethod
    def accepts_host(cls, host):
        host = (host or '').lower()
        return host in HOSTS or host.endswith('.fmovies.co')

    @staticmethod
    def clean_title(title):
        base, _ = _season_of(title, '')
        return base or str(title or '')

    # --- Requests ---

    def _headers(self):
        return {'User-Agent': BROWSER, 'Accept-Language': 'en-US,en;q=0.9'}

    def _get(self, path, base=None):
        """(final address, text) from the first mirror that answers; None when none does."""
        bases = [base] if base else ([self._base] if self._base else []) + list(self.mirrors)
        for candidate in dict.fromkeys(bases):
            if not candidate:
                continue
            try:
                response = self.session.get(urljoin(candidate.rstrip('/') + '/', path.lstrip('/')),
                                            headers=self._headers(), timeout=20)
            except Exception:
                continue
            if response.status_code == 200 and response.text:
                self._base = candidate
                return urljoin(candidate.rstrip('/') + '/', path.lstrip('/')), response.text
        return None

    def _index(self):
        """The site's whole catalogue index, cached for a day."""
        for mirror in ([self._base] if self._base else []) + list(self.mirrors):
            if not mirror:
                continue
            try:
                data = cached_json(f'{mirror.rstrip("/")}/index.json', self.folder, DAY, 30)
            except Exception:
                continue
            if isinstance(data, list) and data:
                self._base = mirror
                return data
        raise ProviderProblem('FMovies did not answer',
                              'Every FMovies address tried failed. Wait a moment, then retry.')

    def _page(self, url):
        """Parsed detail page of one slug, with its working mirror."""
        slug = _slug(url)
        for mirror in ([self._base] if self._base else []) + list(self.mirrors):
            if not mirror:
                continue
            found = self._get(f'/film/{quote(slug)}/', base=mirror)
            if found:
                address, text = found
                return address, BeautifulSoup(text, 'html.parser')
        raise ProviderProblem('FMovies did not answer',
                              'Every FMovies address tried failed. Wait a moment, then retry.')

    # --- What every provider offers ---

    def search_page(self, query, page=1, content_type=None, quick=False):
        wanted = _words(query)
        if not wanted:
            return {'results': [], 'more': False}
        try:
            entries = self._index()
        except ProviderProblem:
            if quick:
                return {'results': [], 'more': False}
            raise
        needle = ' '.join(wanted)
        scored = []
        for entry in entries:
            title = str(entry.get('title') or entry.get('t') or '')
            slug = str(entry.get('s') or entry.get('link') or '')
            if not title or not slug:
                continue
            words = _words(title)
            if not all(any(word.startswith(w) if quick else word == w for word in words) for w in wanted):
                continue
            score = (0 if ' '.join(words) == needle else 1 if title.lower().startswith(needle) else 2,
                     len(words), title.lower())
            scored.append((score, title, slug))
        scored.sort()
        start = (max(page, 1) - 1) * ROWS
        results = []
        shown_series = set()
        for _, title, slug in scored[start:start + ROWS]:
            base_title, season = _season_of(title, slug)
            kind = 'series' if season is not None else 'movie'
            if kind == 'series':
                # One row per show; its other seasons join it on the title page.
                if base_title.casefold() in shown_series:
                    continue
                shown_series.add(base_title.casefold())
            if content_type and kind != content_type and not (content_type == 'anime' and kind == 'series'):
                continue
            results.append({'title': base_title if season is not None else title, 'type': kind,
                            'provider': self.id, 'url': f'fmovies:/film/{slug}',
                            'metadata': {'year': None}})
        return {'results': results, 'more': start + ROWS < len(scored)}

    def get_category(self, address):
        shelf, _, page_text = str(address).partition('?page=')
        page = int(page_text) if page_text.isdigit() else 1
        path = shelf if shelf.startswith('/') else f'/{shelf}'
        if page > 1:
            path = f'{path.rstrip("/")}/{page}/'
        found = self._get(path)
        if not found:
            raise ProviderProblem('FMovies did not answer',
                                  'Every FMovies address tried failed. Wait a moment, then retry.')
        _, text = found
        soup = BeautifulSoup(text, 'html.parser')
        results, seen = [], set()
        for anchor in soup.find_all('a', href=True):
            href = anchor.get('href') or ''
            if '/film/' not in href:
                continue
            slug = _slug(href)
            if not slug or slug in seen:
                continue
            seen.add(slug)
            title = (anchor.get('title') or anchor.find('img', alt=True).get('alt')
                     if anchor.find('img', alt=True) else anchor.get('title') or '')
            title = ' '.join(str(title or '').split()) or slug.replace('-', ' ').title()
            base_title, season = _season_of(title, slug)
            results.append({'title': base_title if season is not None else title,
                            'type': 'series' if season is not None else 'movie', 'provider': self.id,
                            'url': f'fmovies:/film/{slug}', 'metadata': {'year': None}})
        following = soup.find('link', rel='next')
        more = following is not None and bool(following.get('href'))
        return {'results': results, 'next': f'{shelf}?page={page + 1}' if more else None}

    def get_show_details(self, url):
        address, soup = self._page(url)
        mid = soup.find(id='mid')
        heading = soup.find('h1')
        title = ' '.join(heading.get_text(' ', strip=True).split()) if heading else ''
        if not mid or not title:
            return None
        numeric = mid.get('data-mid') or ''
        mode = (mid.get('data-mode') or '').lower()
        slug = _slug(address)
        base_title, own_season = _season_of(title, slug)
        clean = base_title if own_season is not None else title
        year_match = re.search(r'\b(18|19|20)\d\d\b', soup.get_text(' ', strip=True))
        details = {'title': clean, 'url': f'fmovies:/film/{slug}', 'provider': self.id,
                   'year': int(year_match.group(0)) if year_match else None,
                   'source': address.replace('https://', ''),
                   'description': _meta(soup, 'description') or _meta(soup, 'og:description'),
                   'poster': _meta(soup, 'og:image')}
        if mode != 'serie':
            servers = self._servers(soup, address, numeric, None)
            return {**details, 'type': 'movie', 'servers': servers}
        # Each season has its own page; the cached index names the others.
        seasons = {}
        try:
            entries = self._index()
        except ProviderProblem:
            entries = []
        wanted_base = _words(clean)
        for entry in entries:
            entry_title = str(entry.get('title') or entry.get('t') or '')
            entry_slug = str(entry.get('s') or entry.get('link') or '')
            base, number = _season_of(entry_title, entry_slug)
            if number is not None and _words(base) == wanted_base and entry_slug:
                seasons[number] = entry_slug
        if own_season is not None:
            seasons[own_season] = slug
        if not seasons:
            seasons[own_season or 1] = slug
        return {**details, 'type': 'series', 'seasons': [
            {'season_number': number, 'display_label': f'Season {number}', 'provider': self.id,
             'url': f'fmovies:/film/{seasons[number]}'} for number in sorted(seasons)]}

    def fetch_season_episodes(self, season):
        address, soup = self._page(season['url'])
        episodes = []
        for button in soup.find_all('button', id=re.compile(r'^ep-\d+$')):
            number = button.get('id', '')[3:]
            label = button.get('title') or button.get_text(strip=True) or number
            episodes.append({'episode_number': str(int(number)), 'display_number': str(int(number)),
                             'title': label, 'provider': self.id,
                             'url': f'{address}?ep={number}'})
        return sorted(episodes, key=lambda item: int(item['episode_number']))

    def fetch_episode_servers(self, item):
        address, soup = self._page(item['url'])
        mid = soup.find(id='mid')
        numeric = mid.get('data-mid') if mid else ''
        episode = None
        match = re.search(r'[?&]ep=(\d+)', str(item.get('url') or ''))
        if match:
            episode = match.group(1)
        return self._servers(soup, address, numeric, episode)

    def _servers(self, soup, address, numeric, episode):
        """One server per button, with the embed address the player shell builds."""
        ply = ''
        match = re.search(r'plyURL\s*=\s*"([^"]+)"', str(soup))
        if match:
            try:
                ply = base64.b64decode(match.group(1)).decode('utf-8', 'replace').rstrip('/')
            except Exception:
                ply = ''
        servers = []
        for button in soup.find_all('button', id=re.compile(r'^srv-\d+$')):
            number = button.get('id', '')[4:]
            label = ' '.join(button.get_text(' ', strip=True).split()) or f'Server {number}'
            if ply and numeric:
                if episode is not None:
                    embed = f'{ply}/tv/?mid={numeric}&srv={number}&ep={episode}'
                else:
                    embed = f'{ply}/movie/?mid={numeric}&srv={number}'
            else:
                embed = ''
            servers.append({'name': label, 'server_number': int(number), 'provider': self.id,
                            'embed_url': embed, 'page_url': address})
        return servers

    @staticmethod
    def prepare(url, server, base_url=''):
        return hosts.prepare(url, (server or {}).get('embed_url'), base_url)


def _meta(soup, name):
    tag = soup.find('meta', attrs={'name': name}) or soup.find('meta', attrs={'property': name})
    return tag.get('content') if tag else ''
