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


"""Tests for utils.error — addresses Copilot's utils.py:84 finding on PR #138:
``logger.exception(context.error)`` outside an active exception context logs
``NoneType: None`` instead of the real traceback."""

import logging

import pytest
from telegram.error import NetworkError

from utils import error


class _FakeContext:
    def __init__(self, exc):
        self.error = exc
        self.job = None


@pytest.mark.asyncio
async def test_error_logs_real_traceback_when_context_has_error(caplog):
    """When PTB hands us the original exception, the log record must carry
    its traceback (not 'NoneType: None')."""
    exc = ValueError("boom: real exception")

    with caplog.at_level(logging.ERROR, logger='utils'):
        await error(update=None, context=_FakeContext(exc))

    assert len(caplog.records) == 1
    rec = caplog.records[0]
    # exc_info must carry the exception object so the formatter can render the
    # real traceback. Plain logger.exception() outside `except` produces None.
    assert rec.exc_info is not None, (
        "error() must attach exc_info so the traceback is logged"
    )
    assert rec.exc_info[1] is exc, (
        "exc_info[1] should be the original exception instance"
    )


@pytest.mark.asyncio
async def test_error_handles_context_without_error_field(caplog):
    """Some PTB error scenarios pass a context whose .error is None. The
    handler must not crash and must still log something useful."""
    with caplog.at_level(logging.ERROR, logger='utils'):
        await error(update=None, context=_FakeContext(None))

    assert len(caplog.records) == 1
    # No exc_info expected when there is no exception to attach
    assert caplog.records[0].exc_info is None


@pytest.mark.asyncio
async def test_polling_network_error_is_one_warning_line(caplog):
    """getUpdates failures reach the handler with no update and no job;
    PTB retries them."""
    with caplog.at_level(logging.WARNING, logger='utils'):
        await error(update=None, context=_FakeContext(NetworkError("Bad Gateway")))

    [rec] = caplog.records
    assert rec.levelno == logging.WARNING
    assert rec.exc_info is None
    assert rec.getMessage() == "Polling for updates failed, retrying: Bad Gateway"


@pytest.mark.asyncio
async def test_network_error_in_a_job_keeps_its_traceback(caplog):
    context = _FakeContext(NetworkError("Bad Gateway"))
    context.job = object()

    with caplog.at_level(logging.WARNING, logger='utils'):
        await error(update=None, context=context)

    [rec] = caplog.records
    assert rec.levelno == logging.ERROR
    assert rec.exc_info is not None


def test_rate_limiter_errors_are_not_logged(monkeypatch):
    import bot

    limiter = logging.getLogger('telegram.ext.AIORateLimiter')
    level = limiter.level
    monkeypatch.setattr(bot, 'LOG_FILE', None)
    try:
        bot.setup_logging()
        assert not limiter.isEnabledFor(logging.ERROR)
    finally:
        limiter.setLevel(level)
