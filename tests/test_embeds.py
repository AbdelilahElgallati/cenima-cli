"""Embeds: Cinemeta catalogue in, Vidrift embed servers out."""
import re
from unittest.mock import patch

import pytest

from cenima.providers import ProviderProblem
from cenima.providers.embeds import Embeds
from provider_contract import ProviderContract

HOME = 'https://embeds.cenima'

MOVIE = {'id': 'tt0137523', 'imdb_id': 'tt0137523', 'type': 'movie', 'name': 'Fight Club',
         'releaseInfo': '1999', 'imdbRating': '8.8', 'moviedb_id': 550,
         'poster': 'https://images.metahub.space/poster/small/tt0137523/img',
         'description': 'An insomniac office worker.', 'genres': ['Drama'], 'cast': ['Edward Norton']}
SERIES = {'id': 'tt0903747', 'imdb_id': 'tt0903747', 'type': 'series', 'name': 'Breaking Bad',
          'releaseInfo': '2008-2013', 'imdbRating': '9.5', 'moviedb_id': 1399,
          'description': 'A chemistry teacher.', 'genres': ['Crime'],
          'videos': [
              {'season': 1, 'episode': 2, 'name': "Cat's in the Bag...", 'id': 'tt0903747:1:2'},
              {'season': 1, 'episode': 1, 'name': 'Pilot', 'id': 'tt0903747:1:1'},
              {'season': 2, 'episode': 1, 'name': 'Seven Thirty-Seven', 'id': 'tt0903747:2:1'},
              {'season': 0, 'episode': 1, 'name': 'Special', 'id': 'tt0903747:0:1'}]}
METAS = {'movie': MOVIE, 'series': SERIES}
CATALOGUES = {
    'movie': [{'id': 'tt0137523', 'type': 'movie', 'name': 'Fight Club', 'releaseInfo': '1999',
               'poster': 'https://images.metahub.space/poster/small/tt0137523/img'},
              {'id': 'tt0068646', 'type': 'movie', 'name': 'The Godfather', 'releaseInfo': '1972'}],
    'series': [{'id': 'tt0903747', 'type': 'series', 'name': 'Breaking Bad', 'releaseInfo': '2008'},
               {'id': 'tt0773262', 'type': 'series', 'name': 'Dexter', 'releaseInfo': '2006'}],
}


def answer(url, folder, max_age=0, timeout=10):
    if '/meta/movie/' in url:
        return {'meta': METAS['movie']}
    if '/meta/series/' in url:
        return {'meta': METAS['series']}
    if '/catalog/' in url:
        kind = 'series' if '/catalog/series/' in url else 'movie'
        match = re.search(r'/search=([^/?]+)', url)
        if match and 'zzz' in match.group(1):
            return {'metas': []}
        return {'metas': CATALOGUES[kind]}
    return {'metas': []}


@pytest.fixture(autouse=True)
def saved_answers():
    with patch('cenima.providers.embeds.cached_json', side_effect=answer) as asked:
        yield asked


def embeds():
    return Embeds('unused-folder-that-does-not-exist')


class TestEmbeds(ProviderContract):
    kind, film_url, series_url = Embeds, f'{HOME}/movie/tt0137523', f'{HOME}/series/tt0903747'
    query = 'fight club'

    def make(self):
        return embeds()


def test_search_asks_movie_first_then_series(saved_answers):
    found = embeds().search_page('fight club')
    assert [(item['title'], item['type']) for item in found['results']] == [
        ('Fight Club', 'movie'), ('The Godfather', 'movie'),
        ('Breaking Bad', 'series'), ('Dexter', 'series')]
    assert all(Embeds.owns(item['url']) for item in found['results'])
    asked = [call.args[0] for call in saved_answers.call_args_list]
    assert '/catalog/movie/top/search=fight%20club.json?skip=0' in asked[0]
    assert embeds().search_page('fight club', content_type='series')['results'][0]['type'] == 'series'
    assert embeds().search_page('') == {'results': [], 'more': False}


def test_film_details_carry_tmdb_server_and_no_burned_text():
    details = embeds().get_show_details(f'{HOME}/movie/tt0137523')
    assert details['type'] == 'movie' and details['year'] == 1999 and details['rating'] == 8.8
    assert details['servers'] == [{'name': 'Vidrift', 'server_number': 1, 'provider': 'embeds',
                                   'embed_url': 'https://embed.vidrift.net/embed/movie/550'}]
    assert embeds().fetch_episode_servers({'url': f'{HOME}/movie/tt0137523'}) == details['servers']


def test_series_episodes_are_ordered_and_numbered_from_meta():
    source = embeds()
    details = source.get_show_details(f'{HOME}/series/tt0903747')
    assert [season['season_number'] for season in details['seasons']] == [0, 1, 2]
    episodes = source.fetch_season_episodes(details['seasons'][1])
    assert [(item['episode_number'], item['title']) for item in episodes] == [
        ('1', 'Pilot'), ('2', "Cat's in the Bag...")]
    assert source.fetch_episode_servers(episodes[0])[0]['embed_url'] == \
        'https://embed.vidrift.net/embed/tv/1399/1/1'


def test_a_title_without_tmdb_id_has_no_server():
    assert Embeds._servers(None, None, None) == []
    assert Embeds._servers('', 1, 1) == []


def test_category_pages_page_by_skip(saved_answers):
    page = embeds().get_category('movie/top')
    assert [item['title'] for item in page['results']] == ['Fight Club', 'The Godfather']
    assert page['next'] is None  # Fewer than a full page came back.
    page = embeds().get_category('movie/top_imdb?page=2')
    assert '/catalog/movie/top_imdb/skip=20.json' in saved_answers.call_args.args[0]


def test_surprise_never_repeats_known_titles():
    known = []
    while True:
        film = embeds().surprise(known)
        if film is None:
            break
        assert film['url'] not in known
        known.append(film['url'])
    assert len(known) == 2


def test_network_failure_is_a_provider_problem():
    with patch('cenima.providers.embeds.cached_json', side_effect=TimeoutError('curl: (28)')):
        with pytest.raises(ProviderProblem):
            embeds().search_page('fight club')


def test_only_cinemeta_addresses_of_its_own_belong_to_it():
    assert Embeds.owns('https://v3-cinemeta.strem.io/meta/movie/tt0137523.json')
    assert Embeds.owns('https://embeds.cenima/meta/movie/tt0137523')
    assert Embeds.owns(f'{HOME}/series/tt0903747?season=1&episode=2')
    assert not Embeds.owns('https://v3-cinemeta.strem.io/meta/movie/')
    assert not Embeds.owns('https://example.com/movie/tt0137523')
    assert Embeds.accepts_host('v3-cinemeta.strem.io')
    assert re.match(r'https://embeds\.cenima/', embeds().get_show_details(f'{HOME}/movie/tt0137523')['url'])
