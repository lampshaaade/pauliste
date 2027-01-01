"""A deck that accepts calls but never answers again (New Year's Eve, 3:40): the other one must carry on."""

from pauliste.decks import DOWN_RETRY_S, FROZEN_S
from tests.test_decks import T, env, prepared  # noqa: F401  (env: fixture)


async def fading_out_of_a_frozen_deck(e):
    """T0 fades into T1 on deck B, deck A freezes before it is stopped. T2 is queued."""
    await prepared(e)
    await e.add(T[2])
    await e.tick(e.a, 94000)
    assert e.player.live == 1
    e.a.busy = True
    e.mixer.fading = False


def restarts(e, answer=True):
    asked = []

    async def restart(deck):
        asked.append(deck)
        return answer

    e.player.restart = restart
    return asked


async def test_the_next_track_plays_when_the_old_deck_freezes(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    for pos in (1000, 50000, 99900, 100000):
        await e.tick(e.b, pos)
    e.b.state_value = "stopped"
    await e.tick()
    assert e.party.now_playing.track == T[2] and e.b.played[-1] == T[2].uri


async def test_the_host_hears_about_a_frozen_deck(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    await e.tick(e.b, 1000)
    assert any("Platine 1" in str(a) for a in e.party.alerts)


async def test_skip_works_while_the_old_deck_is_frozen(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    assert await e.player.skip()
    assert e.party.now_playing.track == T[2] and e.b.played[-1] == T[2].uri


async def test_pause_works_while_the_old_deck_is_frozen(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    assert await e.player.pause()
    assert e.b.state_value == "paused"


async def test_a_frozen_deck_is_restarted_once(env):
    e = env
    asked = restarts(e)
    await fading_out_of_a_frozen_deck(e)
    await e.tick(e.b, 1000)
    assert asked == []  # slow is not frozen
    for n in range(8):
        e.clock.t += DOWN_RETRY_S
        await e.tick(e.b, 2000 + n)
    assert asked == [0]


async def test_a_deck_that_answers_again_is_not_restarted(env):
    e = env
    asked = restarts(e)
    await fading_out_of_a_frozen_deck(e)
    await e.tick(e.b, 1000)
    e.a.busy = False
    e.clock.t += FROZEN_S + 1
    await e.tick(e.b, 2000)
    assert asked == []


async def test_a_live_deck_frozen_for_long_hands_over(env):
    e = env
    asked = restarts(e)
    await e.add(T[0])
    await e.start()
    e.a.busy = True
    await e.tick()
    assert e.b.played == []
    e.clock.t += FROZEN_S + 1
    await e.tick()
    assert e.player.live == 1 and e.b.played == [T[0].uri] and asked == [0]


async def test_a_prepared_deck_that_freezes_does_not_hold_the_next_track(env):
    e = env
    await prepared(e)
    e.b.busy = True
    await e.tick(e.a, 94000)
    await e.tick(e.a, 100000)
    e.a.state_value = "stopped"
    await e.tick()
    assert e.party.now_playing.track == T[1] and e.a.played[-1] == T[1].uri


async def test_volume_still_works_while_a_deck_is_frozen(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    await e.player.set_volume(80)
    assert e.b.volume == 80 and await e.player.get_volume() == 80


async def test_a_deck_back_from_a_restart_takes_the_volume_of_the_other(env):
    e = env
    await fading_out_of_a_frozen_deck(e)
    await e.player.set_volume(80)
    await e.tick(e.b, 1000)
    e.a.busy, e.a.volume = False, 60  # restarted: Mopidy's own default
    e.clock.t += DOWN_RETRY_S
    await e.tick(e.b, 2000)
    assert e.a.volume == 80
