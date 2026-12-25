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


import logging
import random
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from telegram import Chat, User
from telegram.ext import Job

import card as c
from card import Card
from config import ADMIN_LIST, DEFAULT_GAMEMODE, ENABLE_TRANSLATIONS, OPEN_LOBBY
from deck import Deck

if TYPE_CHECKING:
    from player import Player

logger = logging.getLogger(__name__)


class Game:
    """This class represents a game of UNO"""

    current_player: Player | None = None
    reversed = False
    choosing_color = False
    color_choice_number = 0  # Old buttons must expire even if the same player rejoins.
    started = False
    draw_counter = 0
    players_won = 0
    starter: User | None = None
    mode: str = DEFAULT_GAMEMODE
    job: Job[Any] | None = None
    open: bool = OPEN_LOBBY
    translate: bool = ENABLE_TRANSLATIONS

    def __init__(self, chat: Chat):
        self.chat = chat
        self.id = uuid.uuid4().hex[:12]
        self.last_card: Card | None = None
        self.thread_id: int | None = None
        self.topic_name: str | None = None
        # The /new reply with the mode buttons
        self.lobby_message_id: int | None = None
        # The bot's sticker or text prompt with the current color buttons.
        self.color_message_id: int | None = None
        self.owner: list[int] = list(ADMIN_LIST) if ADMIN_LIST else []
        self.last_activity = datetime.now()
        # Who played the last +4, the target of a bluff call
        self.draw_four_player: Player | None = None

        self.deck = Deck()

    def __str__(self) -> str:
        topic = f", topic {self.thread_id}" if self.thread_id is not None else ""
        return f'game {self.id} in "{self.chat.title}" (chat {self.chat.id}{topic})'

    @property
    def players(self) -> list[Player]:
        """Returns a list of all players in this game"""
        players: list[Player] = []
        if not self.current_player:
            return players

        current_player = self.current_player
        itplayer = current_player.next
        players.append(current_player)
        while itplayer and itplayer != current_player:
            players.append(itplayer)
            itplayer = itplayer.next
        return players

    def bluff_target(self) -> Player | None:
        """The player a bluff call would go to: whoever played the +4 the
        current player has to answer, if they are still in the game."""
        if (
            self.last_card is None
            or self.last_card.special != c.DRAW_FOUR
            or self.draw_counter == 0
            or self.draw_four_player not in self.players
        ):
            return None
        return self.draw_four_player

    def start(self) -> None:
        if self.mode == None or self.mode != "wild":
            self.deck._fill_classic_()
        else:
            self.deck._fill_wild_()

        self._first_card_()
        self.started = True
        self.last_activity = datetime.now()

    def mark_activity(self) -> None:
        self.last_activity = datetime.now()

    def idle_seconds(self) -> float:
        """Seconds since the game was created or started, a player joined,
        drew or played, or the turn changed."""
        return (datetime.now() - self.last_activity).total_seconds()

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    def reverse(self) -> None:
        """Reverses the direction of game"""
        self.reversed = not self.reversed

    def turn(self) -> None:
        """Marks the turn as over and change the current player.
        If the player left or ran out of time before choosing a color,
        a random one is picked."""
        assert self.current_player is not None
        if self.choosing_color:
            assert self.last_card is not None
            self.last_card.color = random.choice(c.COLORS)
        self.current_player = self.current_player.next
        self.current_player.drew = False
        self.current_player.turn_started = datetime.now()
        self.choosing_color = False
        self.last_activity = self.current_player.turn_started

    def _first_card_(self) -> None:
        # In case that the player did not select a game mode
        if not self.deck.cards:
            self.set_mode(DEFAULT_GAMEMODE)

        # The first card should not be a special card
        card = self.deck.draw()
        while card.special:
            self.deck.dismiss(card)
            card = self.deck.draw()

        self.play_card(card)

    def play_card(self, card: Card) -> None:
        """
        Plays a card and triggers its effects.
        Should be called only from Player.play or on game start to play the
        first card
        """
        if self.last_card is not None:
            self.deck.dismiss(self.last_card)
        self.last_card = card

        logger.debug("%s: card %s played", self, card)
        if card.value == c.SKIP:
            self.turn()
        elif card.special == c.DRAW_FOUR:
            self.draw_counter += 4
        elif card.value == c.DRAW_TWO:
            self.draw_counter += 2
        elif card.value == c.REVERSE:
            # Special rule for two players
            assert self.current_player is not None
            if self.current_player == self.current_player.next.next:
                self.turn()
            else:
                self.reverse()

        # Don't turn if the current player has to choose a color
        if card.special not in (c.CHOOSE, c.DRAW_FOUR):
            self.turn()
        else:
            self.choosing_color = True
            self.color_choice_number += 1

    def choose_color(self, color: str) -> None:
        """Carries out the color choosing and turns the game"""
        assert self.last_card is not None
        self.last_card.color = color
        self.choosing_color = False
        self.turn()
