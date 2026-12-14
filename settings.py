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


import html

from pony.orm import db_session
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from internationalization import _, user_locale, user_locale_code
from locales import available_locales
from shared_vars import application
from uno_update_processor import topic_id
from user_setting import UserSetting, user_link_preview
from utils import safe_call, send_async


def _link_preview_status_text(enabled: bool) -> str:
    if enabled:
        return _(
            "Enabled link preview! In Classic, Sanic, and Wild modes, "
            "your played cards will now be sent as text with a card "
            "image link preview instead of stickers."
        )
    return _(
        "Disabled link preview! In Classic, Sanic, and Wild modes, "
        "your played cards will now be sent as stickers again."
    )


def _link_preview_prompt_text() -> str:
    return (
        "<b>"
        + html.escape(_("Link Preview instead of sticker"))
        + "</b>\n\n"
        + html.escape(
            _(
                "In Classic, Sanic, and Wild modes, your played cards will be "
                "sent as text with a card image link preview instead of stickers.\n"
                "Tap the button below to toggle."
            )
        )
    )


def _link_preview_keyboard(user_id: int, enabled: bool) -> InlineKeyboardMarkup:
    label = _("Enabled ✅") if enabled else _("Disabled 🚫")
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=f'link_preview:{user_id}')]]
    )


@user_locale
async def toggle_link_preview(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.message
    assert message is not None
    chat = message.chat
    user = message.from_user
    assert user is not None

    enabled = user_link_preview(user.id)
    await send_async(
        context.bot,
        chat.id,
        text=_link_preview_prompt_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=_link_preview_keyboard(user.id, enabled),
        reply_to_message_id=message.message_id,
        message_thread_id=topic_id(message),
    )


@user_locale
async def toggle_link_preview_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    assert query is not None and query.data is not None
    owner_id = int(query.data.split(':', 1)[1])

    if query.from_user.id != owner_id:
        await safe_call(
            context.bot.answer_callback_query(
                query.id,
                text=_("Run /toggle_link_preview to change your own setting."),
                show_alert=True,
            )
        )
        return

    with db_session:
        us: UserSetting = UserSetting.get(id=owner_id) or UserSetting(id=owner_id)
        enabled = not bool(us.link_preview)
        us.link_preview = enabled
    user_link_preview.cache_clear()

    await safe_call(
        context.bot.answer_callback_query(
            query.id,
            text=_("Enabled ✅") if enabled else _("Disabled 🚫"),
        )
    )
    message = query.message
    if message is not None:
        await safe_call(
            context.bot.edit_message_reply_markup(
                chat_id=message.chat.id,
                message_id=message.message_id,
                reply_markup=_link_preview_keyboard(owner_id, enabled),
            ),
            message.chat.id,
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
        us: UserSetting | None = UserSetting.get(id=user.id)

        if not us:
            us = UserSetting(id=user.id)

        if not us.stats:
            stats = '📊' + ' ' + _("Enable statistics")
        else:
            stats = '❌' + ' ' + _("Delete all statistics")

        if not us.link_preview:
            link_preview = '🔗' + ' ' + _("Replace stickers with link preview")
        else:
            link_preview = '🚫' + ' ' + _("Use stickers instead of link preview")

    kb = [[stats], [link_preview], ['🌍' + ' ' + _("Language")]]
    await send_async(
        context.bot,
        chat.id,
        text='🔧' + ' ' + _("Settings"),
        reply_markup=ReplyKeyboardMarkup(keyboard=kb, one_time_keyboard=True),
        message_thread_id=topic_id(message),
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

    elif option == '🔗':
        with db_session:
            us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.link_preview = True
        user_link_preview.cache_clear()
        await send_async(
            context.bot,
            chat.id,
            text=_link_preview_status_text(True),
            message_thread_id=topic_id(message),
        )

    elif option == '🚫':
        with db_session:
            us: UserSetting = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.link_preview = False
        user_link_preview.cache_clear()
        await send_async(
            context.bot,
            chat.id,
            text=_link_preview_status_text(False),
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
        CommandHandler('toggle_link_preview', toggle_link_preview, new_msg)
    )
    application.add_handler(
        CallbackQueryHandler(
            toggle_link_preview_callback, pattern=r'^link_preview:\d+$'
        )
    )
    application.add_handler(
        MessageHandler(
            new_msg
            & filters.Regex('^([' + '📊' + '🌍' + '❌' + '🔗' + '🚫' + ']) .+$'),
            kb_select,
        )
    )
    application.add_handler(
        MessageHandler(new_msg & filters.Regex(r'^(\w\w_\w\w) - .*'), locale_select)
    )
