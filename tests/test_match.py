import pytest

from pauliste.match import best_match, same_song
from pauliste.models import Track


def yt(title, artist, seconds):
    ms = None if seconds is None else seconds * 1000
    return Track(f"youtube:video:{title}-{artist}-{seconds}", title, artist, "youtube", ms)


def sp(title, artist, seconds):
    return Track("spotify:track:x", title, artist, "spotify", None if seconds is None else seconds * 1000)


def test_prefers_studio_over_live():
    live = yt("La jument de Michao (Live / 1985)", "Tri Yann", 220)
    studio = yt("La Jument De Michao", "Tri Yann", 223)
    assert best_match(sp("La Jument De Michao", "Tri Yann", 222), [live, studio]) == studio


def test_prefers_closest_duration():
    short, full = yt("Tri Martolod", "Alan Stivell", 240), yt("Tri Martolod", "Alan Stivell", 254)
    assert best_match(sp("Tri Martolod", "Alan Stivell", 254), [short, full]) == full


def test_live_wanted_gets_live():
    studio, live = yt("Hotel California", "Eagles", 432), yt("Hotel California (Live)", "The Eagles", 447)
    assert best_match(sp("Hotel California - Live On MTV, 1994", "Eagles", 432), [studio, live]) == live


def test_rejects_wrong_artist():
    assert best_match(sp("Get Lucky", "Daft Punk", 369), [yt("Get Lucky", "Alejandro", 369)]) is None


def test_rejects_wrong_length():
    assert best_match(sp("Get Lucky", "Daft Punk", 369), [yt("Get Lucky", "Daft Punk", 249)]) is None


def test_rejects_other_song_of_same_artist():
    assert best_match(sp("Djadja", "Aya Nakamura", 171), [yt("Pookie", "Aya Nakamura", 171)]) is None


def test_ignores_accents_case_punctuation():
    a = yt("Un autre monde (Remasterisé en 2015)", "Téléphone", 274)
    assert best_match(sp("Un autre monde", "Telephone", 271), [a]) == a
    b = yt("Du rhum, des femmes", "Soldat Louis", 180)
    assert best_match(sp("Du rhum des femmes", "SOLDAT LOUIS", 179), [b]) == b


def test_unknown_duration_is_ignored():
    first, second = yt("Lady", "Modjo", 500), yt("Lady", "Modjo", 200)
    assert best_match(sp("Lady", "Modjo", None), [first, second]) == first


def test_rank_breaks_near_ties():
    first, second = yt("Levitating", "Dua Lipa", 201), yt("Levitating", "Dua Lipa", 200)
    assert best_match(sp("Levitating", "Dua Lipa", 200), [first, second]) == first


def test_non_latin_and_symbol_titles():
    right, wrong = yt("夜に駆ける", "YOASOBI", 260), yt("群青", "YOASOBI", 260)
    assert best_match(sp("夜に駆ける", "YOASOBI", 260), [wrong, right]) == right
    q, bang = yt("???", "X", 100), yt("!!!", "X", 100)
    assert best_match(sp("???", "X", 100), [bang, q]) == q


def test_incomplete_candidates_are_skipped():
    good = yt("Lady", "Modjo", 300)
    assert best_match(sp("Lady", "Modjo", 300), [yt("Lady", "", 300), yt("Lady", "Modjo", None), good]) == good


def test_no_candidates():
    assert best_match(sp("Lady", "Modjo", 300), []) is None


def test_exact_title_beats_closer_duration():
    short, exact = yt("Freestyle", "X", 200), yt("Freestyle Session", "X", 206)
    assert best_match(sp("Freestyle Session Deux", "X", 200), [yt("Freestyle Deux", "X", 200), yt("Freestyle Session Deux", "X", 206)]).title == "Freestyle Session Deux"
    assert best_match(sp("Freestyle Session", "X", 200), [short, exact]) == exact


def test_other_number_is_another_song():
    assert best_match(sp("Freestyle Part 1", "X", 200), [yt("Freestyle Part 2", "X", 200)]) is None


@pytest.mark.parametrize("title,artist", [
    ("ABBA - Dancing Queen (Official Music Video)", "AbbaVEVO"),
    ("Dancing Queen", "ABBA"),
    ("Dancing Queen - Remastered 2014", "ABBA"),
    ("ABBA - Dancing Queen [Official Video HD]", "Some channel"),
])
def test_same_song(title, artist):
    dq, other = sp("Dancing Queen", "ABBA", 230), yt(title, artist, 225)
    assert same_song(dq, other) and same_song(other, dq)


@pytest.mark.parametrize("a,b", [
    (("Dancing Queen", "ABBA"), ("ABBA - Waterloo (Official Video)", "AbbaVEVO")),
    (("Dancing Queen", "ABBA"), ("Dancing Queen", "Glee Cast")),
    (("Dancing Queen", "ABBA"), ("ABBA - Dancing Queen (Live)", "AbbaVEVO")),
    (("Revolution", "The Beatles"), ("Revolution 1", "The Beatles")),
    (("Levels (Skrillex Remix)", "Avicii"), ("Levels (Cazzette Remix)", "Avicii")),
    (("ABBA - Dancing Queen", "AbbaVEVO"), ("ABBA - Waterloo", "AbbaVEVO")),
    (("Song", ""), ("Song", "")),
])
def test_not_same_song(a, b):
    a, b = yt(*a, 200), yt(*b, 200)
    assert not same_song(a, b) and not same_song(b, a)
