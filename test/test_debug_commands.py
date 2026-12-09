#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Telegram bot to play UNO in group chats
# Copyright (c) 2016 Jannes Höke <uno@jhoeke.de>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.


"""/debug_draw and /debug_hand."""

from types import SimpleNamespace

import pytest
from telegram import Chat, User

import card as c
import debug_commands
from shared_vars import gm

CHAT = Chat(70, 'supergroup', title='Group')


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append(text)


def _user(user_id):
    return User(user_id, f'user{user_id}', is_bot=False)


def _command(user, *args):
    msg = SimpleNamespace(chat=CHAT, from_user=user, message_thread_id=None,
                          is_topic_message=False)
    update = SimpleNamespace(message=msg, effective_message=msg)
    context = SimpleNamespace(bot=FakeBot(), args=list(args))
    return update, context


@pytest.fixture(autouse=True)
def clean_game_manager():
    indexes = (gm.chatid_games, gm.games_by_id, gm.userid_players,
               gm.userid_current)
    for index in indexes:
        index.clear()
    yield
    for index in indexes:
        index.clear()


def _started_game():
    game = gm.new_game(CHAT)
    gm.join_game(_user(1), CHAT)
    gm.join_game(_user(2), CHAT)
    game.start()
    for player in game.players:
        player.draw_first_hand()
    return game


def _player(game, user_id):
    return next(p for p in game.players if p.user.id == user_id)


@pytest.mark.asyncio
async def test_draw_max_leaves_one_card_in_the_deck():
    game = _started_game()
    player = _player(game, 1)
    in_deck = len(game.deck.cards)
    update, context = _command(player.user, 'MAX')

    await debug_commands.debug_draw(update, context)

    assert len(game.deck.cards) == 1
    assert len(player.cards) == 7 + in_deck - 1
    assert context.bot.sent == [
        f"Debug: user1 drew {in_deck - 1} cards and holds "
        f"{6 + in_deck}. 1 left in the deck."]


@pytest.mark.asyncio
async def test_draw_n_draws_n_cards():
    game = _started_game()
    player = _player(game, 1)
    update, context = _command(player.user, '5')

    await debug_commands.debug_draw(update, context)

    assert len(player.cards) == 12


@pytest.mark.asyncio
async def test_draw_stops_when_deck_and_discard_pile_are_empty():
    game = _started_game()
    player = _player(game, 1)
    # Drawing past the deck shuffles the discard pile back in.
    left = len(game.deck.cards) + len(game.deck.graveyard)
    update, context = _command(player.user, '1000')

    await debug_commands.debug_draw(update, context)

    assert len(player.cards) == 7 + left
    assert context.bot.sent[0].endswith("0 left in the deck.")


@pytest.mark.asyncio
@pytest.mark.parametrize('args', [(), ('-3',), ('lots',), ('5', '6')])
async def test_draw_with_bad_arguments_explains_them(args):
    game = _started_game()
    player = _player(game, 1)
    update, context = _command(player.user, *args)

    await debug_commands.debug_draw(update, context)

    assert len(player.cards) == 7
    assert context.bot.sent == [debug_commands.DRAW_USAGE]


@pytest.mark.asyncio
async def test_debug_commands_need_a_started_game_with_the_sender():
    update, context = _command(_user(1), 'max')
    await debug_commands.debug_draw(update, context)
    assert context.bot.sent == ["You are not in a game here."]

    gm.new_game(CHAT)
    gm.join_game(_user(1), CHAT)
    update, context = _command(_user(1), 'r_7')
    await debug_commands.debug_hand(update, context)
    assert context.bot.sent == ["Start the game first."]


@pytest.mark.asyncio
async def test_hand_replaces_the_cards_and_discards_the_old_ones():
    game = _started_game()
    player = _player(game, 2)
    old = list(player.cards)
    update, context = _command(player.user, 'r_7', 'B_SKIP', 'draw_four')

    await debug_commands.debug_hand(update, context)

    assert [str(card) for card in player.cards] == ['r_7', 'b_skip',
                                                    'draw_four']
    assert all(card in game.deck.graveyard for card in old)
    assert context.bot.sent[0].startswith("Debug: user2 now holds ")


@pytest.mark.asyncio
@pytest.mark.parametrize('args', [(), ('r_7', 'r_10'), ('option_draw',),
                                  ('x_7',)])
async def test_hand_with_unknown_cards_explains_the_names(args):
    game = _started_game()
    player = _player(game, 1)
    before = list(player.cards)
    update, context = _command(player.user, *args)

    await debug_commands.debug_hand(update, context)

    assert player.cards == before
    assert context.bot.sent == [debug_commands.HAND_USAGE]


def test_parsed_cards_all_have_stickers():
    names = [f'{color}_{value}' for color in c.COLORS for value in c.VALUES]
    names += list(c.SPECIALS)
    for name in names:
        assert str(debug_commands._parse_card(name)) in c.STICKERS
