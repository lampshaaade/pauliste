import httpx
import pytest
import respx

from pauliste.genres import ITUNES, MUSICBRAINZ, Genres, best, slug_of

ALL = {"trip-hop", "hip-hop", "house", "rock", "garage", "drum-and-bass", "dub", "reggae", "soul", "punk", "jazz", "pop"}


@pytest.mark.parametrize("genre, slug", [
    ("trip hop", "trip-hop"), ("Hip-Hop/Rap", "hip-hop"), ("jazz rap", "hip-hop"), ("garage rock", "rock"), ("uk garage", "garage"),
    ("french house", "house"), ("drum and bass", "drum-and-bass"), ("Jungle/Drum'n'bass", "drum-and-bass"), ("dubstep", "dubstep"),
    ("dub techno", "techno"), ("R&B/Soul", "soul"), ("post-punk", "punk"), ("blues rock", "rock"), ("synth-pop", "pop"),
    ("electronic", None), ("Dance", None), ("french", None), ("trapeze", None),
])
def test_genre_to_category(genre, slug):
    assert slug_of(genre) == slug


def test_most_votes_among_what_the_site_has():
    tags = [("electronic", 20), ("house", 9), ("french house", 4), ("disco", 11)]
    assert best(tags, ALL) == "house" and best(tags, {"disco"}) == "disco"
    assert best(tags, {"jazz"}) is None and best([("house", 0)], ALL) is None


@pytest.fixture
async def finder():
    waits = []

    async def sleep(s):
        waits.append(s)
    with respx.mock(assert_all_called=False) as net:
        async with httpx.AsyncClient() as http:
            yield Genres(http, sleep), net


def artist(name, *tags):
    return {"name": name, "tags": [{"name": t, "count": n} for t, n in tags]}


async def test_busy_database_is_asked_again_and_artists_are_remembered(finder):
    genres, net = finder
    mb = net.get(MUSICBRAINZ).mock(side_effect=[httpx.Response(503), httpx.Response(200, json={"artists": [
        artist("Culture", ("rock", 1)), artist("Culture Club", ("pop", 50)), artist("CULTURE", ("reggae", 7))]})])
    assert await genres.find("Culture", "I Tried", ALL) == "reggae"  # the best known of that name
    assert await genres.find("culture", "Two Sevens Clash", ALL) == "reggae"
    assert mb.call_count == 2


async def test_first_of_several_artists_then_itunes(finder):
    genres, net = finder
    net.get(MUSICBRAINZ).mock(side_effect=lambda r: httpx.Response(200, json={
        "artists": [artist("Max Romeo", ("roots reggae", 4))] if '"Max Romeo"' in r.url.params["query"] else []}))
    net.get(ITUNES).mock(return_value=httpx.Response(200, json={"results": [
        {"artistName": "Somebody Else", "primaryGenreName": "Rock"}, {"artistName": "Camp Lo & Ski", "primaryGenreName": "Hip-Hop/Rap"}]}))
    assert await genres.find("Max Romeo & Prince Jazzbo", "One Step", ALL) == "reggae"
    assert await genres.find("Camp Lo", "Black Connection", ALL) == "hip-hop"
    assert await genres.find("Nobody", "Song", ALL) is None and await genres.find("", "Song", ALL) is None


async def test_databases_away_are_left_alone(finder):
    genres, net = finder
    mb = net.get(MUSICBRAINZ).mock(side_effect=httpx.ConnectError("down"))
    it = net.get(ITUNES).mock(return_value=httpx.Response(403))
    for n in range(10):
        assert await genres.find(f"Artist {n}", "Song", ALL) is None
    assert mb.call_count == 12 and it.call_count == 3
    genres.begin()
    await genres.find("Artist", "Song", ALL)
    assert it.call_count == 4
