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


"""A group that becomes a supergroup gets a new chat id; its game moves."""

import asyncio
from types import SimpleNamespace

import pytest
from telegram import Chat, User

import bot
from shared_vars import gm, update_processor

OLD = Chat(-20, Chat.GROUP, title='Group')
NEW = Chat(-1000000000020, Chat.SUPERGROUP, title='Group')


def _user(user_id):
    return User(user_id, f'user{user_id}', is_bot=False)


def _context():
    return SimpleNamespace(bot=object())


def _migrate_to():
    """The service message in the old group."""
    msg = SimpleNamespace(
        chat=OLD,
        migrate_to_chat_id=NEW.id,
        migrate_from_chat_id=None,
        left_chat_member=None,
    )
    return SimpleNamespace(message=msg, effective_message=msg)


def _migrate_from():
    """The service message in the supergroup."""
    msg = SimpleNamespace(
        chat=NEW,
        migrate_to_chat_id=None,
        migrate_from_chat_id=OLD.id,
        left_chat_member=None,
    )
    return SimpleNamespace(message=msg, effective_message=msg)


@pytest.fixture(autouse=True)
def clean_game_manager():
    indexes = (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        gm.remind_dict,
    )
    for index in indexes:
        index.clear()
    yield
    for index in indexes:
        index.clear()
    update_processor._chat_aliases.clear()


def _game_in_old_group():
    game = gm.new_game(OLD)
    gm.join_game(_user(1), OLD)
    gm.join_game(_user(2), OLD)
    gm.remind_dict[OLD.id] = {3}
    return game


@pytest.mark.asyncio
async def test_old_group_message_moves_the_game():
    game = _game_in_old_group()
    context = _context()

    await bot.chat_migrated(_migrate_to(), context)

    assert gm.game_for_chat_topic(NEW.id, None) is game
    assert gm.game_for_chat_topic(OLD.id, None) is None
    assert gm.game_by_id(game.id) is game
    assert game.chat.id == NEW.id
    assert game.chat.title == 'Group'
    assert game.chat.get_bot() is context.bot
    assert gm.player_for_user_in_chat(_user(1), game.chat) is not None
    assert gm.remind_dict == {NEW.id: {3}}


@pytest.mark.asyncio
async def test_supergroup_message_moves_the_game_and_the_second_does_nothing():
    game = _game_in_old_group()

    await bot.chat_migrated(_migrate_from(), _context())
    await bot.chat_migrated(_migrate_to(), _context())

    assert game.chat is NEW
    assert gm.games_in_chat(NEW.id) == [game]
    assert gm.games_in_chat(OLD.id) == []


@pytest.mark.asyncio
async def test_game_is_ended_when_the_supergroup_already_has_one():
    old_game = _game_in_old_group()
    new_game = gm.new_game(NEW)

    await bot.chat_migrated(_migrate_to(), _context())

    assert gm.game_by_id(old_game.id) is None
    assert gm.games_in_chat(NEW.id) == [new_game]
    assert gm.games_in_chat(OLD.id) == []
    assert _user(1).id not in gm.userid_players


@pytest.mark.asyncio
async def test_supergroup_work_waits_for_work_queued_on_the_group_lock():
    """A handler in the old group is still sending when the supergroup's
    message arrives. Work for the supergroup must wait for it as well."""
    game = _game_in_old_group()
    release = asyncio.Event()
    order = []

    async def queued():
        async with update_processor.serialized((OLD.id, None)):
            order.append('queued')
            await release.wait()

    async def later():
        async with update_processor.serialized((NEW.id, None)):
            order.append('later')

    first = asyncio.create_task(queued())
    await asyncio.sleep(0)
    update = _migrate_from()
    migration = asyncio.create_task(
        update_processor.process_update(update, bot.chat_migrated(update, _context()))
    )
    await asyncio.sleep(0)
    second = asyncio.create_task(later())
    await asyncio.sleep(0.01)
    assert order == ['queued']

    release.set()
    await asyncio.gather(first, migration, second)
    assert order == ['queued', 'later']
    assert game.chat is NEW


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append((chat_id, text))


@pytest.mark.asyncio
async def test_departure_in_the_supergroup_waits_for_the_pending_move():
    game = _game_in_old_group()
    gm.join_game(_user(4), OLD)
    release = asyncio.Event()

    async def busy():
        async with update_processor.serialized((OLD.id, None)):
            await release.wait()

    holder = asyncio.create_task(busy())
    await asyncio.sleep(0)
    move = _migrate_from()
    context = SimpleNamespace(bot=FakeBot(), job_queue=None)
    migration = asyncio.create_task(
        update_processor.process_update(move, bot.chat_migrated(move, context))
    )
    await asyncio.sleep(0)
    msg = SimpleNamespace(
        chat=NEW,
        left_chat_member=_user(4),
        migrate_to_chat_id=None,
        migrate_from_chat_id=None,
    )
    left = SimpleNamespace(message=msg, effective_message=msg)
    departure = asyncio.create_task(
        update_processor.process_update(left, bot.status_update(left, context))
    )
    await asyncio.sleep(0.01)

    release.set()
    await asyncio.gather(holder, migration, departure)

    assert game.chat is NEW
    assert {p.user.id for p in game.players} == {1, 2}
    assert context.bot.sent == [(NEW.id, 'Removing user4 from the game')]
