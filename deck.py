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


from random import shuffle

import card as c
from card import Card
from config import MAX_DECKS
from errors import DeckEmptyError


class Deck:
    """This class represents a deck of cards"""

    def __init__(self) -> None:
        self.cards: list[Card] = []
        self.graveyard: list[Card] = []
        self.wild = False
        # Card sets added so far, up to MAX_DECKS.
        self.decks = 0

    def shuffle(self) -> None:
        """Shuffles the deck"""
        shuffle(self.cards)

    def draw(self) -> Card:
        """Draws a card from this deck"""
        try:
            card = self.cards.pop()
            return card
        except IndexError:
            if len(self.graveyard):
                while len(self.graveyard):
                    self.cards.append(self.graveyard.pop())
                self.shuffle()
                return self.draw()
            elif 0 < self.decks < MAX_DECKS:
                if self.wild:
                    self._fill_wild_()
                else:
                    self._fill_classic_()
                return self.draw()
            else:
                raise DeckEmptyError()

    def dismiss(self, card: Card) -> None:
        """Returns a card to the deck"""
        if card.special:
            card.color = None
        self.graveyard.append(card)

    def _fill_classic_(self) -> None:
        # Add a classic card set
        self.wild = False
        self.decks += 1
        for color in c.COLORS:
            for value in c.VALUES:
                self.cards.append(Card(color, value))
                if value != c.ZERO:
                    self.cards.append(Card(color, value))
        for special in c.SPECIALS:
            for _ in range(4):
                self.cards.append(Card(None, None, special=special))
        self.shuffle()

    def _fill_wild_(self) -> None:
        # Add a wild card set
        self.wild = True
        self.decks += 1
        for color in c.COLORS:
            for value in c.WILD_VALUES:
                for _ in range(4):
                    self.cards.append(Card(color, value))
        for special in c.SPECIALS:
            for _ in range(6):
                self.cards.append(Card(None, None, special=special))
        self.shuffle()
