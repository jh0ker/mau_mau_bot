#!/usr/bin/env python3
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


"""Starting a game deals every card of the deck exactly once."""

import pytest
from telegram import Chat, User

from game import Game
from player import Player


@pytest.mark.parametrize('mode, size', [('classic', 108), ('wild', 140)])
def test_first_card_is_not_also_in_the_discard_pile(mode, size):
    game = Game(Chat(1, 'group', title='Group'))
    game.mode = mode
    players = [Player(game, User(i, f'u{i}', is_bot=False)) for i in (1, 2)]
    # Special cards on top, so the first-card search discards some.
    game.deck.shuffle = lambda: game.deck.cards.sort(
        key=lambda card: bool(card.special)
    )

    game.start()
    for player in players:
        player.draw_first_hand()

    assert game.last_card is not None
    assert not game.last_card.special
    assert game.deck.graveyard
    assert all(card.special for card in game.deck.graveyard)
    cards = (
        game.deck.cards
        + game.deck.graveyard
        + [game.last_card]
        + [card for player in players for card in player.cards]
    )
    assert len(cards) == size
    assert len({id(card) for card in cards}) == size
