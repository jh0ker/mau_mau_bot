"""Tests for the periodic load stats in ``load_stats``."""

import asyncio
import gc
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from telegram import Update

import load_stats


def fake_update(kind, **fields):
    attrs = {str(t): None for t in Update.ALL_TYPES}
    attrs[kind] = SimpleNamespace(**fields)
    return SimpleNamespace(**attrs)


def test_update_kind_names_the_set_field():
    assert load_stats.update_kind(fake_update('inline_query')) == 'inline_query'
    assert (
        load_stats.update_kind(fake_update('chosen_inline_result'))
        == 'chosen_inline_result'
    )


def test_update_kind_splits_messages_sent_through_the_bot():
    assert load_stats.update_kind(fake_update('message', via_bot=None)) == 'message'
    assert (
        load_stats.update_kind(fake_update('message', via_bot=object()))
        == 'message_via_bot'
    )


def test_report_logs_counts_and_resets(caplog):
    load_stats.update_counts.clear()
    load_stats.update_counts.update({'inline_query': 3, 'message': 1})
    load_stats.gc_stats.update(runs=4, total=0.012, max=0.005)
    load_stats.feature_counts.clear()
    load_stats.feature_counts.update({'color list': 1, 'color button': 2})

    with caplog.at_level(logging.INFO, logger='load_stats'):
        load_stats.report([0.0, 0.25], 2.0, 0.5)

    line = caplog.records[-1].getMessage()
    assert line.startswith('4 updates in 2 s (2.0/s): inline_query 3, message 1')
    assert 'loop lag mean 125 ms, max 250 ms' in line
    assert 'CPU 25% | GC 4 runs, 12 ms total, max 5 ms' in line
    assert 'caches: admins ' in line
    assert line.endswith(' | features: color button 2, color list 1')
    assert not load_stats.update_counts
    assert not load_stats.feature_counts
    assert load_stats.gc_stats == {'runs': 0, 'total': 0.0, 'max': 0.0}


def test_gc_callback_records_collections():
    load_stats.gc_stats.update(runs=0, total=0.0, max=0.0)
    load_stats.gc_callback('start', {'generation': 0})
    load_stats.gc_callback('stop', {'generation': 0})
    load_stats.gc_callback('stop', {'generation': 0})  # without a start
    assert load_stats.gc_stats['runs'] == 1
    assert load_stats.gc_stats['max'] == load_stats.gc_stats['total'] >= 0


@pytest.mark.asyncio
async def test_run_reports_once_per_interval(monkeypatch):
    reports = []
    monkeypatch.setattr(load_stats, 'LAG_PROBE_SECONDS', 0.01)
    monkeypatch.setattr(
        load_stats,
        'report',
        lambda lags, seconds, cpu: reports.append((len(lags), seconds, cpu)),
    )

    load_stats.start(0.05)
    try:
        assert load_stats.gc_callback in gc.callbacks
        await asyncio.sleep(0.2)
    finally:
        load_stats.stop()

    assert load_stats.gc_callback not in gc.callbacks
    assert reports
    assert all(n >= 1 and seconds >= 0.05 and cpu >= 0 for n, seconds, cpu in reports)


def test_zero_interval_disables():
    load_stats.stop()
    load_stats.start(0)
    assert load_stats._task is None


def test_cache_sizes_count_entries_in_every_cache(monkeypatch):
    monkeypatch.setattr(load_stats.utils, '_admin_cache', {1: ([5], 0.0)})
    monkeypatch.setattr(load_stats.gm, 'remind_dict', {1: {5, 6}, 2: {7}})
    monkeypatch.setattr(load_stats.update_processor, '_chat_aliases', {-1009: -9})
    load_stats.user_locale_code.cache_clear()
    load_stats.user_bot_stickers.cache_clear()

    assert load_stats.cache_sizes() == (
        'admins 1, locales 0, bot stickers 0, reminders 3 in 2 chats, chat aliases 1'
    )


@pytest.fixture
def quick_watchdog(monkeypatch):
    monkeypatch.setattr(load_stats, 'STALL_SECONDS', 0.1)
    monkeypatch.setattr(load_stats, 'WATCHDOG_INTERVAL', 0.02)


def block_the_loop():
    time.sleep(0.5)


@pytest.mark.asyncio
async def test_watchdog_logs_where_the_loop_is_blocked(quick_watchdog, caplog):
    load_stats.start(60)
    try:
        await asyncio.sleep(0.05)
        block_the_loop()
        await asyncio.sleep(0.2)
    finally:
        load_stats.stop()

    blocked = [r for r in caplog.messages if r.startswith('Event loop blocked')]
    assert any('in block_the_loop' in message for message in blocked)
    assert 'Event loop runs again after' in caplog.text


class LateWakeup:
    """Stands in for the stop event: one wait that ends late, then a stop."""

    def __init__(self, late):
        self.late = late
        self.calls = 0

    def wait(self, timeout):
        self.calls += 1
        if self.calls == 1:
            time.sleep(timeout + self.late)
        return self.calls > 1


@pytest.mark.asyncio
async def test_watchdog_tells_a_paused_process_from_a_blocked_loop(
    quick_watchdog, caplog
):
    # Running on the loop's own thread, a late wait stops both.
    load_stats.heartbeat['last'] = time.monotonic()
    load_stats._watch(threading.get_ident(), LateWakeup(0.3))

    (message,) = caplog.messages
    assert message.startswith('Neither the event loop nor the watchdog ran for ')


@pytest.mark.asyncio
@pytest.mark.parametrize('earlier_stall', [0, 5])
async def test_a_late_watchdog_alone_is_not_reported(earlier_stall, caplog):
    load_stats.heartbeat['last'] = time.monotonic() - earlier_stall
    beat = asyncio.create_task(load_stats._beat())
    try:
        await asyncio.to_thread(
            load_stats._watch, threading.get_ident(), LateWakeup(0.7)
        )
    finally:
        beat.cancel()

    assert caplog.messages == []


@pytest.mark.asyncio
async def test_watchdog_thread_ends_with_the_stats():
    load_stats.start(60)
    (thread,) = [t for t in threading.enumerate() if t.name == 'stall_watchdog']
    load_stats.stop()
    await asyncio.to_thread(thread.join, 5)
    assert not thread.is_alive()
