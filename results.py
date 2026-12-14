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


"""Defines helper functions to build the inline result list"""

import html
from typing import TYPE_CHECKING
from uuid import uuid4

from telegram import (
    InlineQueryResult,
    InlineQueryResultArticle,
    InputTextMessageContent,
    LinkPreviewOptions,
)
from telegram import (
    InlineQueryResultCachedSticker as Sticker,
)
from telegram.constants import ParseMode

import card as c
from internationalization import _, __
from utils import display_color, display_color_group, display_name

if TYPE_CHECKING:
    from card import Card
    from game import Game
    from player import Player


def add_choose_color(results: list[InlineQueryResult], game: Game) -> None:
    """Add choose color options"""
    for color in c.COLORS:
        results.append(
            InlineQueryResultArticle(
                id=color,
                title=_("Choose Color"),
                description=display_color(color),
                input_message_content=InputTextMessageContent(
                    display_color_group(color, game)
                ),
            )
        )


def add_other_cards(
    player: Player, results: list[InlineQueryResult], game: Game
) -> None:
    """Add hand cards when choosing colors"""

    results.append(
        InlineQueryResultArticle(
            "hand",
            title=_(
                "Card (tap for game state):",
                "Cards (tap for game state):",
                len(player.cards),
            ),
            description=', '.join([repr(card) for card in player.cards]),
            input_message_content=game_info(game),
        )
    )


def player_list(game: Game) -> list[str]:
    """Generate list of player strings"""
    return [
        _(
            "{name} ({number} card)", "{name} ({number} cards)", len(player.cards)
        ).format(name=player.user.first_name, number=len(player.cards))
        for player in game.players
    ]


def add_no_game(results: list[InlineQueryResult]) -> None:
    """Add text result if user is not playing"""
    results.append(
        InlineQueryResultArticle(
            "nogame",
            title=_("You are not playing"),
            input_message_content=InputTextMessageContent(
                _(
                    'Not playing right now. Use /new to '
                    'start a game or /join to join the '
                    'current game in this group'
                )
            ),
        )
    )


def add_not_started(results: list[InlineQueryResult]) -> None:
    """Add text result if the game has not yet started"""
    results.append(
        InlineQueryResultArticle(
            "nogame",
            title=_("The game wasn't started yet"),
            input_message_content=InputTextMessageContent(
                _('Start the game with /start')
            ),
        )
    )


def add_mode_classic(results: list[InlineQueryResult]) -> None:
    """Change mode to classic"""
    results.append(
        InlineQueryResultArticle(
            "mode_classic",
            title=_("🎻 Classic mode"),
            input_message_content=InputTextMessageContent(_('Classic 🎻')),
        )
    )


def add_mode_fast(results: list[InlineQueryResult]) -> None:
    """Change mode to classic"""
    results.append(
        InlineQueryResultArticle(
            "mode_fast",
            title=_("🚀 Sanic mode"),
            input_message_content=InputTextMessageContent(_('Gotta go fast! 🚀')),
        )
    )


def add_mode_wild(results: list[InlineQueryResult]) -> None:
    """Change mode to classic"""
    results.append(
        InlineQueryResultArticle(
            "mode_wild",
            title=_("🐉 Wild mode"),
            input_message_content=InputTextMessageContent(_('Into the Wild~ 🐉')),
        )
    )


def add_mode_text(results: list[InlineQueryResult]) -> None:
    """Change mode to text"""
    results.append(
        InlineQueryResultArticle(
            "mode_text",
            title=_("✍️ Text mode"),
            input_message_content=InputTextMessageContent(_('Text ✍️')),
        )
    )


def add_draw(player: Player, results: list[InlineQueryResult]) -> None:
    """Add option to draw"""
    n = player.game.draw_counter or 1

    results.append(
        Sticker(
            "draw",
            sticker_file_id=c.STICKERS['option_draw'],
            input_message_content=InputTextMessageContent(
                __(
                    'Drawing {number} card',
                    'Drawing {number} cards',
                    n,
                    multi=player.game.translate,
                ).format(number=n)
            ),
        )
    )


def add_gameinfo(game: Game, results: list[InlineQueryResult]) -> None:
    """Add option to show game info"""

    results.append(
        Sticker(
            "gameinfo",
            sticker_file_id=c.STICKERS['option_info'],
            input_message_content=game_info(game),
        )
    )


def add_pass(results: list[InlineQueryResult], game: Game) -> None:
    """Add option to pass"""
    results.append(
        Sticker(
            "pass",
            sticker_file_id=c.STICKERS['option_pass'],
            input_message_content=InputTextMessageContent(
                __('Pass', multi=game.translate)
            ),
        )
    )


def add_call_bluff(results: list[InlineQueryResult], game: Game) -> None:
    """Add option to call a bluff"""
    results.append(
        Sticker(
            "call_bluff",
            sticker_file_id=c.STICKERS['option_bluff'],
            input_message_content=InputTextMessageContent(
                __("I'm calling your bluff!", multi=game.translate)
            ),
        )
    )


INVISIBLE_CHAR = "\u2062"  # U+2062 Invisible Times for hidden link preview anchor


def _card_played_text(card: Card) -> str:
    return "Card Played: {card}".format(
        card=repr(card)
        .replace('Draw Four', '+4')
        .replace('Draw', '+2')
        .replace('Colorchooser', 'Color Chooser')
    )


def _card_link_preview_content(card: Card) -> InputTextMessageContent:
    preview_url = c.link_preview_url(card)
    text = (
        f'<a href="{preview_url}">{INVISIBLE_CHAR}</a>'
        f'{html.escape(_card_played_text(card))}'
    )
    return InputTextMessageContent(
        message_text=text,
        parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(
            is_disabled=False,
            url=preview_url,
            prefer_large_media=True,
        ),
    )


def add_card(
    game: Game,
    card: Card,
    results: list[InlineQueryResult],
    can_play: bool,
    link_preview: bool = False,
) -> None:
    """Add an option that represents a card"""

    if can_play:
        if game.mode == "text":
            results.append(
                Sticker(
                    str(card),
                    sticker_file_id=c.STICKERS[str(card)],
                    input_message_content=InputTextMessageContent(
                        _card_played_text(card)
                    ),
                )
            )
        elif link_preview:
            results.append(
                Sticker(
                    str(card),
                    sticker_file_id=c.STICKERS[str(card)],
                    input_message_content=_card_link_preview_content(card),
                )
            )
        else:
            results.append(Sticker(str(card), sticker_file_id=c.STICKERS[str(card)]))
    else:
        results.append(
            Sticker(
                str(uuid4()),
                sticker_file_id=c.STICKERS_GREY[str(card)],
                input_message_content=game_info(game),
            )
        )


def game_info(game: Game) -> InputTextMessageContent:
    players = player_list(game)
    assert game.current_player is not None
    return InputTextMessageContent(
        _("Current player: {name}").format(name=display_name(game.current_player.user))
        + "\n"
        + _("Last card: {card}").format(card=repr(game.last_card))
        + "\n"
        + _("Player: {player_list}", "Players: {player_list}", len(players)).format(
            player_list=" -> ".join(players)
        )
    )
