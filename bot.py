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

import asyncio
import html
import logging
import os
from datetime import datetime
from logging.handlers import RotatingFileHandler
from typing import TYPE_CHECKING, Any

from pony.orm import db_session
from telegram import (
    Bot,
    BotCommand,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultsButton,
    Message,
    Update,
    User,
)
from telegram.constants import InlineQueryLimit, ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChosenInlineResultHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

import card as c
import debug_commands
import load_stats
import settings
import simple_commands
from actions import (
    IDLE_SWEEP_INTERVAL,
    announce,
    clear_color_keyboard,
    deck_messages,
    do_call_bluff,
    do_draw,
    do_play_card,
    do_skip,
    end_game,
    end_idle_games,
    is_action_allowed,
    random_color_messages,
    start_player_countdown,
)
from config import (
    DEBUG_COMMANDS,
    DEFAULT_GAMEMODE,
    IDLE_GAME_TIMEOUT,
    LOG_FILE,
    LOG_LEVEL,
    MAX_PLAYERS,
    MIN_PLAYERS,
    STALE_GAME_TIMEOUT,
    STATS_INTERVAL,
    WAITING_TIME,
)
from errors import (
    AlreadyJoinedError,
    DeckEmptyError,
    GameAlreadyRunningError,
    GameFullError,
    LobbyClosedError,
    NoGameInChatError,
    NotEnoughPlayersError,
)
from internationalization import (
    _,
    __,
    game_locale_stack,
    game_locales,
    locale_stack,
    user_locale,
)
from result_id import PSEUDO_GAME_ID, decode_result_id, encode_results_list
from results import (
    BOT_STICKER_PREFIX,
    add_call_bluff,
    add_card,
    add_choose_color,
    add_draw_or_pass,
    add_gameinfo,
    add_mode_classic,
    add_mode_fast,
    add_mode_text,
    add_mode_wild,
    add_no_game,
    add_not_started,
    add_other_cards,
    choice_keyboard,
    color_callback,
)
from shared_vars import application, gm, update_processor
from simple_commands import help_handler
from start_bot import start_bot
from topic import Topic
from uno_update_processor import topic_id
from user_setting import user_bot_stickers
from utils import (
    answer_async,
    display_color_group,
    display_name,
    drain_background_tasks,
    error,
    fire_and_forget,
    game_is_running,
    log_name,
    player_mention_html,
    safe_call,
    send_async,
    user_is_creator,
    user_is_creator_or_admin,
)

if TYPE_CHECKING:
    from game import Game
    from player import Player

logger = logging.getLogger(__name__)


GAME_MODES = ('classic', 'fast', 'wild', 'text')


def get_thread_id(update: Update) -> int | None:
    """The forum topic the update's message was sent in, or None."""
    return topic_id(update.effective_message)


def topic_name(message: Message) -> str | None:
    """The name of the forum topic a message was sent in, or None.

    A renamed topic's name is in the database. Otherwise it comes from the
    topic's creation message, which messages in a topic that reply to nothing
    else carry as ``reply_to_message``.
    """
    thread_id = topic_id(message)
    if thread_id is None:
        return None
    with db_session:
        topic: Topic | None = Topic.get(chat_id=message.chat.id, thread_id=thread_id)
        if topic is not None:
            return topic.name
    created = getattr(message.reply_to_message, 'forum_topic_created', None)
    return created.name if created is not None else None


async def send_turn_prompt(
    bot: Bot, game: Game, *, mention: bool, color: str | None = None
) -> None:
    assert game.current_player is not None
    user = game.current_player.user
    if game.choosing_color:
        template = __("{name}, choose a color!", multi=game.translate)
    else:
        template = __("Next player: {name}", multi=game.translate)
    if mention:
        text = html.escape(template).format(name=player_mention_html(user))
    else:
        text = template.format(name=display_name(user))
    if color is not None:
        text = html.escape(display_color_group(color, game)) + '\n' + text
    message = await send_async(
        bot,
        game.chat.id,
        text=text,
        parse_mode=ParseMode.HTML if mention else None,
        reply_markup=choice_keyboard(
            game.current_player, after_draw=game.current_player.drew
        ),
        message_thread_id=game.thread_id,
    )
    if game.choosing_color and message is not None:
        game.color_message_id = message.message_id


async def send_card_sticker(
    bot: Bot, game: Game, card_id: str, reply_markup: InlineKeyboardMarkup | None = None
) -> Message | None:
    return await safe_call(
        bot.send_sticker(
            game.chat.id,
            sticker=c.STICKERS[card_id],
            message_thread_id=game.thread_id,
            reply_markup=reply_markup,
        ),
        game.chat.id,
    )


def _game_in_chat(chat_id: int, thread_id: int | None) -> Game | None:
    """The active game in this ``(chat, thread)`` or ``None``. A user typing
    in General can only act on the General game, never on a topic's game."""
    return gm.game_for_chat_topic(chat_id, thread_id)


@user_locale
async def notify_me(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for /notify_me command, pm people for next game"""
    message = update.message
    assert message is not None
    user = message.from_user
    assert user is not None
    chat_id = message.chat_id
    if message.chat.type == 'private':
        await send_async(
            context.bot,
            chat_id,
            text=_(
                "Send this command in a group to be notified "
                "when a new game is started there."
            ),
        )
    else:
        try:
            gm.remind_dict[chat_id].add(user.id)
        except KeyError:
            gm.remind_dict[chat_id] = {user.id}


async def can_replace_game(game: Game, user: User, bot: Bot, chat: Chat) -> bool:
    """Whether ``user`` may start a new game over ``game``.

    Anyone may replace a lobby that has not started, or a game nobody has
    moved in for STALE_GAME_TIMEOUT seconds. The creator and chat admins
    may replace a game at any time.
    """
    if not game.started:
        return True
    if STALE_GAME_TIMEOUT and game.idle_seconds() >= STALE_GAME_TIMEOUT:
        return True
    return await user_is_creator_or_admin(user, game, bot, chat)


@user_locale
async def new_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /new command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)

    if chat.type == 'private':
        await help_handler(update, context)
        return

    existing = gm.game_for_chat_topic(chat.id, thread_id)
    if existing is not None and existing.players:
        if not await can_replace_game(existing, user, context.bot, chat):
            await send_async(
                context.bot,
                chat.id,
                text=_(
                    "There is already a game in this chat. "
                    "End it with /kill before starting a new one."
                ),
                message_thread_id=thread_id,
            )
            return
        end_game(existing, f"replaced by /new from {log_name(user)}")
        await send_async(
            context.bot,
            chat.id,
            text=__("Game ended!", multi=existing.translate),
            message_thread_id=thread_id,
        )
        clear_color_keyboard(context.bot, existing)

    try:
        game = gm.new_game(chat, thread_id=thread_id)
    except GameAlreadyRunningError:
        await send_async(
            context.bot,
            chat.id,
            text=_(
                "There is already a game in this chat. "
                "End it with /kill before starting a new one."
            ),
            message_thread_id=thread_id,
        )
        return
    game.topic_name = topic_name(message)
    game.starter = user
    game.owner.append(user.id)
    game.mode = DEFAULT_GAMEMODE
    logger.info("%s: created by %s", game, log_name(user))

    # Subscribers are told once the game exists. The DMs go out in the
    # background so this handler does not hold the chat's lock for them.
    reminder = _("A new game has been started in {title}").format(
        title=game_title(game)
    )
    for user_id in gm.remind_dict.pop(chat.id, ()):
        fire_and_forget(send_async(context.bot, user_id, text=reminder))

    sent = await send_async(
        context.bot,
        chat.id,
        text=lobby_text(game),
        reply_markup=mode_keyboard(game),
        message_thread_id=thread_id,
    )
    if sent is not None:
        game.lobby_message_id = sent.message_id


def mode_name(mode: str) -> str:
    if mode == 'classic':
        return _("🎻 Classic")
    if mode == 'fast':
        return _("🚀 Sanic")
    if mode == 'wild':
        return _("🐉 Wild")
    if mode == 'text':
        return _("✍️ Text")
    return mode


def lobby_text(game: Game) -> str:
    text = (
        _("Created a new game! Join the game with /join and start the game with /start")
        + "\n\n"
        + _("Game mode: {mode}").format(mode=mode_name(game.mode))
    )
    if not game.started:
        text += "\n" + _("The game creator can change it before /start.")
    return text


def mode_keyboard(game: Game) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(mode_name(mode), callback_data=f'mode:{game.id}:{mode}')
        for mode in GAME_MODES
    ]
    return InlineKeyboardMarkup([buttons[:2], buttons[2:]])


async def set_game_mode(bot: Bot, game: Game, mode: str) -> None:
    """Change the mode of a lobby, announce it and update the /new reply."""
    game.set_mode(mode)
    logger.info("%s: mode set to %s", game, mode)
    await send_async(
        bot,
        game.chat.id,
        text=__("Gamemode changed to {mode}", multi=game.translate).format(
            mode=mode_name(mode)
        ),
        message_thread_id=game.thread_id,
    )
    if game.lobby_message_id is not None:
        await safe_call(
            bot.edit_message_text(
                chat_id=game.chat.id,
                message_id=game.lobby_message_id,
                text=lobby_text(game),
                reply_markup=mode_keyboard(game),
            ),
            game.chat.id,
        )


@game_locales
@user_locale
async def change_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the mode buttons under the /new reply"""
    query = update.callback_query
    assert query is not None and query.data is not None
    _prefix, game_id, mode = query.data.split(':')
    game = gm.game_by_id(game_id)

    if game is None or game.started:
        if game is None:
            text = _("This game has already ended.")
        else:
            text = _("The game has already started")
        await safe_call(
            context.bot.answer_callback_query(query.id, text=text, show_alert=True)
        )
        message = query.message
        if message is not None:
            await safe_call(
                context.bot.edit_message_reply_markup(
                    chat_id=message.chat.id,
                    message_id=message.message_id,
                    reply_markup=None,
                ),
                message.chat.id,
            )
        return

    if not user_is_creator(query.from_user, game):
        await safe_call(
            context.bot.answer_callback_query(
                query.id,
                text=_("Only the game creator can change the game mode."),
                show_alert=True,
            )
        )
        return

    await safe_call(context.bot.answer_callback_query(query.id))
    if mode in GAME_MODES and mode != game.mode:
        load_stats.feature_counts['mode button'] += 1
        await set_game_mode(context.bot, game, mode)


@game_locales
@user_locale
async def choose_color(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Pick a color without reopening the inline hand."""
    query = update.callback_query
    assert query is not None and query.data is not None
    chat = update.effective_chat
    game = _game_in_chat(chat.id, get_thread_id(update)) if chat else None
    color = query.data.rsplit(':', 1)[-1]
    if (
        game is None
        or game.current_player is None
        or color not in c.COLORS
        or query.data != color_callback(game, color)
        or not is_action_allowed(game, game.current_player, color)
    ):
        await safe_call(
            context.bot.answer_callback_query(
                query.id, text=_("This color choice has expired.")
            )
        )
        return

    player = game.current_player
    if player.user.id != query.from_user.id:
        text = _("Only {name} can choose a color.").format(name=player.user.first_name)
        await safe_call(context.bot.answer_callback_query(query.id, text=text))
        return

    player.anti_cheat += 1
    load_stats.feature_counts['color button'] += 1
    game.choose_color(color)
    start_player_countdown(game, context.job_queue)
    await asyncio.gather(
        safe_call(context.bot.answer_callback_query(query.id)),
        send_turn_prompt(context.bot, game, mention=True, color=color),
    )
    clear_color_keyboard(context.bot, game)


@user_locale
async def kill_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /kill command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if message.chat.type == 'private':
        await help_handler(update, context)
        return

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("There is no running game in this chat."),
            message_thread_id=thread_id,
        )
        return

    if await user_is_creator_or_admin(user, game, context.bot, chat):
        end_game(game, f"killed by {log_name(user)}")
        await send_async(
            context.bot,
            chat.id,
            text=__("Game ended!", multi=game.translate),
            message_thread_id=game.thread_id,
        )
        clear_color_keyboard(context.bot, game)

    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )


@user_locale
async def join_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /join command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)

    if message.chat.type == 'private':
        await help_handler(update, context)
        return

    game = _game_in_chat(chat.id, thread_id)
    decks_before = game.deck.decks if game else 0
    try:
        gm.join_game(user, chat, thread_id=thread_id)

    except LobbyClosedError:
        game = _game_in_chat(chat.id, thread_id)
        await send_async(
            context.bot,
            chat.id,
            text=_("The lobby is closed"),
            message_thread_id=game.thread_id if game else thread_id,
        )
        return

    except NoGameInChatError:
        await send_async(
            context.bot,
            chat.id,
            text=_("No game is running at the moment. Create a new game with /new"),
            reply_to_message_id=message.message_id,
            message_thread_id=thread_id,
        )
        return

    except AlreadyJoinedError:
        game = _game_in_chat(chat.id, thread_id)
        await send_async(
            context.bot,
            chat.id,
            text=_("You already joined the game. Start the game with /start"),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id if game else thread_id,
        )
        return

    except DeckEmptyError:
        game = _game_in_chat(chat.id, thread_id)
        logger.info("%s: %s could not join, no more cards", game, log_name(user))
        await send_async(
            context.bot,
            chat.id,
            text=_(
                "There are not enough cards left in the deck for new players to join."
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id if game else thread_id,
        )
        return

    except GameFullError:
        game = _game_in_chat(chat.id, thread_id)
        await send_async(
            context.bot,
            chat.id,
            text=_("The game is full. At most {max} players can join.").format(
                max=MAX_PLAYERS
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id if game else thread_id,
        )
        return

    # Success — confirm in the topic of the game the player just joined
    player = gm.player_for_user_in_chat(user, chat, thread_id=thread_id)
    game_thread = player.game.thread_id if player else thread_id
    if player:
        logger.info("%s: %s joined", player.game, log_name(player.user))
    await send_async(
        context.bot,
        chat.id,
        text=_("Joined the game"),
        reply_to_message_id=message.message_id,
        message_thread_id=game_thread,
    )
    if player:
        with locale_stack(game_locale_stack(player.game)):
            notices = deck_messages(player.game, decks_before)
        for notice in notices:
            await send_async(
                context.bot, chat.id, text=notice, message_thread_id=game_thread
            )


@user_locale
async def leave_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /leave command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)

    player = gm.player_for_user_in_chat(user, chat, thread_id=thread_id)

    if player is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("You are not playing in a game in this group."),
            reply_to_message_id=message.message_id,
            message_thread_id=thread_id,
        )
        return

    game = player.game
    was_current = player is game.current_player
    was_choosing = was_current and game.choosing_color

    try:
        gm.leave_game(user, chat, thread_id=thread_id)

    except NoGameInChatError:
        await send_async(
            context.bot,
            chat.id,
            text=_("You are not playing in a game in this group."),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return

    except NotEnoughPlayersError:
        end_game(game, f"{log_name(user)} left")
        await send_async(
            context.bot,
            chat.id,
            text=__("Game ended!", multi=game.translate),
            message_thread_id=game.thread_id,
        )
        clear_color_keyboard(context.bot, game)
        return

    logger.info("%s: %s left", game, log_name(user))

    if game.started and was_current:
        start_player_countdown(game, context.job_queue)

    if game.started:
        assert game.current_player is not None
        await announce(context.bot, game, random_color_messages(game, was_choosing))
        await send_async(
            context.bot,
            chat.id,
            text=__("Okay. Next Player: {name}", multi=game.translate).format(
                name=display_name(game.current_player.user)
            ),
            reply_markup=choice_keyboard(game.current_player) if was_current else None,
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        if was_choosing:
            clear_color_keyboard(context.bot, game)
    else:
        await send_async(
            context.bot,
            chat.id,
            text=__(
                "{name} left the game before it started.", multi=game.translate
            ).format(name=display_name(user)),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )


@user_locale
async def kick_player(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /kick command"""
    message = update.message
    assert message is not None

    if message.chat.type == 'private':
        await help_handler(update, context)
        return

    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("No game is running at the moment. Create a new game with /new"),
            reply_to_message_id=message.message_id,
            message_thread_id=thread_id,
        )
        return

    if not game.started:
        await send_async(
            context.bot,
            chat.id,
            text=_(
                "The game is not started yet. "
                "Join the game with /join and start the game with /start"
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return

    if await user_is_creator_or_admin(user, game, context.bot, chat):
        reply = message.reply_to_message
        # In a forum topic every plain message carries the topic's creation
        # message as reply_to_message; that is not a reply to a player.
        if (
            reply is not None
            and reply.forum_topic_created is None
            and reply.from_user is not None
        ):
            kicked = reply.from_user
            kicked_player = gm.player_for_user_in_chat(
                kicked, chat, thread_id=thread_id
            )
            was_current = kicked_player is game.current_player
            was_choosing = was_current and game.choosing_color

            try:
                gm.leave_game(kicked, chat, thread_id=thread_id)

            except NoGameInChatError:
                await send_async(
                    context.bot,
                    chat.id,
                    text=_("Player {name} is not found in the current game.").format(
                        name=display_name(kicked)
                    ),
                    reply_to_message_id=message.message_id,
                    message_thread_id=game.thread_id,
                )
                return

            except NotEnoughPlayersError:
                end_game(game, f"{log_name(kicked)} was kicked by {log_name(user)}")
                await send_async(
                    context.bot,
                    chat.id,
                    text=_("{0} was kicked by {1}").format(
                        display_name(kicked), display_name(user)
                    ),
                    message_thread_id=game.thread_id,
                )
                await send_async(
                    context.bot,
                    chat.id,
                    text=__("Game ended!", multi=game.translate),
                    message_thread_id=game.thread_id,
                )
                clear_color_keyboard(context.bot, game)
                return

            logger.info(
                "%s: %s was kicked by %s", game, log_name(kicked), log_name(user)
            )
            if was_current:
                start_player_countdown(game, context.job_queue)

            await send_async(
                context.bot,
                chat.id,
                text=_("{0} was kicked by {1}").format(
                    display_name(kicked), display_name(user)
                ),
                message_thread_id=game.thread_id,
            )
            await announce(context.bot, game, random_color_messages(game, was_choosing))

        else:
            await send_async(
                context.bot,
                chat.id,
                text=_(
                    "Please reply to the person you want to kick and type /kick again."
                ),
                reply_to_message_id=message.message_id,
                message_thread_id=game.thread_id,
            )
            return

        assert game.current_player is not None
        await send_async(
            context.bot,
            chat.id,
            text=__("Okay. Next Player: {name}", multi=game.translate).format(
                name=display_name(game.current_player.user)
            ),
            reply_markup=choice_keyboard(game.current_player) if was_current else None,
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        if was_choosing:
            clear_color_keyboard(context.bot, game)

    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )


def game_title(game: Game) -> str:
    """Chat title of a game, with the topic when it lives in one."""
    if game.thread_id is None:
        return game.chat.title or ''
    if game.topic_name is None:
        return _("{group} (topic {topic})").format(
            group=game.chat.title, topic=game.thread_id
        )
    return f"{game.chat.title} › {game.topic_name}"


@user_locale
async def select_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for callback queries to select the current game"""
    query = update.callback_query
    assert query is not None
    user_id = query.from_user.id

    game = gm.game_by_id(query.data) if query.data else None
    player = None
    if game is not None:
        for candidate in gm.userid_players.get(user_id, []):
            if candidate.game is game:
                player = candidate
                break

    if player is None:
        await safe_call(
            context.bot.answer_callback_query(
                query.id, text=_("Game not found."), show_alert=True
            )
        )
        return

    gm.userid_current[user_id] = player
    assert game is not None

    back = [
        [InlineKeyboardButton(text=_("Back to last group"), switch_inline_query='')]
    ]
    await safe_call(
        context.bot.answer_callback_query(
            query.id,
            text=_("Please switch to the group you selected!"),
            show_alert=False,
        )
    )

    # The message with the game list may have been deleted, or be too old
    # for Telegram to show it to bots.
    assert query.message is not None
    chat_id = query.message.chat.id
    await safe_call(
        context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=query.message.message_id,
            text=_(
                "Selected group: {group}\n"
                "<b>Make sure that you switch to the correct "
                "group!</b>"
            ).format(group=html.escape(game_title(game))),
            reply_markup=InlineKeyboardMarkup(back),
            parse_mode=ParseMode.HTML,
        ),
        chat_id,
    )


async def status_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Remove a user who left the group from every game in the chat.

    Telegram only says the user left the group, not which topics they were
    playing in. The update processor runs this update without a key, so each
    affected game is handled under its own lock, one game at a time.
    """
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.left_chat_member
    if user is None:
        return

    # Right after a group became a supergroup, its games may not have moved
    # to the new id yet.
    chat_ids = dict.fromkeys((chat.id, update_processor.lock_chat_id(chat.id)))
    affected = [
        game
        for chat_id in chat_ids
        for game in gm.games_in_chat(chat_id)
        if any(p.user.id == user.id for p in game.players)
    ]

    for game in affected:
        async with update_processor.serialized((chat.id, game.thread_id)):
            # The game may have ended or been replaced while another topic
            # was being handled.
            if not game_is_running(game):
                continue
            with locale_stack(game_locale_stack(game)):
                await remove_departed_player(context, game, user)


async def topic_edited(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Save a renamed topic's name, for its running game and later ones."""
    message = update.message
    assert message is not None
    assert message.forum_topic_edited is not None
    name = message.forum_topic_edited.name
    thread_id = topic_id(message)
    # Games in General use the chat title. A missing name means only the
    # icon changed.
    if name is None or thread_id is None:
        return
    chat_id = message.chat.id
    with db_session:
        topic: Topic | None = Topic.get(chat_id=chat_id, thread_id=thread_id)
        if topic is None:
            Topic(chat_id=chat_id, thread_id=thread_id, name=name)
        else:
            topic.name = name
    game = gm.game_for_chat_topic(chat_id, thread_id)
    if game is not None:
        game.topic_name = name


async def chat_migrated(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Move the games of a group that became a supergroup to its new id.

    Telegram sends one message in the old group (migrate_to_chat_id) and one
    in the supergroup (migrate_from_chat_id). Both run under the old group's
    lock (see UnoUpdateProcessor), and whichever comes first moves the games.
    """
    message = update.message
    assert message is not None
    if message.migrate_to_chat_id is not None:
        old_id = message.chat.id
        new_chat = Chat(
            message.migrate_to_chat_id, Chat.SUPERGROUP, title=message.chat.title
        )
        new_chat.set_bot(context.bot)
    else:
        old_id = message.migrate_from_chat_id
        assert old_id is not None
        new_chat = message.chat

    games = gm.games_in_chat(old_id)
    stuck = gm.move_chat(old_id, new_chat)
    for game in games:
        if game in stuck:
            logger.info(
                "%s: ended, the supergroup %s already has a game", game, new_chat.id
            )
            gm.end_game(game)
        else:
            logger.info(
                "%s: moved from chat %s, the group became a supergroup", game, old_id
            )


async def remove_departed_player(
    context: ContextTypes.DEFAULT_TYPE, game: Game, user: User
) -> None:
    """Take ``user`` out of ``game`` and announce it. Runs under the game's lock."""
    chat = game.chat
    player = gm.player_for_user_in_chat(user, chat, thread_id=game.thread_id)
    if player is None:
        return
    was_current = player is game.current_player
    was_choosing = was_current and game.choosing_color

    try:
        gm.leave_game(user, chat, thread_id=game.thread_id)
    except NoGameInChatError:
        return
    except NotEnoughPlayersError:
        end_game(game, f"{log_name(user)} left the group")
        await send_async(
            context.bot,
            chat.id,
            text=__("Game ended!", multi=game.translate),
            message_thread_id=game.thread_id,
        )
        clear_color_keyboard(context.bot, game)
        return

    logger.info("%s: %s left the group and was removed", game, log_name(user))
    messages = [
        __("Removing {name} from the game", multi=game.translate).format(
            name=display_name(user)
        )
    ] + random_color_messages(game, was_choosing)
    if game.started and was_current:
        start_player_countdown(game, context.job_queue)
    await announce(
        context.bot, game, messages, prompt_next=game.started and was_current
    )
    if was_choosing:
        clear_color_keyboard(context.bot, game)


@game_locales
@user_locale
async def start_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /start command"""
    message = update.message
    assert message is not None

    if message.chat.type != 'private':
        chat = message.chat
        thread_id = get_thread_id(update)
        game = _game_in_chat(chat.id, thread_id)

        if game is None:
            await send_async(
                context.bot,
                chat.id,
                text=_(
                    "There is no game running in this chat. Create a new one with /new"
                ),
                message_thread_id=thread_id,
            )
            return

        if game.started:
            await send_async(
                context.bot,
                chat.id,
                text=_("The game has already started"),
                message_thread_id=game.thread_id,
            )

        elif len(game.players) < MIN_PLAYERS:
            await send_async(
                context.bot,
                chat.id,
                text=__(
                    "At least {minplayers} players must /join the game "
                    "before you can start it",
                    multi=game.translate,
                ).format(minplayers=MIN_PLAYERS),
                message_thread_id=game.thread_id,
            )

        else:
            # Starting a game
            game.start()

            for player in game.players:
                player.draw_first_hand()
            logger.info(
                "%s: started in %s mode with %d players",
                game,
                game.mode,
                len(game.players),
            )

            # Arm the timer before any send, so a failed send cannot leave
            # a started game without one.
            start_player_countdown(game, context.job_queue)

            # Drop the mode buttons and the hint from the /new reply.
            if game.lobby_message_id is not None:
                fire_and_forget(
                    safe_call(
                        context.bot.edit_message_text(
                            chat_id=chat.id,
                            message_id=game.lobby_message_id,
                            text=lobby_text(game),
                            reply_markup=None,
                        ),
                        chat.id,
                    )
                )

            assert game.current_player is not None
            first_message = __(
                "First player: {name}\n"
                "Use /close to stop people from joining the game.\n"
                "Enable multi-translations with /enable_translations",
                multi=game.translate,
            ).format(name=display_name(game.current_player.user))
            if game.deck.decks > 1:
                first_message = (
                    __(
                        "{decks} decks are in play for this many players.",
                        multi=game.translate,
                    ).format(decks=game.deck.decks)
                    + "\n"
                    + first_message
                )

            await send_card_sticker(context.bot, game, str(game.last_card))

            await send_async(
                context.bot,
                chat.id,
                text=first_message,
                reply_markup=choice_keyboard(game.current_player),
                message_thread_id=game.thread_id,
            )

    elif context.args and context.args[0] == 'select':
        assert message.from_user is not None
        user_id = message.from_user.id
        players = gm.userid_players.get(user_id, [])

        if not players:
            await send_async(
                context.bot,
                message.chat_id,
                text=_(
                    'Not playing right now. Use /new to '
                    'start a game or /join to join the '
                    'current game in this group'
                ),
            )
            return

        groups = []
        for player in players:
            title = game_title(player.game)

            if player is gm.userid_current.get(user_id):
                title = f'▶️ {title}'

            groups.append(
                [InlineKeyboardButton(text=title, callback_data=player.game.id)]
            )

        await send_async(
            context.bot,
            message.chat_id,
            text=_('Please select the group you want to play in.'),
            reply_markup=InlineKeyboardMarkup(groups),
        )

    else:
        await help_handler(update, context)


@user_locale
async def close_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /close command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("There is no running game in this chat."),
            message_thread_id=thread_id,
        )
        return

    if user.id in game.owner:
        game.open = False
        await send_async(
            context.bot,
            chat.id,
            text=_("Closed the lobby. No more players can join this game."),
            message_thread_id=game.thread_id,
        )
        return

    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return


@user_locale
async def open_game(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /open command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("There is no running game in this chat."),
            message_thread_id=thread_id,
        )
        return

    if user.id in game.owner:
        game.open = True
        await send_async(
            context.bot,
            chat.id,
            text=_("Opened the lobby. New players may /join the game."),
            message_thread_id=game.thread_id,
        )
        return
    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return


@user_locale
async def enable_translations(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handler for the /enable_translations command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("There is no running game in this chat."),
            message_thread_id=thread_id,
        )
        return

    if user.id in game.owner:
        game.translate = True
        await send_async(
            context.bot,
            chat.id,
            text=_("Enabled multi-translations. Disable with /disable_translations"),
            message_thread_id=game.thread_id,
        )
        return

    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return


@user_locale
async def disable_translations(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handler for the /disable_translations command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)
    game = _game_in_chat(chat.id, thread_id)

    if game is None:
        await send_async(
            context.bot,
            chat.id,
            text=_("There is no running game in this chat."),
            message_thread_id=thread_id,
        )
        return

    if user.id in game.owner:
        game.translate = False
        await send_async(
            context.bot,
            chat.id,
            text=_(
                "Disabled multi-translations. "
                "Enable them again with "
                "/enable_translations"
            ),
            message_thread_id=game.thread_id,
        )
        return

    else:
        assert game.starter is not None
        await send_async(
            context.bot,
            chat.id,
            text=_("Only the game creator ({name}) and admin can do that.").format(
                name=game.starter.first_name
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return


@game_locales
@user_locale
async def skip_player(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler for the /skip command"""
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    thread_id = get_thread_id(update)

    player = gm.player_for_user_in_chat(user, chat, thread_id=thread_id)
    if not player:
        await send_async(
            context.bot,
            chat.id,
            text=_("You are not playing in a game in this chat."),
            message_thread_id=thread_id,
        )
        return

    game = player.game

    if not game.started:
        await send_async(
            context.bot,
            chat.id,
            text=_(
                "The game is not started yet. "
                "Join the game with /join and start the game with /start"
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
        return

    skipped_player = game.current_player
    assert skipped_player is not None

    started = skipped_player.turn_started
    now = datetime.now()
    delta = (now - started).seconds

    # You can't skip if the current player still has time left
    # You can skip yourself even if you have time left (you'll still draw)
    if delta < skipped_player.waiting_time and player != skipped_player:
        n = skipped_player.waiting_time - delta
        await send_async(
            context.bot,
            chat.id,
            text=_("Please wait {time} second", "Please wait {time} seconds", n).format(
                time=n
            ),
            reply_to_message_id=message.message_id,
            message_thread_id=game.thread_id,
        )
    else:
        messages = do_skip(player)
        if game_is_running(game):
            start_player_countdown(game, context.job_queue)
        await announce(context.bot, game, messages, prompt_next=True)
        clear_color_keyboard(context.bot, game)


@game_locales
@user_locale
async def reply_to_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handler for inline queries.
    Builds the result list for inline queries and answers to the client.
    """
    results = []
    switch = None

    inline_query = update.inline_query
    assert inline_query is not None
    user = inline_query.from_user
    user_id = user.id
    player = gm.player_for_query(user_id, inline_query.query)
    if player is not None:
        game = player.game
        # A player is in the game, so it has a current player.
        assert game.current_player is not None

        # Telegram supplies a chat type, but no chat or topic ID. A mismatch
        # is conclusive. A matching game ID alone cannot prove the destination.
        wrong_chat = (
            inline_query.chat_type is not None
            and inline_query.chat_type != game.chat.type
        )
        if not wrong_chat:
            gm.userid_current[user_id] = player
        inline_prompt = (
            inline_query.query.strip() == game.id
            and inline_query.chat_type == game.chat.type
        )

        if not game.started:
            if user_is_creator(user, game) and not wrong_chat:
                add_mode_classic(results)
                add_mode_fast(results)
                add_mode_wild(results)
                add_mode_text(results)
            else:
                add_not_started(results)

        elif wrong_chat or player is not game.current_player:
            for card in sorted(player.cards):
                add_card(game, card, results, can_play=False)

        else:
            if game.choosing_color:
                add_choose_color(results, game, inline_prompt=inline_prompt)
                add_other_cards(player, results, game)
            else:
                add_draw_or_pass(player, results, inline_prompt=inline_prompt)

                if game.bluff_target() is not None:
                    add_call_bluff(results, game)

                playable = player.playable_cards()
                added_ids = set()  # Duplicates are not allowed
                hand = []
                for card in sorted(player.cards):
                    hand.append((card, card in playable and str(card) not in added_ids))
                    added_ids.add(str(card))

                # Telegram takes 50 results at a time and asks for more when
                # the player scrolls. Greyed-out cards from the end of the
                # hand move behind the game info (the + 1), so the first 50
                # hold every playable card if they fit.
                excess = len(results) + len(hand) + 1 - InlineQueryLimit.RESULTS
                later = []
                for i in reversed(range(len(hand))):
                    if excess <= 0:
                        break
                    if not hand[i][1]:
                        later.insert(0, hand.pop(i))
                        excess -= 1

                bot_stickers = game.mode != 'text' and user_bot_stickers(user_id)
                for card, can_play in hand:
                    add_card(
                        game,
                        card,
                        results,
                        can_play=can_play,
                        bot_stickers=bot_stickers,
                        inline_prompt=inline_prompt,
                    )

                add_gameinfo(game, results)

                for card, can_play in later:
                    add_card(game, card, results, can_play=False)

        if wrong_chat:
            switch = _("Wrong chat! Your game is in {group}.").format(
                group=game_title(game)
            )
        elif len(gm.userid_players.get(user_id, ())) > 1:
            switch = _('Current game: {game}').format(game=game_title(game))
    else:
        add_no_game(results)

    # Re-encode every result_id as <game_id>:<base_id>:<anti_cheat> so the
    # UpdateProcessor can route ChosenInlineResult updates to the right game
    # lock and process_result can resolve the game directly. Non-game results
    # (no_game sentinel) are tagged with the pseudo game-id 'none' so the
    # decode contract stays uniform.
    if player is not None:
        encode_results_list(
            results, game_id=player.game.id, anti_cheat=player.anti_cheat
        )
    else:
        encode_results_list(results, game_id=PSEUDO_GAME_ID, anti_cheat=0)

    button = None
    if switch:
        button = InlineQueryResultsButton(text=switch, start_parameter='select')
    # PTB sends the page of 50 that ``offset`` names and the number of the
    # next one. The offset comes from the client, so only digits pass.
    offset = inline_query.offset
    await answer_async(
        context.bot,
        inline_query.id,
        results,
        cache_time=0,
        button=button,
        current_offset=offset if offset.isdigit() else '',
    )


@game_locales
@user_locale
async def process_result(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handler for chosen inline results.
    Checks the players actions and acts accordingly.

    Per-game serialization is owned by :class:`UnoUpdateProcessor`; this
    handler runs inside the (chat, thread) lock and must not acquire its own.
    """
    chosen = update.chosen_inline_result
    if chosen is None:
        return
    user = chosen.from_user
    raw_result_id = chosen.result_id

    logger.debug("%s chose result %s", log_name(user), raw_result_id)

    decoded = decode_result_id(raw_result_id)
    if decoded is None:
        # Old-format ID (bot was restarted mid-game) or unknown sentinel.
        return

    base_id = decoded.base_id
    anti_cheat = decoded.anti_cheat

    if base_id in ('hand', 'gameinfo', 'nogame'):
        return

    # The game may have ended, or the user left it, between the inline query
    # and the choice. Telegram does not say which chat the user was typing
    # in, so the only place to say so is a direct message.
    game = gm.game_by_id(decoded.game_id)
    if game is None:
        await send_async(context.bot, user.id, text=_("This game has already ended."))
        return
    player = next((p for p in game.players if p.user.id == user.id), None)
    if player is None:
        await send_async(
            context.bot, user.id, text=_("You are no longer in this game.")
        )
        return
    chat = game.chat

    if base_id.startswith('mode_'):
        mode = base_id[5:]
        if mode not in GAME_MODES or game.started or not user_is_creator(user, game):
            return
        if mode != game.mode:
            load_stats.feature_counts['mode list'] += 1
        await set_game_mode(context.bot, game, mode)
        return
    if len(base_id) == 36:  # UUID-only result (legacy "other cards" placeholder)
        return

    if anti_cheat != player.anti_cheat:
        # A color button can finish the choice while its inline list is
        # still open, so an old color is not a cheat attempt. Its message is
        # already in the chat and can only be edited if it has a button.
        action = base_id.partition('@')[0]
        if anti_cheat < player.anti_cheat and action in c.COLORS:
            logger.info(
                "%s: ignoring late color %s by %s, counter %d instead of %d",
                game,
                action,
                log_name(user),
                anti_cheat,
                player.anti_cheat,
            )
            if chosen.inline_message_id is not None:
                fire_and_forget(
                    safe_call(
                        context.bot.edit_message_text(
                            text=__(
                                "This color choice has expired.", multi=game.translate
                            ),
                            inline_message_id=chosen.inline_message_id,
                        )
                    )
                )
            return
        logger.info(
            "%s: cheat attempt by %s, %s with counter %d instead of %d",
            game,
            log_name(user),
            action,
            anti_cheat,
            player.anti_cheat,
        )
        await send_async(
            context.bot,
            chat.id,
            text=__("Cheat attempt by {name}", multi=game.translate).format(
                name=display_name(player.user)
            ),
            message_thread_id=game.thread_id,
        )
        return

    # Only results carrying a turn prompt record a player ID.
    bot_sticker = base_id.startswith(BOT_STICKER_PREFIX)
    prompted_id = None
    base_id = base_id.removeprefix(BOT_STICKER_PREFIX)
    if '@' in base_id:
        base_id, prompted_id = base_id.split('@', 1)
        if not bot_sticker and base_id not in ('draw', 'pass', *c.COLORS):
            return
    if bot_sticker and (game.mode == 'text' or base_id not in c.STICKERS):
        return

    if not is_action_allowed(game, player, base_id):
        # A result list the client cached, or a move that already happened.
        logger.info(
            "%s: ignoring %s by %s, not a legal move right now",
            game,
            base_id,
            log_name(user),
        )
        return

    player.anti_cheat += 1

    # Apply the whole move before the first await, so no inline query can
    # see a half-applied game state.
    messages = []
    if base_id == 'call_bluff':
        messages += reset_waiting_time(player)
        messages += do_call_bluff(player)
    elif base_id == 'draw':
        messages += reset_waiting_time(player)
        messages += do_draw(player)
    elif base_id == 'pass':
        game.turn()
    elif base_id in c.COLORS:
        load_stats.feature_counts['color list'] += 1
        game.choose_color(base_id)
    else:
        messages += reset_waiting_time(player)
        messages += do_play_card(player, base_id)

    next_player = None
    if game_is_running(game):
        start_player_countdown(game, context.job_queue)
        assert game.current_player is not None
        next_player = game.current_player

    # A changed seating order or failed sticker needs a separate turn prompt.
    prompted = next_player is not None and prompted_id == str(next_player.user.id)
    if bot_sticker:
        sticker = await send_card_sticker(
            context.bot,
            game,
            base_id,
            reply_markup=choice_keyboard(next_player) if prompted else None,
        )
        if sticker is None:
            prompted = False
        elif game.choosing_color and prompted:
            game.color_message_id = sticker.message_id

    await announce(context.bot, game, messages)

    if next_player is not None and not prompted:
        await send_turn_prompt(
            context.bot,
            game,
            mention=prompted_id is not None or bot_sticker or base_id in c.COLORS,
            color=base_id if base_id in c.COLORS and prompted_id is None else None,
        )
    if base_id in c.COLORS:
        clear_color_keyboard(context.bot, game)


def reset_waiting_time(player: Player) -> list[str]:
    """Reset a player's skip timer. Returns the notice to send, if any."""
    if player.waiting_time >= WAITING_TIME:
        return []
    player.waiting_time = WAITING_TIME
    game = player.game
    return [
        __(
            "Waiting time for {name} has been reset to {time} seconds",
            multi=game.translate,
        ).format(name=display_name(player.user), time=WAITING_TIME)
    ]


async def post_init(application: Application[Any, Any, Any, Any, Any, Any]) -> None:
    """Set bot commands and validate configuration on startup"""
    me = await application.bot.get_me()
    logger.info("Running as @%s", me.username)
    if not me.supports_inline_queries:
        logger.warning(
            "Inline mode is NOT enabled for @%s. "
            "Players will not be able to select cards. "
            "Enable it via @BotFather /setinline.",
            me.username,
        )

    await application.bot.set_my_commands(
        [
            BotCommand('new', 'Start a new game'),
            BotCommand('join', 'Join the current game'),
            BotCommand('start', 'Start the game'),
            BotCommand('leave', 'Leave the game you\'re in'),
            BotCommand('close', 'Close the game lobby'),
            BotCommand('open', 'Open the game lobby'),
            BotCommand('kill', 'Terminate the game'),
            BotCommand('kick', 'Kick players out of the game'),
            BotCommand('skip', 'Skip the current player'),
            BotCommand('notify_me', 'Get notified about new games'),
            BotCommand('help', 'How to use this bot?'),
            BotCommand('modes', 'Explanation of game modes'),
            BotCommand('settings', 'Language and other settings'),
            BotCommand('toggle_bot_stickers', 'Switch who sends your card stickers'),
            BotCommand('stats', 'Show statistics'),
            BotCommand('source', 'See source information'),
            BotCommand('news', 'All news about this bot'),
        ]
    )
    load_stats.start(STATS_INTERVAL)


async def post_stop(application: Application[Any, Any, Any, Any, Any, Any]) -> None:
    load_stats.stop()
    await drain_background_tasks()


def setup_logging() -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if LOG_FILE:
        directory = os.path.dirname(LOG_FILE)
        if directory:
            os.makedirs(directory, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding='utf-8'
            )
        )
    logging.basicConfig(
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        level=LOG_LEVEL,
        handlers=handlers,
    )
    # httpx logs every request at INFO, with the bot token in the URL.
    quiet = max(logging.WARNING, logging.getLogger().level)
    for name in ('httpx', 'httpcore', 'apscheduler'):
        logging.getLogger(name).setLevel(quiet)
    # Without retries the rate limiter only logs an ERROR with a traceback
    # for each 429, which safe_call and the error handler log already.
    logging.getLogger('telegram.ext.AIORateLimiter').setLevel(logging.CRITICAL)


def main() -> None:
    setup_logging()

    application.add_handler(InlineQueryHandler(reply_to_query))
    application.add_handler(ChosenInlineResultHandler(process_result))
    application.add_handler(CallbackQueryHandler(change_mode, pattern=r'^mode:'))
    application.add_handler(CallbackQueryHandler(choose_color, pattern=r'^color:'))
    application.add_handler(CallbackQueryHandler(select_game))
    # Handlers read update.message, which is None for edited messages.
    new_msg = filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler('start', start_game, new_msg))
    application.add_handler(CommandHandler('new', new_game, new_msg))
    application.add_handler(CommandHandler('kill', kill_game, new_msg))
    application.add_handler(CommandHandler('join', join_game, new_msg))
    application.add_handler(CommandHandler('leave', leave_game, new_msg))
    application.add_handler(CommandHandler('kick', kick_player, new_msg))
    application.add_handler(CommandHandler('open', open_game, new_msg))
    application.add_handler(CommandHandler('close', close_game, new_msg))
    application.add_handler(
        CommandHandler('enable_translations', enable_translations, new_msg)
    )
    application.add_handler(
        CommandHandler('disable_translations', disable_translations, new_msg)
    )
    application.add_handler(CommandHandler('skip', skip_player, new_msg))
    application.add_handler(CommandHandler('notify_me', notify_me, new_msg))
    simple_commands.register()
    if DEBUG_COMMANDS:
        debug_commands.register()
        logger.warning("Debug commands are on; never use that on a public bot")
    settings.register()
    application.add_handler(
        MessageHandler(new_msg & filters.StatusUpdate.LEFT_CHAT_MEMBER, status_update)
    )
    application.add_handler(
        MessageHandler(new_msg & filters.StatusUpdate.FORUM_TOPIC_EDITED, topic_edited)
    )
    application.add_handler(
        MessageHandler(new_msg & filters.StatusUpdate.MIGRATE, chat_migrated)
    )
    load_stats.register(application, STATS_INTERVAL)
    if IDLE_GAME_TIMEOUT > 0:
        assert application.job_queue is not None
        application.job_queue.run_repeating(
            end_idle_games,
            interval=IDLE_SWEEP_INTERVAL,
            first=IDLE_SWEEP_INTERVAL,
            name='end_idle_games',
        )
    application.add_error_handler(error)
    application.post_init = post_init
    application.post_stop = post_stop

    start_bot(application)


if __name__ == '__main__':
    main()
