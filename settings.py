#!/usr/bin/env python3
# -*- coding: utf-8 -*-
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


from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import CommandHandler, filters, MessageHandler, ContextTypes

from pony.orm import db_session
from utils import send_async
from uno_update_processor import topic_id
from user_setting import UserSetting
from shared_vars import application
from locales import available_locales
from internationalization import _, user_locale, user_locale_code


@user_locale
async def show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.message.chat

    if update.message.chat.type != 'private':
        await send_async(
            context.bot,
            chat.id,
            text=_("Please edit your settings in a private chat with the bot."),
            message_thread_id=topic_id(update.message),
        )
        return

    with db_session:
        us = UserSetting.get(id=update.message.from_user.id)

        if not us:
            us = UserSetting(id=update.message.from_user.id)

        if not us.stats:
            stats = '📊' + ' ' + _("Enable statistics")
        else:
            stats = '❌' + ' ' + _("Delete all statistics")

    kb = [[stats], ['🌍' + ' ' + _("Language")]]
    await send_async(
        context.bot,
        chat.id,
        text='🔧' + ' ' + _("Settings"),
        reply_markup=ReplyKeyboardMarkup(keyboard=kb, one_time_keyboard=True),
        message_thread_id=topic_id(update.message),
    )


@user_locale
async def kb_select(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.message.chat
    user = update.message.from_user
    option = context.match[1]

    if option == '📊':
        with db_session:
            us = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.stats = True
        await send_async(
            context.bot,
            chat.id,
            text=_("Enabled statistics!"),
            message_thread_id=topic_id(update.message),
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
            message_thread_id=topic_id(update.message),
        )

    elif option == '❌':
        with db_session:
            us = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.stats = False
            us.first_places = 0
            us.games_played = 0
            us.cards_played = 0
        await send_async(
            context.bot,
            chat.id,
            text=_("Deleted and disabled statistics!"),
            message_thread_id=topic_id(update.message),
        )


@user_locale
async def locale_select(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.message.chat
    user = update.message.from_user
    option = context.match[1]

    if option in available_locales:
        with db_session:
            us = UserSetting.get(id=user.id) or UserSetting(id=user.id)
            us.lang = option
        user_locale_code.cache_clear()
        _.push(option)
        await send_async(
            context.bot,
            chat.id,
            text=_("Set locale!"),
            message_thread_id=topic_id(update.message),
        )
        _.pop()


def register():
    new_msg = filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler('settings', show_settings, new_msg))
    application.add_handler(
        MessageHandler(
            new_msg & filters.Regex('^([' + '📊' + '🌍' + '❌' + ']) .+$'), kb_select
        )
    )
    application.add_handler(
        MessageHandler(new_msg & filters.Regex(r'^(\w\w_\w\w) - .*'), locale_select)
    )
