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


"""Logs update counts, event loop lag, CPU, garbage collection, game count,
memory, cache sizes and feature use at a fixed interval, to tell growing load
apart from slowdown over uptime. A watchdog thread logs where the event loop
is stuck when it stalls."""

import asyncio
import gc
import logging
import os
import sys
import threading
import time
import traceback
from collections import Counter
from typing import Any

from telegram import Update
from telegram.ext import Application, ContextTypes, TypeHandler

import utils
from internationalization import user_locale_code
from shared_vars import gm, update_processor
from user_setting import user_bot_stickers

logger = logging.getLogger(__name__)

# The loop lag is how late a sleep of this many seconds wakes up.
LAG_PROBE_SECONDS = 1.0

# The watchdog reports a loop that has not run for this long. It polls, so a
# stall that ends within one interval of the limit can go unreported.
STALL_SECONDS = 0.5
WATCHDOG_INTERVAL = 0.1
# When the loop last ran, when the watchdog's current wait began, and the
# loop's longest gap within that wait.
heartbeat = {'last': 0.0, 'wait_start': 0.0, 'longest_gap': 0.0}

update_counts: Counter[str] = Counter()
feature_counts: Counter[str] = Counter()
# Collections of every generation: Python 3.14 numbers them differently.
gc_stats = {'runs': 0, 'total': 0.0, 'max': 0.0}
_gc_start: float | None = None
_task: asyncio.Task[None] | None = None
_beat_task: asyncio.Task[None] | None = None
_watchdog_stop: threading.Event | None = None


def gc_callback(phase: str, info: dict[str, int]) -> None:
    global _gc_start
    if phase == 'start':
        _gc_start = time.perf_counter()
    elif _gc_start is not None:
        pause = time.perf_counter() - _gc_start
        _gc_start = None
        gc_stats['runs'] += 1
        gc_stats['total'] += pause
        gc_stats['max'] = max(gc_stats['max'], pause)


def update_kind(update: Update) -> str:
    """The update's type, with messages sent through the bot (played cards)
    counted apart from other messages."""
    for kind in Update.ALL_TYPES:
        value = getattr(update, kind)
        if value is not None:
            if kind == 'message' and value.via_bot is not None:
                return 'message_via_bot'
            return str(kind)
    return 'unknown'


async def count_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    update_counts[update_kind(update)] += 1


def rss_mib() -> float | None:
    """Resident memory of this process in MiB, or None off Linux."""
    try:
        with open('/proc/self/statm') as statm:
            pages = int(statm.read().split()[1])
    except OSError, ValueError, IndexError:
        return None
    return pages * os.sysconf('SC_PAGE_SIZE') / 2**20


def cache_sizes() -> str:
    """Entries in everything that can grow with uptime rather than with load."""
    return (
        f'admins {len(utils._admin_cache)}'
        f', locales {user_locale_code.cache_info().currsize}'
        f', bot stickers {user_bot_stickers.cache_info().currsize}'
        f', reminders {sum(map(len, gm.remind_dict.values()))}'
        f' in {len(gm.remind_dict)} chats'
        f', chat aliases {len(update_processor._chat_aliases)}'
    )


def report(lags: list[float], seconds: float, cpu_seconds: float) -> None:
    total = sum(update_counts.values())
    kinds = ', '.join(f'{kind} {n}' for kind, n in update_counts.most_common())
    features = ', '.join(f'{name} {n}' for name, n in feature_counts.most_common())
    mean_lag = sum(lags) / len(lags) if lags else 0.0
    max_lag = max(lags, default=0.0)
    rss = rss_mib()
    logger.info(
        "%d updates in %.0f s (%.1f/s)%s | loop lag mean %.0f ms, max %.0f ms"
        " | CPU %.0f%% | GC %d runs, %.0f ms total, max %.0f ms"
        " | %d games, %d players | RSS %s | caches: %s%s",
        total,
        seconds,
        total / seconds if seconds else 0.0,
        f': {kinds}' if kinds else '',
        mean_lag * 1000,
        max_lag * 1000,
        cpu_seconds / seconds * 100 if seconds else 0.0,
        gc_stats['runs'],
        gc_stats['total'] * 1000,
        gc_stats['max'] * 1000,
        len(gm.games_by_id),
        len(gm.userid_current),
        f'{rss:.0f} MiB' if rss is not None else 'n/a',
        cache_sizes(),
        f' | features: {features}' if features else '',
    )
    update_counts.clear()
    feature_counts.clear()
    gc_stats.update(runs=0, total=0.0, max=0.0)


async def _run(interval: float) -> None:
    loop = asyncio.get_running_loop()
    lags = []
    period_start = loop.time()
    cpu_start = time.process_time()
    while True:
        start = loop.time()
        await asyncio.sleep(LAG_PROBE_SECONDS)
        now = loop.time()
        lags.append(max(0.0, now - start - LAG_PROBE_SECONDS))
        if now - period_start >= interval:
            cpu_now = time.process_time()
            report(lags, now - period_start, cpu_now - cpu_start)
            lags = []
            period_start = now
            cpu_start = cpu_now


def _stack(thread_id: int) -> str:
    frame = sys._current_frames().get(thread_id)
    return ''.join(traceback.format_stack(frame)) if frame else 'thread is gone'


async def _beat() -> None:
    """Record that the event loop runs, for the watchdog."""
    while True:
        now = time.monotonic()
        gap = now - max(heartbeat['last'], heartbeat['wait_start'])
        heartbeat['longest_gap'] = max(heartbeat['longest_gap'], gap)
        heartbeat['last'] = now
        await asyncio.sleep(WATCHDOG_INTERVAL)


def _watch(loop_thread: int, stop: threading.Event) -> None:
    """Log the event loop's stack when its heartbeat stops.

    If this thread stood still as well, the loop's code need not be at fault.
    If only this thread did, nothing is wrong with the loop.
    """
    stalled_since: float | None = None
    while True:
        start = time.monotonic()
        heartbeat.update(wait_start=start, longest_gap=0.0)
        if stop.wait(WATCHDOG_INTERVAL):
            return
        now = time.monotonic()
        silent = now - heartbeat['last']
        gap = max(heartbeat['longest_gap'], now - max(heartbeat['last'], start))
        both_stopped = min(now - start, gap)

        if both_stopped >= STALL_SECONDS:
            stack = _stack(loop_thread)
            logger.warning(
                "Neither the event loop nor the watchdog ran for %.1f s: the"
                " server was paused or overloaded, or garbage collection or C"
                " code held the GIL. The event loop is now at:\n%s",
                both_stopped,
                stack,
            )
        elif silent >= STALL_SECONDS:
            if stalled_since is None:
                stalled_since = heartbeat['last']
                stack = _stack(loop_thread)
                logger.warning(
                    "Event loop blocked for %.1f s so far, at:\n%s", silent, stack
                )
        elif stalled_since is not None:
            logger.warning(
                "Event loop runs again after about %.1f s", now - stalled_since
            )
            stalled_since = None


def register(
    application: Application[Any, Any, Any, Any, Any, Any], interval: float
) -> None:
    """Count every update. An interval of 0 disables the stats."""
    if interval > 0:
        application.add_handler(TypeHandler(Update, count_update), group=-1)


def start(interval: float) -> None:
    """Start the report task and the watchdog. Needs the running event loop."""
    global _task, _beat_task, _watchdog_stop
    if interval > 0 and _task is None:
        gc.callbacks.append(gc_callback)
        _task = asyncio.create_task(_run(interval), name='load_stats')
        heartbeat['last'] = time.monotonic()
        _beat_task = asyncio.create_task(_beat(), name='heartbeat')
        _watchdog_stop = threading.Event()
        threading.Thread(
            target=_watch,
            args=(threading.get_ident(), _watchdog_stop),
            name='stall_watchdog',
            daemon=True,
        ).start()


def stop() -> None:
    global _task, _beat_task, _watchdog_stop
    if _watchdog_stop is not None:
        _watchdog_stop.set()
        _watchdog_stop = None
    if _beat_task is not None:
        _beat_task.cancel()
        _beat_task = None
    if _task is not None:
        _task.cancel()
        _task = None
    if gc_callback in gc.callbacks:
        gc.callbacks.remove(gc_callback)
