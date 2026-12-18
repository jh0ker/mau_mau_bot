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


from datetime import datetime
from typing import TYPE_CHECKING

from telegram import User

import card as c
from card import Card
from config import WAITING_TIME
from errors import DeckEmptyError

if TYPE_CHECKING:
    from game import Game


class Player:
    """
    This class represents a player.
    It is basically a doubly-linked ring list with the option to reverse the
    direction. On initialization, it will connect itself to a game and its
    other players by placing itself behind the current player.
    """

    def __init__(self, game: Game, user: User):
        self.cards: list[Card] = []
        self.game = game
        self.user = user

        # A player on their own is a ring of one.
        self._next: Player = self
        self._prev: Player = self
        # Join behind the current player.
        if game.current_player:
            self.next = game.current_player
            self.prev = game.current_player.prev
            game.current_player.prev.next = self
            game.current_player.prev = self
        else:
            game.current_player = self

        self.bluffing = False
        self.drew = False
        self.anti_cheat = 0
        self.turn_started = datetime.now()
        self.waiting_time = WAITING_TIME
        game.mark_activity()

    def draw_first_hand(self) -> None:
        try:
            for _ in range(7):
                self.cards.append(self.game.deck.draw())
        except DeckEmptyError:
            for card in self.cards:
                self.game.deck.dismiss(card)
            self.cards = []

            raise

    def leave(self) -> None:
        """Removes player from the game and closes the gap in the list"""
        if self.next == self:
            return

        self.next.prev = self.prev
        self.prev.next = self.next
        self._next = self
        self._prev = self

        for card in self.cards:
            self.game.deck.dismiss(card)

        self.cards = []

    def __repr__(self) -> str:
        return repr(self.user)

    def __str__(self) -> str:
        return str(self.user)

    @property
    def next(self) -> Player:
        return self._next if not self.game.reversed else self._prev

    @next.setter
    def next(self, player: Player) -> None:
        if not self.game.reversed:
            self._next = player
        else:
            self._prev = player

    @property
    def prev(self) -> Player:
        return self._prev if not self.game.reversed else self._next

    @prev.setter
    def prev(self, player: Player) -> None:
        if not self.game.reversed:
            self._prev = player
        else:
            self._next = player

    def draw(self) -> None:
        """Draws 1+ cards from the deck, depending on the draw counter"""
        self.game.mark_activity()
        _amount = self.game.draw_counter or 1

        try:
            for _ in range(_amount):
                self.cards.append(self.game.deck.draw())
        finally:
            self.game.draw_counter = 0
            self.drew = True

    def play(self, card: Card) -> None:
        """Plays a card and removes it from hand"""
        self.game.mark_activity()
        if card.special == c.DRAW_FOUR:
            # You may only play a +4 if you have no card of the current color
            self.bluffing = self._holds_matching_color()
            self.game.draw_four_player = self
        self.cards.remove(card)
        self.game.play_card(card)

    def next_player_after(self, card: Card) -> Player | None:
        """Preview who must act after this play, without advancing the game."""
        two_players = self.next.next is self
        if two_players and len(self.cards) == 1:
            return None  # The game ends.
        if card.special in (c.CHOOSE, c.DRAW_FOUR):
            return self  # Still choosing the color.
        if card.value == c.SKIP:
            return self.next.next
        if card.value == c.REVERSE:
            return self if two_players else self.prev
        return self.next

    def _holds_matching_color(self) -> bool:
        """Whether a playable card in the hand matches the current color.
        After drawing, only the drawn card counts."""
        last = self.game.last_card
        assert last is not None
        cards = self.cards[-1:] if self.drew else self.cards
        return any(
            self._card_playable(card) and card.color == last.color for card in cards
        )

    def playable_cards(self) -> list[Card]:
        """Returns a list of the cards this player can play right now.
        Has no side effects, so it doubles as the legality check for a move."""

        cards = self.cards
        if self.drew:
            cards = self.cards[-1:]

        playable = [card for card in cards if self._card_playable(card)]

        # You may not play a chooser or +4 as your last card
        if len(self.cards) == 1 and self.cards[0].special:
            return []

        return playable

    def _card_playable(self, card: Card) -> bool:
        """Check a single card if it can be played"""

        is_playable = True
        last = self.game.last_card
        assert last is not None

        if card.color != last.color and card.value != last.value and not card.special:
            is_playable = False
        elif (
            last.value == c.DRAW_TWO
            and card.value != c.DRAW_TWO
            and self.game.draw_counter
        ):
            is_playable = False
        elif last.special == c.DRAW_FOUR and self.game.draw_counter:
            is_playable = False
        elif (last.special == c.CHOOSE or last.special == c.DRAW_FOUR) and (
            card.special == c.CHOOSE or card.special == c.DRAW_FOUR
        ):
            is_playable = False
        elif not last.color:
            is_playable = False

        return is_playable
