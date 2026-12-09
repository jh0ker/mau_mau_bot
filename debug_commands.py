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


"""Commands for testing the bot, registered only with debug_commands on.

Anyone in a game may use them, so never turn them on for a public bot. The
replies are English only and not in the translation template.
"""

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from telegram import Message, Update
from telegram.ext import CommandHandler, ContextTypes, filters

import card as c
from errors import DeckEmptyError
from shared_vars import application, gm
from uno_update_processor import topic_id
from utils import display_name, log_name, send_async

if TYPE_CHECKING:
    from player import Player

logger = logging.getLogger(__name__)

DRAW_USAGE = (
    "Usage: /debug_draw N to draw N cards, or /debug_draw max "
    "to take every card but one from the deck."
)
HAND_USAGE = "Usage: /debug_hand r_7 b_skip g_reverse y_draw colorchooser draw_four"


async def _reply(
    message: Message, context: ContextTypes.DEFAULT_TYPE, text: str
) -> None:
    await send_async(
        context.bot,
        message.chat.id,
        text=text,
        message_thread_id=topic_id(message),
    )


def _parse_card(name: str) -> c.Card | None:
    """A Card for a name like r_7, b_skip, g_draw, draw_four or
    colorchooser, or None."""
    if name in c.SPECIALS:
        return c.Card(None, None, name)
    color, _sep, value = name.partition('_')
    if color in c.COLORS and value in c.VALUES:
        return c.Card(color, value)
    return None


def draw(player: Player, args: list[str]) -> str | None:
    """Draw N cards, or with "max" every card but one in the deck. Returns
    the reply, or None for bad arguments."""
    if [arg.lower() for arg in args] == ['max']:
        amount = len(player.game.deck.cards) - 1
    elif len(args) == 1 and args[0].isdigit():
        amount = int(args[0])
    else:
        return None
    drawn = 0
    try:
        for _i in range(amount):
            player.cards.append(player.game.deck.draw())
            drawn += 1
    except DeckEmptyError:
        pass
    logger.info(
        "%s: debug: %s drew %d cards", player.game, log_name(player.user), drawn
    )
    return (
        f"Debug: {display_name(player.user)} drew {drawn} cards and holds "
        f"{len(player.cards)}. {len(player.game.deck.cards)} left in the "
        f"deck."
    )


def hand(player: Player, args: list[str]) -> str | None:
    """Replace the hand with the named cards. Returns the reply, or None for
    bad arguments."""
    cards = [card for name in args if (card := _parse_card(name.lower()))]
    if not cards or len(cards) != len(args):
        return None
    # The old hand goes to the discard pile; the new cards are made up, so
    # the game holds more cards than the deck had.
    for card in player.cards:
        player.game.deck.dismiss(card)
    player.cards = cards
    logger.info(
        "%s: debug: %s set their hand to %s",
        player.game,
        log_name(player.user),
        ' '.join(args),
    )
    return (
        f"Debug: {display_name(player.user)} now holds "
        + ', '.join(repr(card) for card in cards)
        + '.'
    )


async def _run(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    action: Callable[[Player, list[str]], str | None],
    usage: str,
) -> None:
    """Run ``action`` for the sender's player in this topic's running game
    and reply with its result, or with ``usage`` for bad arguments."""
    message = update.message
    assert message is not None
    user = message.from_user
    assert user is not None
    player = gm.player_for_user_in_chat(user, message.chat, thread_id=topic_id(message))
    if player is None:
        await _reply(message, context, "You are not in a game here.")
        return
    if not player.game.started:
        await _reply(message, context, "Start the game first.")
        return
    text = action(player, context.args or [])
    await _reply(message, context, text if text is not None else usage)


async def debug_draw(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run(update, context, draw, DRAW_USAGE)


async def debug_hand(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _run(update, context, hand, HAND_USAGE)


def register() -> None:
    new_msg = filters.UpdateType.MESSAGE & filters.ChatType.GROUPS
    application.add_handler(CommandHandler('debug_draw', debug_draw, new_msg))
    application.add_handler(CommandHandler('debug_hand', debug_hand, new_msg))
