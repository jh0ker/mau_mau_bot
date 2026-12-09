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


import json
import logging
import os
import sys

try:
    with open("config.json", "r") as f:
        config = json.load(f)
except FileNotFoundError:
    config = {}

TOKEN = os.getenv("TOKEN", config.get("token"))
if not TOKEN:
    sys.exit(
        "ERROR: Bot token is not configured. Set 'token' in config.json or TOKEN environment variable."
    )

ADMIN_LIST = os.getenv("ADMIN_LIST", config.get("admin_list", None))

if isinstance(ADMIN_LIST, str):
    try:
        ADMIN_LIST = {int(x) for x in ADMIN_LIST.split()}
    except ValueError:
        sys.exit(
            "ERROR: ADMIN_LIST contains non-numeric values. Expected space-separated user IDs."
        )

OPEN_LOBBY = os.getenv("OPEN_LOBBY", config.get("open_lobby", True))
ENABLE_TRANSLATIONS = os.getenv(
    "ENABLE_TRANSLATIONS", config.get("enable_translations", False)
)
# Discard updates that arrived while the bot was offline.
DROP_PENDING_UPDATES = os.getenv(
    "DROP_PENDING_UPDATES", config.get("drop_pending_updates", False)
)
# SQLite write-ahead logging. Turn it off for a database on a network
# filesystem, which WAL does not support.
SQLITE_WAL = os.getenv("SQLITE_WAL", config.get("sqlite_wal", True))
# Commands for testing, such as /debug_draw. Never on a public bot.
DEBUG_COMMANDS = os.getenv("DEBUG_COMMANDS", config.get("debug_commands", False))

if isinstance(OPEN_LOBBY, str):
    OPEN_LOBBY = OPEN_LOBBY.lower() in ("yes", "true", "t", "1")

if isinstance(ENABLE_TRANSLATIONS, str):
    ENABLE_TRANSLATIONS = ENABLE_TRANSLATIONS.lower() in ("yes", "true", "t", "1")

if isinstance(DROP_PENDING_UPDATES, str):
    DROP_PENDING_UPDATES = DROP_PENDING_UPDATES.lower() in ("yes", "true", "t", "1")

if isinstance(SQLITE_WAL, str):
    SQLITE_WAL = SQLITE_WAL.lower() in ("yes", "true", "t", "1")

if isinstance(DEBUG_COMMANDS, str):
    DEBUG_COMMANDS = DEBUG_COMMANDS.lower() in ("yes", "true", "t", "1")

DEFAULT_GAMEMODE = os.getenv("DEFAULT_GAMEMODE", config.get("default_gamemode", "fast"))
WAITING_TIME = int(os.getenv("WAITING_TIME", config.get("waiting_time", 120)))
TIME_REMOVAL_AFTER_SKIP = int(
    os.getenv("TIME_REMOVAL_AFTER_SKIP", config.get("time_removal_after_skip", 20))
)
MIN_FAST_TURN_TIME = int(
    os.getenv("MIN_FAST_TURN_TIME", config.get("min_fast_turn_time", 15))
)
MIN_PLAYERS = int(os.getenv("MIN_PLAYERS", config.get("min_players", 2)))
# Card sets a game may shuffle in when every card is in a hand.
MAX_DECKS = int(os.getenv("MAX_DECKS", config.get("max_decks", 4)))
if MAX_DECKS < 1:
    sys.exit("ERROR: MAX_DECKS must be at least 1.")
# The most players whose 7-card hands, plus the opening card, fit in
# MAX_DECKS classic sets of 108 cards.
MAX_PLAYERS = (MAX_DECKS * 108 - 1) // 7
# Seconds without a move after which anyone may /new over a running game.
# The creator and chat admins can always do so. 0 disables the timeout.
STALE_GAME_TIMEOUT = int(
    os.getenv("STALE_GAME_TIMEOUT", config.get("stale_game_timeout", 600))
)
# Seconds without a move after which a game or lobby ends without a message,
# so abandoned games do not pile up in memory. 0 disables it.
IDLE_GAME_TIMEOUT = int(
    os.getenv("IDLE_GAME_TIMEOUT", config.get("idle_game_timeout", 36 * 3600))
)
# Seconds between log lines with update counts, loop lag, games and memory.
# 0 disables them.
STATS_INTERVAL = int(os.getenv("STATS_INTERVAL", config.get("stats_interval", 600)))

LOG_LEVEL = str(os.getenv("LOG_LEVEL", config.get("log_level", "INFO"))).upper()
if LOG_LEVEL not in logging.getLevelNamesMapping():
    sys.exit("ERROR: LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL.")
# Also write the log to this file, rotated at 10 MB. Empty means console only.
LOG_FILE = os.getenv("LOG_FILE", config.get("log_file")) or None
