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


"""A deck that runs dry shuffles in another card set, up to MAX_DECKS."""

import pytest
from telegram import Chat, User

import card as c
from actions import do_call_bluff, do_draw, do_skip
from config import MAX_DECKS, MAX_PLAYERS
from deck import Deck
from errors import DeckEmptyError
from game import Game
from player import Player


def _game(mode='classic', players=2):
    game = Game(Chat(1, 'group', title='Group'))
    game.mode = mode
    for i in range(players):
        Player(game, User(i + 1, f'u{i + 1}', is_bot=False))
    game.start()
    for player in game.players:
        player.draw_first_hand()
    return game


def _empty_the_deck(game):
    """Move every card in the deck and discard pile to the current player."""
    player = game.current_player
    player.cards += game.deck.cards + game.deck.graveyard
    game.deck.cards = []
    game.deck.graveyard = []


def test_an_unfilled_deck_is_empty():
    with pytest.raises(DeckEmptyError):
        Deck().draw()


def test_the_discard_pile_is_used_before_another_set():
    deck = Deck()
    deck._fill_classic_()
    deck.graveyard = deck.cards[:1]
    deck.cards = []

    deck.draw()

    assert deck.decks == 1


@pytest.mark.parametrize('mode, size', [('classic', 108), ('wild', 140)])
def test_an_empty_deck_adds_a_set_of_the_same_kind(mode, size):
    game = _game(mode)
    _empty_the_deck(game)

    game.deck.draw()

    assert game.deck.decks == 2
    assert len(game.deck.cards) == size - 1


def test_no_set_is_added_past_the_limit():
    game = _game()
    game.deck.decks = MAX_DECKS
    _empty_the_deck(game)

    with pytest.raises(DeckEmptyError):
        game.deck.draw()


@pytest.mark.parametrize('mode', ['classic', 'wild'])
def test_the_most_players_get_full_hands(mode):
    game = _game(mode, players=MAX_PLAYERS)

    assert all(len(player.cards) == 7 for player in game.players)
    assert game.deck.decks <= MAX_DECKS


def test_drawing_from_an_empty_deck_says_another_set_was_added():
    game = _game()
    _empty_the_deck(game)

    messages = do_draw(game.current_player)

    assert messages == [
        "The deck ran out, so I shuffled in another one. Decks in play: 2"
    ]


def test_drawing_at_the_limit_says_so():
    game = _game()
    game.deck.decks = MAX_DECKS
    _empty_the_deck(game)

    messages = do_draw(game.current_player)

    assert messages == [
        (
            "There are no more cards in the deck. This game already uses the "
            f"maximum of {MAX_DECKS} decks."
        )
    ]


def test_a_skip_that_adds_a_set_says_so():
    game = _game()
    _empty_the_deck(game)

    messages = do_skip(game.current_player)

    assert messages[0].startswith("The deck ran out")
    assert messages[1].startswith("Waiting time")


def test_a_called_bluff_that_adds_a_set_says_so():
    game = _game()
    bluffer = game.current_player
    bluffer.bluffing = True
    game.draw_four_player = bluffer
    game.last_card = c.Card(None, None, special=c.DRAW_FOUR)
    game.draw_counter = 4
    _empty_the_deck(game)

    messages = do_call_bluff(bluffer.next)

    assert messages[0].startswith("Bluff called!")
    assert messages[1].startswith("The deck ran out")
    assert game.deck.decks == 2
