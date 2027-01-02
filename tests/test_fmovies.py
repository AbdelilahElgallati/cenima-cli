"""FMovies: cached index search, detail pages, and player embed addresses."""
from unittest.mock import Mock, patch

import pytest

from cenima.models import canonical_content_url
from cenima.providers import ProviderProblem
from cenima.providers.fmovies import FMovies, _season_of
from provider_contract import ProviderContract

SITE = 'https://ww5.fmovies.co'
INDEX = [
    {'link': 'fight-club-4727', 's': 'fight-club-4727', 't': 'Fight Club', 'title': 'Fight Club'},
    {'link': 'female-fight-club-20113', 's': 'female-fight-club-20113', 't': 'Female Fight Squad',
     'title': 'Female Fight Squad'},
    {'link': 'good-bones-season-1-11359', 's': 'good-bones-season-1-11359',
     't': 'Good Bones - Season 1', 'title': 'Good Bones - Season 1'},
    {'link': 'good-bones-season-2-11888', 's': 'good-bones-season-2-11888',
     't': 'Good Bones - Season 2', 'title': 'Good Bones - Season 2'},
]
FILM_PAGE = '''<html><head>
<meta property="og:image" content="https://img.cdno.my.id/cover/w_1280/h_720/fight-club-4727.jpg">
<meta name="description" content="An insomniac office worker.">
</head><body>
<h1 class="card-title fs-4">Fight Club</h1>
<div class=col-12 id=mid data-mid=4727 data-mode=movie></div>
<button id=srv-1 class="btn btn-dark server" type=button>Server 1</button>
<button id=srv-2 class="btn btn-dark server" type=button>Server 2</button>
<button id=srv-5 class="btn btn-dark server" type=button>Server 3</button>
<script>const plyURL="aHR0cHM6Ly9uZXRvZGEudGVjaA==",items=36193;</script>
</body></html>'''
SERIES_PAGE = '''<html><body>
<h1>Good Bones - Season 1</h1>
<div id=mid data-mid=11359 data-mode=serie></div>
<button id=srv-1 class="btn btn-dark server" type=button>Server 1</button>
<button id=ep-2 type=button class="btn btn-dark m-1 ms-0 episode" title="Episode 2">02</button>
<button id=ep-1 type=button class="btn btn-dark m-1 ms-0 episode" title="Episode 1">01</button>
<script>const plyURL="aHR0cHM6Ly9uZXRvZGEudGVjaA==";</script>
</body></html>'''
CATEGORY_PAGE = '''<html><head><link rel=next href=https://ww5.fmovies.co/movies/2/></head><body>
<div class=col><a href=https://ww5.fmovies.co/film/fight-club-4727/ class="rounded poster">
<img alt="Fight Club" src="x"></a></div>
<div class=col><a href=https://ww5.fmovies.co/film/good-bones-season-1-11359/ class="rounded poster">
<img alt="Good Bones - Season 1" src="x"></a></div>
</body></html>'''
PAGES = {'fight-club-4727': FILM_PAGE, 'good-bones-season-1-11359': SERIES_PAGE,
         'good-bones-season-2-11888': SERIES_PAGE.replace('Season 1', 'Season 2')}


def fake_get(url, headers=None, timeout=None):
    slug = url.rstrip('/').rsplit('/', 1)[-1]
    if '/movies/' in url:
        return Mock(status_code=200, text=CATEGORY_PAGE, url=url)
    text = PAGES.get(slug)
    if text is None:
        return Mock(status_code=404, text='', url=url)
    return Mock(status_code=200, text=text, url=url)


@pytest.fixture(autouse=True)
def saved_pages():
    session = Mock()
    session.get = Mock(side_effect=fake_get)
    with patch('cenima.providers.fmovies.cached_json', return_value=INDEX) as asked, \
            patch('cenima.providers.fmovies.requests.Session', return_value=session):
        yield asked


def fmovies():
    return FMovies(folder='unused-folder-that-does-not-exist')


class TestFMovies(ProviderContract):
    kind, film_url, series_url = FMovies, 'fmovies:/film/fight-club-4727', 'fmovies:/film/good-bones-season-1-11359'
    query = 'fight club'

    def make(self):
        return fmovies()


def test_search_filters_the_cached_index_on_this_computer():
    found = fmovies().search_page('fight club')
    assert [(item['title'], item['type']) for item in found['results']] == [('Fight Club', 'movie')]
    assert found['results'][0]['url'] == 'fmovies:/film/fight-club-4727'
    assert fmovies().search_page('zzz')['results'] == []
    series = fmovies().search_page('good bones', content_type='series')['results']
    assert [item['title'] for item in series] == ['Good Bones']
    assert all(item['type'] == 'series' for item in series)


def test_season_comes_from_title_or_slug():
    assert _season_of('Good Bones - Season 2', 'good-bones-season-2-9') == ('Good Bones', 2)
    assert _season_of('Fight Club', 'fight-club-4727') == ('Fight Club', None)
    assert _season_of('', 'some-show-season-3-99') == ('Some Show', 3)


def test_film_servers_use_the_player_addresses_the_page_builds():
    details = fmovies().get_show_details('fmovies:/film/fight-club-4727')
    assert details['title'] == 'Fight Club' and details['type'] == 'movie'
    assert details['poster'].endswith('fight-club-4727.jpg')
    assert [(s['name'], s['server_number'], s['embed_url']) for s in details['servers']] == [
        ('Server 1', 1, 'https://netoda.tech/movie/?mid=4727&srv=1'),
        ('Server 2', 2, 'https://netoda.tech/movie/?mid=4727&srv=2'),
        ('Server 3', 5, 'https://netoda.tech/movie/?mid=4727&srv=5')]


def test_series_seasons_are_grouped_from_the_index():
    details = fmovies().get_show_details('fmovies:/film/good-bones-season-1-11359')
    assert details['title'] == 'Good Bones' and details['type'] == 'series'
    assert [(s['season_number'], s['url']) for s in details['seasons']] == [
        (1, 'fmovies:/film/good-bones-season-1-11359'), (2, 'fmovies:/film/good-bones-season-2-11888')]
    episodes = fmovies().fetch_season_episodes(details['seasons'][0])
    assert [item['episode_number'] for item in episodes] == ['1', '2']
    servers = fmovies().fetch_episode_servers(episodes[1])
    assert servers[0]['embed_url'] == 'https://netoda.tech/tv/?mid=11359&srv=1&ep=2'


def test_category_cards_and_next_page():
    page = fmovies().get_category('/movies/')
    assert [(item['title'], item['type']) for item in page['results']] == [
        ('Fight Club', 'movie'), ('Good Bones', 'series')]
    assert page['next'] == '/movies/?page=2'


def test_mirrors_share_one_identity():
    assert canonical_content_url('https://ww4.fmovies.co/film/fight-club-4727/') == \
        canonical_content_url('https://fmovies.ps/film/fight-club-4727/')
    assert canonical_content_url('fmovies:/film/fight-club-4727') == 'fmovies:/film/fight-club-4727'
    assert FMovies.owns('https://ww5.fmovies.co/film/fight-club-4727/')
    assert FMovies.owns('fmovies:/film/fight-club-4727')
    assert not FMovies.owns('https://ww5.fmovies.co/movies/')
    assert FMovies.accepts_host('ww5.fmovies.co') and FMovies.accepts_host('fmovies.ps')


def test_no_mirror_answering_is_a_provider_problem():
    with patch('cenima.providers.fmovies.cached_json', side_effect=ConnectionError('down')):
        source = fmovies()
        source.session.get = Mock(side_effect=ConnectionError('down'))
        with pytest.raises(ProviderProblem):
            source.search_page('fight club')
