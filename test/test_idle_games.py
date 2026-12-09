"""Tests for ``actions.end_idle_games``, which ends abandoned games."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from telegram import Chat, User

import actions
import card as c
from shared_vars import gm, update_processor

TIMEOUT = 36 * 3600


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.setattr(actions, 'IDLE_GAME_TIMEOUT', TIMEOUT)
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        gm.remind_dict,
    ):
        index.clear()
    yield
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        gm.remind_dict,
    ):
        index.clear()


def _context():
    return SimpleNamespace(bot=MagicMock())


def _game(chat_id, idle_seconds, started=True):
    chat = Chat(chat_id, 'supergroup', title=f'Group {chat_id}')
    game = gm.new_game(chat)
    game.mode = 'classic'
    for user_id in (chat_id * 10 + 1, chat_id * 10 + 2):
        gm.join_game(User(user_id, f'user{user_id}', is_bot=False), chat)
    if started:
        game.start()
        for player in game.players:
            player.draw_first_hand()
    game.last_activity = datetime.now() - timedelta(seconds=idle_seconds)
    return game


@pytest.mark.asyncio
async def test_ends_idle_games_and_keeps_active_ones():
    idle = _game(1, TIMEOUT + 60)
    idle_lobby = _game(2, TIMEOUT + 60, started=False)
    active = _game(3, TIMEOUT - 60)
    idle.job = MagicMock()
    job = idle.job
    context = _context()

    await actions.end_idle_games(context)

    assert gm.game_by_id(idle.id) is None
    assert gm.game_by_id(idle_lobby.id) is None
    assert gm.game_by_id(active.id) is active
    job.schedule_removal.assert_called_once()
    assert set(gm.userid_current) == {31, 32}
    assert not context.bot.method_calls


def _draw(game):
    actions.do_draw(game.current_player)


def _join(game):
    gm.join_game(User(99, 'late', is_bot=False), game.chat)


def _play_wild(game):
    card = c.Card(None, None, c.CHOOSE)
    game.current_player.cards.append(card)
    game.current_player.play(card)
    assert game.choosing_color


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'started, action', [(True, _draw), (False, _join), (True, _play_wild)]
)
async def test_keeps_a_game_with_a_move_while_waiting_for_the_lock(started, action):
    game = _game(1, TIMEOUT + 60, started=started)

    async with update_processor.serialized((game.chat.id, game.thread_id)):
        sweep = asyncio.create_task(actions.end_idle_games(_context()))
        await asyncio.sleep(0)
        action(game)

    await sweep
    assert gm.game_by_id(game.id) is game


@pytest.mark.asyncio
async def test_skips_a_game_that_ended_while_waiting_for_the_lock():
    game = _game(1, TIMEOUT + 60)

    async with update_processor.serialized((game.chat.id, game.thread_id)):
        sweep = asyncio.create_task(actions.end_idle_games(_context()))
        await asyncio.sleep(0)
        gm.end_game(game)
        replacement = _game(1, TIMEOUT + 60)

    await sweep
    # The sweep only ends the games it listed before it started; the
    # replacement waits for the next run.
    assert gm.game_by_id(replacement.id) is replacement
