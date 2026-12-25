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


import os

from pony.orm import db_session
from telegram.ext import AIORateLimiter, Application

import topic  # noqa: F401  defines the entity before generate_mapping
import user_setting  # noqa: F401  defines the entity before generate_mapping
from config import TOKEN
from database import db
from game_manager import GameManager
from uno_update_processor import UnoUpdateProcessor

db.bind('sqlite', os.getenv('UNO_DB', 'uno.sqlite3'), create_db=True)
# Pony creates missing tables but doesn't add columns to existing ones.
with db_session:
    defaults = {r[1]: r[4] for r in db.execute('PRAGMA table_info(UserSetting)')}
    if defaults and 'bot_stickers' not in defaults:
        db.execute('ALTER TABLE UserSetting ADD COLUMN bot_stickers BOOLEAN')
    # Pony omits None from an INSERT, so a DEFAULT 0 would store "no choice" as
    # "off". SQLite can't drop a default, so replace the column and keep the 1s.
    elif defaults.get('bot_stickers') is not None:
        db.execute('ALTER TABLE UserSetting RENAME COLUMN bot_stickers TO old_stickers')
        db.execute('ALTER TABLE UserSetting ADD COLUMN bot_stickers BOOLEAN')
        db.execute('UPDATE UserSetting SET bot_stickers = 1 WHERE old_stickers = 1')
        db.execute('ALTER TABLE UserSetting DROP COLUMN old_stickers')
db.generate_mapping(create_tables=True)

gm = GameManager()


def _resolve_game_id(game_id: str) -> tuple[int, int | None] | None:
    """Map a Game.id back to (chat_id, thread_id) for UpdateProcessor routing."""
    game = gm.game_by_id(game_id)
    if game is None:
        return None
    return (game.chat.id, game.thread_id)


# An update waiting for its chat's lock occupies one of these slots, so the
# count is well above the number of chats expected to be busy at once;
# otherwise a backlog in a few chats could stall inline queries, which only
# need a slot.
update_processor = UnoUpdateProcessor(
    max_concurrent_updates=2048,
    game_resolver=_resolve_game_id,
)

_TIMEOUT = 2.5  # aggressive default, matches pre-v22 behaviour

# The rate limiter queues requests to stay within Telegram's bot-wide limit
# (30 per second), which matters when /new notifies many subscribers at
# once. The per-group limit (20 per minute) is left off: game messages are
# sent while the game's lock is held, so queueing them would pace the game
# itself. A group that exceeds the limit gets a 429 and loses that message,
# as before the migration.
application = (
    Application.builder()
    .token(TOKEN)
    .concurrent_updates(update_processor)
    .rate_limiter(AIORateLimiter(group_max_rate=0))
    .read_timeout(_TIMEOUT)
    .write_timeout(_TIMEOUT)
    .connect_timeout(_TIMEOUT)
    .build()
)
