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


from pony.orm import db_session
from telegram import Bot, Message, ReplyKeyboardMarkup, Update
from telegram.ext import CommandHandler, ContextTypes, MessageHandler, filters

import load_stats
from internationalization import _, user_locale, user_locale_code
from locales import available_locales
from shared_vars import application
from uno_update_processor import topic_id
from user_setting import UserSetting, user_bot_stickers
from utils import send_async


def _settings_keyboard(us: UserSetting) -> ReplyKeyboardMarkup:
    if us.stats:
        stats = '❌ ' + _("Delete all statistics")
    else:
        stats = '📊 ' + _("Enable statistics")
    if us.bot_stickers:
        stickers = '👤 ' + _("Send card stickers myself")
    else:
        stickers = '🤖 ' + _("Let the bot send my card stickers")
    return ReplyKeyboardMarkup(
        [[stats], [stickers], ['🌍 ' + _("Language")]], one_time_keyboard=True
    )


@user_locale
async def show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    assert message is not None
    chat = message.chat

    if message.chat.type != 'private':
        await send_async(
            context.bot,
            chat.id,
            text=_("Please edit your settings in a private chat with the bot."),
            message_thread_id=topic_id(message),
        )
        return

    user = message.from_user
    assert user is not None
    with db_session:
        us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
        keyboard = _settings_keyboard(us)

    await send_async(
        context.bot,
        chat.id,
        text='🔧' + ' ' + _("Settings"),
        reply_markup=keyboard,
        message_thread_id=topic_id(message),
    )


async def _set_bot_stickers(
    bot: Bot, message: Message, enabled: bool, *, refresh_keyboard: bool = False
) -> None:
    user = message.from_user
    assert user is not None
    with db_session:
        us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
        changed = bool(us.bot_stickers) != enabled
        us.bot_stickers = enabled
        keyboard = _settings_keyboard(us) if refresh_keyboard else None
    user_bot_stickers.cache_clear()
    if changed:
        name = 'bot stickers on' if enabled else 'bot stickers off'
        load_stats.feature_counts[name] += 1

    if message.chat.type != 'private':
        text = (
            _("I'll send your card stickers.")
            if enabled
            else _("You'll send your own card stickers.")
        )
    elif enabled:
        text = _(
            "In Classic, Sanic and Wild, you'll play cards as text. "
            "I'll send the matching sticker so it stays out of your recent stickers."
        )
    else:
        text = _(
            "In Classic, Sanic and Wild, you'll send card stickers yourself again."
        )
    await send_async(
        bot,
        message.chat.id,
        text=text,
        reply_markup=keyboard,
        reply_to_message_id=message.message_id
        if message.chat.type != 'private'
        else None,
        message_thread_id=topic_id(message),
    )


@user_locale
async def toggle_bot_stickers(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.message
    assert message is not None and message.from_user is not None
    await _set_bot_stickers(
        context.bot, message, not user_bot_stickers(message.from_user.id)
    )


@user_locale
async def kb_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    assert context.match is not None
    option = context.match[1]

    if option == '📊':
        with db_session:
            us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.stats = True
        await send_async(
            context.bot,
            chat.id,
            text=_("Enabled statistics!"),
            message_thread_id=topic_id(message),
        )

    elif option in ('🤖', '👤'):
        await _set_bot_stickers(
            context.bot, message, option == '🤖', refresh_keyboard=True
        )

    elif option == '🌍':
        kb = [
            [locale + ' - ' + descr]
            for locale, descr in sorted(available_locales.items())
        ]
        await send_async(
            context.bot,
            chat.id,
            text=_("Select locale"),
            reply_markup=ReplyKeyboardMarkup(keyboard=kb, one_time_keyboard=True),
            message_thread_id=topic_id(message),
        )

    elif option == '❌':
        with db_session:
            us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.stats = False
            us.first_places = 0
            us.games_played = 0
            us.cards_played = 0
        await send_async(
            context.bot,
            chat.id,
            text=_("Deleted and disabled statistics!"),
            message_thread_id=topic_id(message),
        )


@user_locale
async def locale_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None
    assert context.match is not None
    option = context.match[1]

    if option in available_locales:
        with db_session:
            us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.lang = option
        user_locale_code.cache_clear()
        _.push(option)
        await send_async(
            context.bot,
            chat.id,
            text=_("Set locale!"),
            message_thread_id=topic_id(message),
        )
        _.pop()


def register() -> None:
    new_msg = filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler('settings', show_settings, new_msg))
    application.add_handler(
        CommandHandler('toggle_bot_stickers', toggle_bot_stickers, new_msg)
    )
    application.add_handler(
        MessageHandler(
            new_msg
            & (
                filters.Regex(r'^([📊🌍❌]) .+$')
                | (filters.ChatType.PRIVATE & filters.Regex(r'^([🤖👤]) .+$'))
            ),
            kb_select,
        )
    )
    application.add_handler(
        MessageHandler(new_msg & filters.Regex(r'^(\w\w_\w\w) - .*'), locale_select)
    )
