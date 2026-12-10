"""Statistics in UserSetting. Rows may hold NULL counters, which count as 0."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pony.orm import db_session
from telegram import Chat, User

import card as c
import simple_commands
from actions import do_play_card
from shared_vars import gm
from user_setting import UserSetting

CHAT = Chat(70, 'supergroup', title='Stats')


@pytest.fixture(autouse=True)
def clean_game_manager():
    yield
    for game in list(gm.games_by_id.values()):
        gm.end_game(game)


def _null_stats_row(user_id):
    with db_session:
        us = UserSetting.get(id=user_id) or UserSetting(id=user_id)
        us.stats = True
        us.first_places = None
        us.games_played = None
        us.cards_played = None


def _counters(user_id):
    with db_session:
        us = UserSetting[user_id]
        return us.first_places, us.games_played, us.cards_played


def _started_game(*user_ids):
    game = gm.new_game(CHAT)
    for user_id in user_ids:
        gm.join_game(User(user_id, f'user{user_id}', is_bot=False), CHAT)
    game.start()
    game.last_card = c.Card(c.RED, c.FIVE)
    return game


def test_playing_a_card_counts_from_a_null_counter():
    game = _started_game(9101, 9102, 9103)
    player = game.current_player
    assert player is not None
    player.cards = [c.Card(c.RED, c.SEVEN), c.Card(c.BLUE, c.ONE)]
    _null_stats_row(player.user.id)

    do_play_card(player, 'r_7')

    assert _counters(player.user.id) == (None, None, 1)


def test_winning_counts_from_null_counters():
    game = _started_game(9111, 9112, 9113)
    player = game.current_player
    assert player is not None
    player.cards = [c.Card(c.RED, c.SEVEN)]
    _null_stats_row(player.user.id)

    do_play_card(player, 'r_7')

    assert _counters(player.user.id) == (1, 1, 1)


@pytest.mark.asyncio  # ending the game starts a background task
@pytest.mark.parametrize(('value', 'base'), [(c.SKIP, 9131), (c.REVERSE, 9141)])
async def test_a_two_player_win_with_a_skip_or_reverse_counts_one_game_each(
    value, base
):
    game = _started_game(base, base + 1)
    winner = game.current_player
    assert winner is not None
    loser = winner.next
    winner.cards = [c.Card(c.RED, value)]
    _null_stats_row(winner.user.id)
    _null_stats_row(loser.user.id)

    do_play_card(winner, str(winner.cards[0]))

    assert _counters(winner.user.id) == (1, 1, 1)
    assert _counters(loser.user.id) == (None, 1, None)


@pytest.mark.asyncio
async def test_stats_shows_null_counters_as_zero(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(simple_commands, 'send_async', send)
    user = User(9121, 'user9121', is_bot=False)
    _null_stats_row(user.id)
    message = SimpleNamespace(
        chat=CHAT,
        chat_id=CHAT.id,
        from_user=user,
        is_topic_message=False,
        message_thread_id=None,
    )
    update = SimpleNamespace(
        message=message,
        effective_message=message,
        effective_chat=CHAT,
        effective_user=user,
    )

    await simple_commands.stats(update, SimpleNamespace(bot=None))

    assert send.await_args is not None
    assert send.await_args.kwargs['text'] == (
        "0 games played\n0 first places (0%)\n0 cards played"
    )
