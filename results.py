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
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResult,
    InlineQueryResultArticle,
    InputTextMessageContent,
)
from telegram import (
    InlineQueryResultCachedSticker as Sticker,
)
from telegram.constants import ParseMode

import card as c
from internationalization import _, __, locale_stack, user_locale_code
from utils import display_color, display_color_group, display_name, player_mention_html

if TYPE_CHECKING:
    from card import Card
    from game import Game
    from player import Player


def _mention_next_player(
    action: str, text: str, following: Player
) -> tuple[str, InputTextMessageContent]:
    """Keep the mention and the ID used to check it on selection together."""
    user = following.user
    content = InputTextMessageContent(
        f'{html.escape(text)} → {player_mention_html(user)}', parse_mode=ParseMode.HTML
    )
    return f'{action}@{user.id}', content


def add_choose_color(
    results: list[InlineQueryResult], game: Game, *, inline_prompt: bool
) -> None:
    """Each color choice hands the turn to the next player."""
    assert game.current_player is not None
    following = game.current_player.next
    keyboard = choice_keyboard(following) if inline_prompt else None
    for color in c.COLORS:
        text = display_color_group(color, game)
        if inline_prompt:
            result_id, content = _mention_next_player(color, text, following)
        else:
            result_id, content = color, InputTextMessageContent(text)
        results.append(
            InlineQueryResultArticle(
                id=result_id,
                title=_("Choose Color"),
                description=display_color(color),
                input_message_content=content,
                reply_markup=keyboard,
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


def color_callback(game: Game, color: str) -> str:
    return f'color:{game.id}:{game.color_choice_number}:{color}'


def choice_keyboard(
    player: Player, *, after_draw: bool = False
) -> InlineKeyboardMarkup:
    """Open this player's hand, whether the prompt is inline or sent by the bot."""
    game = player.game
    user = player.user
    choosing_color = game.choosing_color and player is game.current_player
    with locale_stack([user_locale_code(user.id)]):
        if choosing_color:
            label = _("{name}, choose a color!")
        elif after_draw:
            label = _("{name}, play or pass!")
        else:
            label = _("{name}, your turn!")
        button = InlineKeyboardButton(
            text=label.format(name=user.first_name),
            switch_inline_query_current_chat=game.id,
        )
        rows = [[button]]
        if choosing_color:
            colors = [
                InlineKeyboardButton(
                    display_color(color), callback_data=color_callback(game, color)
                )
                for color in c.COLORS
            ]
            rows.extend([colors[:2], colors[2:]])
    return InlineKeyboardMarkup(rows)


def add_draw_or_pass(
    player: Player, results: list[InlineQueryResult], *, inline_prompt: bool
) -> None:
    """Include the turn prompt on the player's draw or pass message."""
    game = player.game
    if player.drew:
        action = 'pass'
        text = __('Pass', multi=game.translate)
    else:
        action = 'draw'
        n = game.draw_counter or 1
        text = __(
            'Drawing {number} card',
            'Drawing {number} cards',
            n,
            multi=game.translate,
        ).format(number=n)

    following = player.next if player.drew or game.draw_counter else player
    if not inline_prompt:
        result_id, content = action, InputTextMessageContent(text)
    elif following is not player:
        result_id, content = _mention_next_player(action, text, following)
    else:
        result_id = f'{action}@{player.user.id}'
        content = InputTextMessageContent(text)

    results.append(
        Sticker(
            result_id,
            sticker_file_id=c.STICKERS[f'option_{action}'],
            input_message_content=content,
            reply_markup=choice_keyboard(following, after_draw=following is player)
            if inline_prompt
            else None,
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


# bot_<card>@<user> records both the delivery choice and the mention shown
# in the inline message. Either can change while the hand is open.
BOT_STICKER_PREFIX = 'bot_'


def add_card(
    game: Game,
    card: Card,
    results: list[InlineQueryResult],
    can_play: bool,
    bot_stickers: bool = False,
    inline_prompt: bool = False,
) -> None:
    """Add an option that represents a card"""

    if not can_play:
        results.append(
            Sticker(
                str(uuid4()),
                sticker_file_id=c.STICKERS_GREY[str(card)],
                input_message_content=game_info(game),
            )
        )
        return

    card_id = str(card)
    result_id = card_id
    content = None
    if game.mode == 'text' or bot_stickers:
        name = (
            repr(card)
            .replace('Draw Four', '+4')
            .replace('Draw', '+2')
            .replace('Colorchooser', 'Color Chooser')
        )
        if game.mode == 'text':
            content = InputTextMessageContent(f"Card Played: {name}")
        else:
            assert game.current_player is not None
            following = (
                game.current_player.next_player_after(card) if inline_prompt else None
            )
            result_id = BOT_STICKER_PREFIX + card_id
            if following is game.current_player:
                # The sticker still needs a button, but no one needs to ping themselves.
                result_id += f'@{following.user.id}'
                content = InputTextMessageContent(name)
            elif following is not None:
                result_id, content = _mention_next_player(result_id, name, following)
            else:
                content = InputTextMessageContent(name)

    results.append(
        Sticker(
            result_id,
            sticker_file_id=c.STICKERS[card_id],
            input_message_content=content,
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
