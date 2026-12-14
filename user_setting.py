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


from functools import lru_cache

from pony.orm import Optional, PrimaryKey, db_session

from database import db


# The annotations give ty the type of a loaded value. Apart from id and lang
# the columns allow NULL.
class UserSetting(db.Entity):
    id: int = PrimaryKey(int, auto=False, size=64)  # Telegram User ID
    lang: str = Optional(str, default='')  # The language setting for this user
    stats: bool | None = Optional(bool, default=False)  # Opt-in to keep game statistics
    first_places: int | None = Optional(int, default=0)  # Games won in first place
    games_played: int | None = Optional(int, default=0)  # Games completed
    cards_played: int | None = Optional(int, default=0)  # Cards played in total
    use_keyboards: bool | None = Optional(bool, default=False)  # Unused
    link_preview: bool | None = Optional(
        bool, default=False
    )  # Send cards as text with link preview instead of stickers


@lru_cache(maxsize=10_000)
def user_link_preview(user_id: int) -> bool:
    """Whether the user enabled card link previews in /settings.
    Cached because every inline query reads it; call ``cache_clear()``
    after writing ``link_preview``."""
    with db_session:
        us: UserSetting | None = UserSetting.get(id=user_id)
    return bool(us and us.link_preview)
