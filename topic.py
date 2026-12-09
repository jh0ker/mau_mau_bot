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


from pony.orm import PrimaryKey, Required

from database import db


class Topic(db.Entity):  # ty: ignore[unsupported-base]  Pony's metaclass
    """The latest name of a forum topic that was renamed.

    Topics that were never renamed have no row; their name comes from the
    topic's creation message.
    """

    chat_id = Required(int, size=64)
    thread_id = Required(int, size=64)
    name = Required(str)
    PrimaryKey(chat_id, thread_id)
