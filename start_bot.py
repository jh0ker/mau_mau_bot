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

# Modify this file if you want a different startup sequence, for example using
# a Webhook

from typing import Any

from telegram import Update
from telegram.ext import Application

from config import DROP_PENDING_UPDATES

# The update types the handlers use. Telegram stores this list, so every
# other type stops arriving and is not parsed for nothing.
ALLOWED_UPDATES = [
    Update.MESSAGE,
    Update.INLINE_QUERY,
    Update.CHOSEN_INLINE_RESULT,
    Update.CALLBACK_QUERY,
]


def start_bot(application: Application[Any, Any, Any, Any, Any, Any]) -> None:
    application.run_polling(
        drop_pending_updates=DROP_PENDING_UPDATES, allowed_updates=ALLOWED_UPDATES
    )
