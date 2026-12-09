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


import gettext
from collections.abc import Callable, Coroutine, Generator, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, Any

from pony.orm import db_session
from telegram import Chat, Update, User
from telegram.ext import ContextTypes

from locales import available_locales
from result_id import PSEUDO_GAME_ID, decode_result_id
from shared_vars import gm
from uno_update_processor import topic_id
from user_setting import UserSetting

if TYPE_CHECKING:
    from game import Game

type Handler = Callable[[Update, ContextTypes.DEFAULT_TYPE], Coroutine[Any, Any, None]]

GETTEXT_DOMAIN = 'unobot'
GETTEXT_DIR = 'locales'

_locale_stack: ContextVar[list[str]] = ContextVar('locale_stack')


class _Underscore:
    """Class to emulate flufl.i18n behaviour, but with plural support"""

    def __init__(self) -> None:
        # A locale without a compiled .mo file (e.g. a checkout where
        # locales/compile.sh has not run) falls back to the untranslated text.
        self.translators: dict[str, gettext.GNUTranslations] = {}
        for locale in available_locales:
            if locale == 'en_US':  # No translation file for en_US
                continue
            path = gettext.find(GETTEXT_DOMAIN, GETTEXT_DIR, languages=[locale])
            if path is None:
                continue
            with open(path, 'rb') as mo_file:
                self.translators[locale] = gettext.GNUTranslations(mo_file)

    def push(self, locale: str) -> None:
        stack = _locale_stack.get([])
        _locale_stack.set(stack + [locale])

    def pop(self) -> str | None:
        stack = _locale_stack.get([])
        if stack:
            locale = stack[-1]
            _locale_stack.set(stack[:-1])
            return locale
        return None

    @property
    def code(self) -> str | None:
        stack = _locale_stack.get([])
        if stack:
            return stack[-1]
        return None

    @property
    def locale_stack(self) -> list[str]:
        return _locale_stack.get([])

    def __call__(
        self,
        singular: str,
        plural: str | None = None,
        n: int = 1,
        locale: str | None = None,
    ) -> str:
        if not locale:
            stack = _locale_stack.get([])
            if stack:
                locale = stack[-1]
            else:
                locale = 'en_US'

        if locale not in self.translators:
            if n == 1 or plural is None:
                return singular
            else:
                return plural

        translator = self.translators[locale]

        if plural is None:
            return translator.gettext(singular)
        else:
            return translator.ngettext(singular, plural, n)


_ = _Underscore()


def __(
    singular: str, plural: str | None = None, n: int = 1, multi: bool = False
) -> str:
    """Translates text into all locales on the stack, or English only when
    ``multi`` is off or nothing is on the stack."""
    stack = _locale_stack.get([])

    if not multi or not stack:
        return _(singular, plural, n, 'en_US')

    translations = []
    for locale in stack:
        translation = _(singular, plural, n, locale)

        if translation not in translations:
            translations.append(translation)

    return '\n'.join(translations)


@contextmanager
def locale_stack(locales: Iterable[str]) -> Generator[None]:
    """Replace the current task's locale stack for the duration of the block,
    restoring the previous stack on exit (even when the block raises).

    Used by both :func:`game_locales` (decorator wrapping a request handler)
    and :func:`actions.skip_job` (job-queue callback that re-enters with the
    update's locale snapshot)."""
    saved = _locale_stack.get([])
    _locale_stack.set(list(locales))
    try:
        yield
    finally:
        _locale_stack.set(saved)


def set_locale_stack(locales: Iterable[str]) -> None:
    """Set the locale stack directly. Kept as a thin shim around the context
    manager for callers that don't have a natural ``with``-scope."""
    _locale_stack.set(list(locales))


@lru_cache(maxsize=10_000)
def user_locale_code(user_id: int) -> str:
    """The locale a user picked in /settings, or ``en_US``. A settings row
    created for statistics has an empty ``lang``. Cached because every
    update reads it for each player; call ``cache_clear()`` after writing
    ``lang``."""
    with db_session:
        us: UserSetting | None = UserSetting.get(id=user_id)
    if us and us.lang and us.lang != 'en':
        return us.lang
    return 'en_US'


def user_locale(func: Handler) -> Handler:
    @wraps(func)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = _user_chat_from_update(update)[0]
        assert user is not None
        new_stack = _locale_stack.get([]) + [user_locale_code(user.id)]
        with locale_stack(new_stack):
            await func(update, context)

    return wrapped


def game_locale_stack(game: Game) -> list[str]:
    """The locales of a game's players, deduplicated, in seating order."""
    locales: list[str] = []
    for game_player in game.players:
        loc = user_locale_code(game_player.user.id)
        if loc not in locales:
            locales.append(loc)
    return locales


def game_locales(func: Handler) -> Handler:
    @wraps(func)
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user, chat, thread_id = _user_chat_from_update(update)
        player = (
            gm.player_for_user_in_chat(user, chat, thread_id=thread_id)
            if user is not None and chat is not None
            else None
        )

        new_stack = list(_locale_stack.get([]))
        if player:
            for loc in game_locale_stack(player.game):
                if loc not in new_stack:
                    new_stack.append(loc)

        with locale_stack(new_stack):
            await func(update, context)

    return wrapped


def _user_chat_from_update(
    update: Update,
) -> tuple[User | None, Chat | None, int | None]:
    user = update.effective_user
    chat = update.effective_chat
    thread_id = topic_id(update.effective_message)

    if chat is None and user is not None:
        # Inline updates carry no chat; borrow it from the game they concern.
        game = _game_for_inline_update(update, user)
        if game is not None:
            chat = game.chat
            thread_id = game.thread_id

    return user, chat, thread_id


def _game_for_inline_update(update: Update, user: User) -> Game | None:
    """A chosen result names its game in the result id and an inline query
    may name it in the query. Otherwise the update refers to the game the
    user selected."""
    chosen = update.chosen_inline_result
    if chosen is not None:
        decoded = decode_result_id(chosen.result_id)
        if decoded is not None and decoded.game_id != PSEUDO_GAME_ID:
            game = gm.game_by_id(decoded.game_id)
            if game is not None:
                return game

    if update.inline_query is not None:
        player = gm.player_for_query(user.id, update.inline_query.query)
    else:
        player = gm.userid_current.get(user.id)
    return player.game if player is not None else None
