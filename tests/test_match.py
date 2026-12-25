from dataclasses import replace

import pytest

from pauliste.match import best_match, official_clips, same_song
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


# ---- several artists: Mopidy gives them in no particular order -------------
KDA = ("K/DA", "League of Legends", "i-dle", "Mimi Webb", "Sophie Powers", "MIYEON", "SOYEON")
KDA_YT = ("K/DA", "League of Legends", "i-dle", "Mimi Webb")


def by(track, artists):
    return replace(track, artist=artists[0], artists=tuple(artists))


@pytest.mark.parametrize("first", KDA)
@pytest.mark.parametrize("yt_first", KDA_YT)
def test_any_shared_artist_is_enough(first, yt_first):
    wanted = by(sp("FIRESTARTER", "", 187), sorted(KDA, key=lambda n: n != first))
    found = by(yt("FIRESTARTER (feat. Sophie Powers, MIYEON & SOYEON)", "", 188), sorted(KDA_YT, key=lambda n: n != yt_first))
    cover = by(yt("FIRESTARTER", "", 187), ("AmaLee", "Ironmouse"))
    assert best_match(wanted, [cover, found]) == found
    assert best_match(wanted, [cover]) is None
    assert same_song(wanted, found) and not same_song(wanted, cover)


def test_artists_joined_in_one_name():
    joined = yt("Song", "Ana, Bob, Cleo", 200)
    split = by(yt("Song", "", 200), ("Cleo", "Ana", "Bob"))
    assert best_match(sp("Song", "Ana, Bob, Cleo", 200), [split]) == split
    assert best_match(by(sp("Song", "", 200), ("Cleo", "Ana", "Bob")), [joined]) == joined


@pytest.mark.parametrize("wanted,other", [
    (("DJ Snake", "Lil Jon"), ("DJ Shitiz",)),
    (("DJ Snake", "Lil Jon"), ("Lil Wayne",)),
    (("The Weeknd", "Ana"), ("The Beatles",)),
    (("The Kid LAROI", "Justin Bieber"), ("Justin Timberlake",)),
    (("Daft Punk",), ("Daft Funk",)),
    (("Sia", "Ana"), ("Asian Dub",)),
    (("Ana", "U2"), ("Menu 2",)),
])
def test_half_a_name_is_another_artist(wanted, other):
    a, b = by(sp("Home", "", 200), wanted), by(yt("Home", "", 200), other)
    assert best_match(a, [b]) is None
    assert not same_song(a, b) and not same_song(b, a)


@pytest.mark.parametrize("a,b", [("The Eagles", "Eagles"), ("Eagles", "The Eagles"), ("The The", "The The"), ("Bob Marley & The Wailers", "Bob Marley")])
def test_the_does_not_count(a, b):
    found = yt("Home", b, 200)
    assert best_match(sp("Home", a, 200), [found]) == found


@pytest.mark.parametrize("a,b", [
    ("3 nuits par semaine", "Trois nuits par semaine"),
    ("Seven Nation Army", "7 Nation Army"),
    ("21 Guns", "Twenty-One Guns"),
    ("Trente-deux degrés", "32 degrés"),
])
def test_numbers_in_words_or_digits(a, b):
    for x, y in ((a, b), (b, a)):
        found = yt(y, "X", 200)
        assert best_match(sp(x, "X", 200), [found]) == found
        assert same_song(sp(x, "X", 200), found)


@pytest.mark.parametrize("a,b", [("Part One", "Part 2"), ("Trois nuits", "Deux nuits"), ("21 Guns", "Twenty Guns")])
def test_other_number_in_words(a, b):
    assert best_match(sp(a, "X", 200), [yt(b, "X", 200)]) is None
    assert not same_song(sp(a, "X", 200), yt(b, "X", 200))


def test_un_is_an_article_not_a_number():
    found = yt("Autre monde", "X", 200)
    assert best_match(sp("Un autre monde", "X", 200), [found]) == found


def test_numbers_in_artist_names():
    pilots = sp("Stressed Out", "Twenty One Pilots", 200)
    assert best_match(pilots, [yt("Stressed Out", "21 Pilots", 200)])
    assert same_song(pilots, yt("Twenty One Pilots - Stressed Out (Official Video)", "Some channel", 200))
    assert same_song(sp("Drag Me Down", "One Direction", 200), yt("Drag Me Down", "OneDirectionVEVO", 200))


def test_brackets_inside_brackets():
    """The real title of a clip."""
    found = yt("FIRESTARTER (feat. MIYEON, 소연 (SOYEON), Sophie Powers & Mimi Webb)", "K/DA", 187)
    wanted = sp("FIRESTARTER", "K/DA", 187)
    assert best_match(wanted, [found]) == found and same_song(wanted, found)
    assert best_match(sp("Song (unclosed", "X", 100), [yt("Song (unclosed", "X", 100)])


def test_artist_before_the_title_is_not_the_title():
    """« Caribou - Can't Do Without You » was taken for « CARIBOU - Odessa »."""
    song, other = yt("Can't Do Without You", "Caribou", 237), yt("CARIBOU - Odessa", "Caribou", 237)
    for title in ("Caribou - Can't Do Without You", "CARIBOU - Can't Do Without You (Official Video)"):
        wanted = sp(title, "Caribou", 237)
        assert best_match(wanted, [other]) is None and best_match(wanted, [other, song]) == song
        assert official_clips(wanted, [other, song]) == [song]
    assert best_match(sp("Can't Do Without You", "Caribou", 237), [other]) is None


def test_song_named_after_its_band():
    for title in ("Iron Maiden - 2015 Remaster", "Iron Maiden - Remastered", "Iron Maiden"):
        assert best_match(sp(title, "Iron Maiden", 237), [yt("The Trooper", "Iron Maiden", 237), yt("Iron Maiden", "Iron Maiden", 237)]).title == "Iron Maiden"


def test_extended_clip_for_want_of_another():
    song, live = sp("Hung Up", "Madonna", 237), yt("Madonna - Hung Up (Live at Coachella)", "Madonna", 237)
    longer, plain = yt("Hung Up (SDP Extended Vocal)", "Madonna", 237), yt("Hung Up", "Madonna", 237)
    assert official_clips(song, [live, longer]) == [longer]
    assert official_clips(song, [longer, plain]) == [plain, longer]


def test_lyrics_and_audio_videos_come_last():
    song = sp("Get Lucky", "Daft Punk", 248)
    audio, clip = yt("Get Lucky (Official Audio)", "Daft Punk", 248), yt("Get Lucky (Official Video)", "Daft Punk", 250)
    assert official_clips(song, [audio, clip]) == [clip, audio]
