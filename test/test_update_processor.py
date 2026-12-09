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


import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from uno_update_processor import UnoUpdateProcessor, topic_id


def _make_message(chat_id, thread_id=None, is_topic_message=None,
                  left_chat_member=None, migrate_from_chat_id=None):
    """Minimal Message-like object. A real topic message has both fields set;
    a reply in an ordinary supergroup only has message_thread_id."""
    if is_topic_message is None:
        is_topic_message = thread_id is not None
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        message_thread_id=thread_id,
        is_topic_message=is_topic_message,
        left_chat_member=left_chat_member,
        migrate_from_chat_id=migrate_from_chat_id,
        migrate_to_chat_id=None,
    )


def _make_message_update(chat_id, thread_id=None, is_topic_message=None,
                         left_chat_member=None, migrate_from_chat_id=None):
    """Build a minimal Update-like object with .effective_message set."""
    msg = _make_message(chat_id, thread_id, is_topic_message, left_chat_member,
                        migrate_from_chat_id)
    return SimpleNamespace(
        message=msg,
        edited_message=None,
        callback_query=None,
        chosen_inline_result=None,
        inline_query=None,
        effective_message=msg,
    )


def _make_callback_update(chat_id, thread_id=None):
    msg = _make_message(chat_id, thread_id)
    return SimpleNamespace(
        message=None,
        edited_message=None,
        callback_query=SimpleNamespace(message=msg),
        chosen_inline_result=None,
        inline_query=None,
        effective_message=msg,
    )


def _make_chosen_inline_result_update(result_id):
    return SimpleNamespace(
        message=None,
        edited_message=None,
        callback_query=None,
        chosen_inline_result=SimpleNamespace(result_id=result_id),
        inline_query=None,
        effective_message=None,
    )


def _make_inline_query_update():
    return SimpleNamespace(
        message=None,
        edited_message=None,
        callback_query=None,
        chosen_inline_result=None,
        inline_query=SimpleNamespace(query=''),
        effective_message=None,
    )


class TestTopicId:
    """message_thread_id only names a topic when is_topic_message is set."""

    def test_plain_message_has_no_topic(self):
        assert topic_id(_make_message(1)) is None

    def test_topic_message_returns_thread_id(self):
        assert topic_id(_make_message(1, thread_id=42)) == 42

    def test_reply_in_normal_group_is_not_a_topic(self):
        # Telegram fills message_thread_id with the reply-thread id here.
        msg = _make_message(1, thread_id=555, is_topic_message=False)
        assert topic_id(msg) is None

    def test_missing_message_has_no_topic(self):
        assert topic_id(None) is None


class TestKeyExtraction:
    """AC-11: _key_for_update returns correct (chat_id, thread_id) tuple."""

    def setup_method(self):
        self.proc = UnoUpdateProcessor(max_concurrent_updates=8)

    def test_message_in_normal_group_returns_chat_none(self):
        update = _make_message_update(chat_id=123)
        assert self.proc._key_for_update(update) == (123, None)

    def test_message_in_topic_returns_chat_thread(self):
        update = _make_message_update(chat_id=123, thread_id=42)
        assert self.proc._key_for_update(update) == (123, 42)

    def test_reply_in_normal_group_keys_on_chat_only(self):
        update = _make_message_update(chat_id=123, thread_id=555,
                                      is_topic_message=False)
        assert self.proc._key_for_update(update) == (123, None)

    def test_left_chat_member_update_is_unkeyed(self):
        # The handler locks each affected topic itself.
        update = _make_message_update(
            chat_id=123, left_chat_member=SimpleNamespace(id=5))
        assert self.proc._key_for_update(update) is None

    def test_supergroup_migration_message_takes_the_old_group_key(self):
        update = _make_message_update(chat_id=-1009, migrate_from_chat_id=-9)
        assert self.proc._key_for_update(update) == (-9, None)
        assert self.proc._chat_aliases == {-1009: -9}

    def test_old_group_migration_message_aliases_the_supergroup(self):
        update = _make_message_update(chat_id=-9)
        update.message.migrate_to_chat_id = -1009
        assert self.proc._key_for_update(update) == (-9, None)
        assert self.proc._chat_aliases == {-1009: -9}

    def test_callback_query_returns_chat_thread(self):
        update = _make_callback_update(chat_id=999, thread_id=7)
        assert self.proc._key_for_update(update) == (999, 7)

    def test_chosen_inline_result_extracts_chat_thread_from_result_id(self):
        # Format: <game_id>:<base_id>:<anti_cheat>
        # We don't decode chat/thread directly — we look it up via game registry.
        # The processor accepts a resolver callback for that purpose.
        resolver = MagicMock(return_value=(555, 3))
        proc = UnoUpdateProcessor(max_concurrent_updates=8, game_resolver=resolver)
        update = _make_chosen_inline_result_update(result_id='abc123:r_5:0')
        assert proc._key_for_update(update) == (555, 3)
        resolver.assert_called_once_with('abc123')

    def test_chosen_inline_result_unknown_game_returns_none(self):
        resolver = MagicMock(return_value=None)
        proc = UnoUpdateProcessor(max_concurrent_updates=8, game_resolver=resolver)
        update = _make_chosen_inline_result_update(result_id='deadbe:r_5:0')
        assert proc._key_for_update(update) is None

    def test_chosen_inline_result_pseudo_game_id_returns_none(self):
        resolver = MagicMock()
        proc = UnoUpdateProcessor(max_concurrent_updates=8, game_resolver=resolver)
        update = _make_chosen_inline_result_update(result_id='none:hand:0')
        assert proc._key_for_update(update) is None
        resolver.assert_not_called()

    def test_inline_query_returns_none(self):
        update = _make_inline_query_update()
        assert self.proc._key_for_update(update) is None

    def test_malformed_result_id_returns_none(self):
        proc = UnoUpdateProcessor(max_concurrent_updates=8, game_resolver=MagicMock())
        update = _make_chosen_inline_result_update(result_id='garbage')
        assert proc._key_for_update(update) is None


class TestSerialization:
    """AC-12, AC-17: same key -> serial; different keys -> parallel."""

    def setup_method(self):
        self.proc = UnoUpdateProcessor(max_concurrent_updates=8)

    @pytest.mark.asyncio
    async def test_same_key_updates_run_serially(self):
        running = []
        peak_concurrent = [0]

        async def coro():
            running.append(1)
            peak_concurrent[0] = max(peak_concurrent[0], len(running))
            await asyncio.sleep(0.05)
            running.pop()

        update1 = _make_message_update(chat_id=1)
        update2 = _make_message_update(chat_id=1)

        await self.proc.initialize()
        try:
            await asyncio.gather(
                self.proc.process_update(update1, coro()),
                self.proc.process_update(update2, coro()),
            )
        finally:
            await self.proc.shutdown()

        assert peak_concurrent[0] == 1, "same-key updates must serialize"

    @pytest.mark.asyncio
    async def test_different_keys_run_in_parallel(self):
        running = []
        peak_concurrent = [0]

        async def coro():
            running.append(1)
            peak_concurrent[0] = max(peak_concurrent[0], len(running))
            await asyncio.sleep(0.05)
            running.pop()

        update1 = _make_message_update(chat_id=1)
        update2 = _make_message_update(chat_id=2)
        update3 = _make_message_update(chat_id=1, thread_id=7)

        await self.proc.initialize()
        try:
            await asyncio.gather(
                self.proc.process_update(update1, coro()),
                self.proc.process_update(update2, coro()),
                self.proc.process_update(update3, coro()),
            )
        finally:
            await self.proc.shutdown()

        assert peak_concurrent[0] == 3, "different keys must run in parallel"

    @pytest.mark.asyncio
    async def test_unkeyed_update_runs_without_lock(self):
        # AC-14: inline queries must never block on a per-chat lock
        running_inline = []
        peak_inline = [0]

        async def inline_coro():
            running_inline.append(1)
            peak_inline[0] = max(peak_inline[0], len(running_inline))
            await asyncio.sleep(0.05)
            running_inline.pop()

        update_a = _make_inline_query_update()
        update_b = _make_inline_query_update()
        update_c = _make_inline_query_update()

        await self.proc.initialize()
        try:
            await asyncio.gather(
                self.proc.process_update(update_a, inline_coro()),
                self.proc.process_update(update_b, inline_coro()),
                self.proc.process_update(update_c, inline_coro()),
            )
        finally:
            await self.proc.shutdown()

        assert peak_inline[0] == 3, "inline queries must never serialize"


class TestLifecycle:
    """AC-10: initialize/shutdown succeed without errors."""

    @pytest.mark.asyncio
    async def test_initialize_and_shutdown_are_noop_safe(self):
        proc = UnoUpdateProcessor(max_concurrent_updates=4)
        await proc.initialize()
        await proc.shutdown()

    @pytest.mark.asyncio
    async def test_lock_entry_exists_only_while_held(self):
        proc = UnoUpdateProcessor(max_concurrent_updates=4)
        async with proc.serialized((1, None)):
            assert (1, None) in proc._locks
        assert (1, None) not in proc._locks

    @pytest.mark.asyncio
    async def test_lock_entry_survives_until_the_last_waiter_leaves(self):
        """A game ending inside one update must not hand a fresh lock to the
        next update for the same key while the first one is still running."""
        proc = UnoUpdateProcessor(max_concurrent_updates=4)
        key = (1, None)
        first_inside = asyncio.Event()
        second_started = asyncio.Event()
        order = []

        async def first():
            async with proc.serialized(key):
                first_inside.set()
                await second_started.wait()
                await asyncio.sleep(0.02)
                order.append('first-done')
                # Still inside: the entry must be the one the waiter uses.
                assert proc._locks[key].users == 2

        async def second():
            await first_inside.wait()
            second_started.set()
            async with proc.serialized(key):
                order.append('second-start')
            assert key not in proc._locks

        await asyncio.gather(first(), second())
        assert order == ['first-done', 'second-start']


class TestBackgroundTaskSerialization:
    """A job_queue callback must contend with concurrent inline updates for
    the same game when it enters ``serialized``."""

    @pytest.mark.asyncio
    async def test_lock_serializes_background_task_with_update(self):
        proc = UnoUpdateProcessor(max_concurrent_updates=4)
        running = []
        peak = [0]

        async def work():
            running.append(1)
            peak[0] = max(peak[0], len(running))
            await asyncio.sleep(0.05)
            running.pop()

        async def background():
            async with proc.serialized((1, None)):
                await work()

        update = _make_message_update(chat_id=1)

        await proc.initialize()
        try:
            await asyncio.gather(
                proc.process_update(update, work()),
                background(),
            )
        finally:
            await proc.shutdown()

        assert peak[0] == 1, "background task must serialize with same-key updates"

    @pytest.mark.asyncio
    async def test_migrated_chat_shares_the_old_groups_locks(self):
        proc = UnoUpdateProcessor(max_concurrent_updates=4)
        proc._key_for_update(
            _make_message_update(chat_id=-1009, migrate_from_chat_id=-9))
        order = []

        async def hold(key, name):
            async with proc.serialized(key):
                order.append(f'{name} in')
                await asyncio.sleep(0.01)
                order.append(f'{name} out')

        await asyncio.gather(hold((-9, None), 'old'), hold((-1009, None), 'new'))

        assert order == ['old in', 'old out', 'new in', 'new out']
