import asyncio
import logging
from typing import TYPE_CHECKING, Any

from apscheduler.jobstores.base import JobLookupError
from pony.orm import db_session
from telegram.ext import ContextTypes, JobQueue

import card as c
from config import (
    IDLE_GAME_TIMEOUT,
    MAX_DECKS,
    MIN_FAST_TURN_TIME,
    TIME_REMOVAL_AFTER_SKIP,
)
from errors import DeckEmptyError, NotEnoughPlayersError
from internationalization import __, game_locale_stack, locale_stack
from promotions import send_promotion
from results import choice_keyboard
from shared_vars import gm
from user_setting import UserSetting
from utils import (
    display_color_group,
    display_name,
    fire_and_forget,
    game_is_running,
    log_name,
    safe_call,
    send_async,
)

if TYPE_CHECKING:
    from telegram import Bot

    from game import Game
    from player import Player

logger = logging.getLogger(__name__)


def clear_color_keyboard(bot: Bot, game: Game) -> None:
    """Best-effort cleanup after the turn prompt has gone out."""
    message_id = game.color_message_id
    if message_id is None:
        return
    game.color_message_id = None
    fire_and_forget(
        safe_call(
            bot.edit_message_reply_markup(
                chat_id=game.chat.id, message_id=message_id, reply_markup=None
            ),
            game.chat.id,
        )
    )


async def announce(
    bot: Bot, game: Game, messages: list[str], *, prompt_next: bool = False
) -> None:
    """Send notices in order, optionally putting the turn button on the last one."""
    for i, text in enumerate(messages):
        markup = None
        if prompt_next and i == len(messages) - 1 and game_is_running(game):
            assert game.current_player is not None
            markup = choice_keyboard(game.current_player)
        await send_async(
            bot,
            game.chat.id,
            text=text,
            message_thread_id=game.thread_id,
            reply_markup=markup,
        )


def end_game(game: Game, reason: str) -> None:
    """End the game and, now and then, advertise the other UNO bots.
    ``reason`` goes to the log."""
    logger.info("%s: ended, %s", game, reason)
    gm.end_game(game)
    fire_and_forget(
        send_promotion(game.chat, chance=0.15, message_thread_id=game.thread_id)
    )


IDLE_SWEEP_INTERVAL = 3600


async def end_idle_games(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job-queue callback: end every game and lobby without a move for
    IDLE_GAME_TIMEOUT seconds. It sends nothing, since players who left a
    game that long ago don't want a message about it."""
    # Late import to avoid an import cycle at module load.
    from shared_vars import update_processor

    for game in list(gm.games_by_id.values()):
        if game.idle_seconds() < IDLE_GAME_TIMEOUT:
            continue
        async with update_processor.serialized((game.chat.id, game.thread_id)):
            # A move may have come in while this waited for the lock.
            if (
                gm.game_by_id(game.id) is not game
                or game.idle_seconds() < IDLE_GAME_TIMEOUT
            ):
                continue
            logger.info(
                "%s: ended, idle for %.0f hours", game, game.idle_seconds() / 3600
            )
            gm.end_game(game)
        await asyncio.sleep(0)  # let updates run between games


class Countdown:
    def __init__(
        self,
        player: Player,
        job_queue: JobQueue[Any],
        locales: list[str] | None = None,
    ):
        self.player = player
        self.job_queue = job_queue
        self.locales = locales or []


# Game actions change the game state synchronously and return the messages
# to send, so no inline query can observe a half-applied move. Callers run
# under the game's lock (UnoUpdateProcessor) and send the messages afterwards.


def deck_messages(game: Game, decks_before: int) -> list[str]:
    """A notice if drawing shuffled another card set into the deck."""
    if game.deck.decks <= decks_before:
        return []
    logger.info("%s: deck refilled, %d decks in play", game, game.deck.decks)
    return [
        __(
            "The deck ran out, so I shuffled in another one. Decks in play: {decks}",
            multi=game.translate,
        ).format(decks=game.deck.decks)
    ]


def random_color_messages(game: Game, was_choosing: bool) -> list[str]:
    """A notice if the turn passed before the player chose a color."""
    if not was_choosing:
        return []
    assert game.last_card is not None and game.last_card.color is not None
    logger.info("%s: no color chosen, picked %s", game, game.last_card.color)
    return [
        __(
            "No color was chosen, so I picked {color}.",
            multi=game.translate,
        ).format(color=display_color_group(game.last_card.color, game))
    ]


def no_cards_message(game: Game) -> str:
    logger.info("%s: no more cards, %d decks in play", game, game.deck.decks)
    return __(
        "There are no more cards in the deck. This game already uses the "
        "maximum of {max_decks} decks.",
        multi=game.translate,
    ).format(max_decks=MAX_DECKS)


def is_action_allowed(game: Game, player: Player, action: str) -> bool:
    """Whether ``action`` (the base id of an inline result) is a legal move
    for ``player`` right now.

    Mirrors the options ``reply_to_query`` offers, so a stale result list
    (cached by the client, or fetched while a move was in flight) cannot act
    out of turn or repeat a move.
    """
    if not game.started or player is not game.current_player:
        return False
    if action in c.COLORS:
        return game.choosing_color
    if game.choosing_color:
        return False
    if action == 'draw':
        return not player.drew
    if action == 'pass':
        return player.drew
    if action == 'call_bluff':
        return game.bluff_target() is not None
    try:
        card = c.from_str(action)
    except ValueError:
        return False
    return card in player.playable_cards()


def do_skip(player: Player) -> list[str]:
    """Skip the current player of ``player``'s game. Returns the messages."""
    game = player.game
    skipped_player = game.current_player
    assert skipped_player is not None
    was_choosing = game.choosing_color

    if skipped_player.waiting_time > 0:
        skipped_player.anti_cheat += 1
        skipped_player.waiting_time -= TIME_REMOVAL_AFTER_SKIP
        skipped_player.waiting_time = max(skipped_player.waiting_time, 0)

        # A +4 the skipped player just played is for the next player.
        pending = game.draw_counter if was_choosing else 0
        game.draw_counter -= pending
        decks_before = game.deck.decks
        try:
            skipped_player.draw()
        except DeckEmptyError:
            logger.info("%s: no more cards, %d decks in play", game, game.deck.decks)
        game.draw_counter += pending

        game.turn()
        assert game.current_player is not None
        logger.info(
            "%s: %s skipped, %d seconds left",
            game,
            log_name(skipped_player.user),
            skipped_player.waiting_time,
        )
        return (
            deck_messages(game, decks_before)
            + random_color_messages(game, was_choosing)
            + [
                __(
                    "Waiting time to skip this player has "
                    "been reduced to {time} seconds.\n"
                    "Next player: {name}",
                    multi=game.translate,
                ).format(
                    time=skipped_player.waiting_time,
                    name=display_name(game.current_player.user),
                )
            ]
        )

    try:
        gm.leave_game(skipped_player.user, game.chat, thread_id=game.thread_id)
    except NotEnoughPlayersError:
        end_game(game, f"{log_name(skipped_player.user)} ran out of time")
        return [
            __(
                "{name} ran out of time "
                "and has been removed from the game!\n"
                "The game ended.",
                multi=game.translate,
            ).format(name=display_name(skipped_player.user))
        ]

    logger.info(
        "%s: %s ran out of time and was removed", game, log_name(skipped_player.user)
    )
    assert game.current_player is not None
    return random_color_messages(game, was_choosing) + [
        __(
            "{name1} ran out of time "
            "and has been removed from the game!\n"
            "Next player: {name2}",
            multi=game.translate,
        ).format(
            name1=display_name(skipped_player.user),
            name2=display_name(game.current_player.user),
        )
    ]


def do_play_card(player: Player, card_id: str) -> list[str]:
    """Play the selected card. Returns the messages to send."""
    card = c.from_str(card_id)
    player.play(card)
    game = player.game
    user = player.user
    messages: list[str] = []

    with db_session:
        us: UserSetting | None = UserSetting.get(id=user.id)
        if not us:
            us = UserSetting(id=user.id)

        if us.stats:
            us.cards_played = (us.cards_played or 0) + 1

    if len(player.cards) == 1:
        messages.append("UNO!")

    if len(player.cards) == 0:
        messages.append(
            __("{name} won!", multi=game.translate).format(name=user.first_name)
        )

        with db_session:
            us: UserSetting | None = UserSetting.get(id=user.id)
            if us and us.stats:
                us.games_played = (us.games_played or 0) + 1

                if game.players_won == 0:
                    us.first_places = (us.first_places or 0) + 1

        game.players_won += 1
        logger.info(
            "%s: %s finished in place %d", game, log_name(user), game.players_won
        )

        try:
            gm.leave_game(user, game.chat, thread_id=game.thread_id)
        except NotEnoughPlayersError:
            messages.append(__("Game ended!", multi=game.translate))

            # A skip or reverse can hand the turn back to the winner, so
            # the last player is not always the current one.
            last = next(p for p in game.players if p is not player)
            with db_session:
                us2: UserSetting | None = UserSetting.get(id=last.user.id)
                if us2 and us2.stats:
                    us2.games_played = (us2.games_played or 0) + 1

            end_game(game, "one player left")

    return messages


def do_draw(player: Player) -> list[str]:
    """Draw for the player. Returns the messages to send."""
    game = player.game
    draw_counter_before = game.draw_counter
    decks_before = game.deck.decks
    messages: list[str] = []

    try:
        player.draw()
    except DeckEmptyError:
        messages.append(no_cards_message(game))
    messages += deck_messages(game, decks_before)

    assert game.last_card is not None
    if (
        game.last_card.value == c.DRAW_TWO or game.last_card.special == c.DRAW_FOUR
    ) and draw_counter_before > 0:
        game.turn()

    return messages


def do_call_bluff(player: Player) -> list[str]:
    """Resolve a bluff call against the player who played the +4.
    Returns the messages."""
    game = player.game
    target = game.bluff_target()
    assert target is not None
    decks_before = game.deck.decks
    messages: list[str] = []
    logger.info(
        "%s: %s called the bluff of %s, who %s",
        game,
        log_name(player.user),
        log_name(target.user),
        'bluffed' if target.bluffing else "didn't bluff",
    )

    if target.bluffing:
        messages.append(
            __("Bluff called! Giving 4 cards to {name}", multi=game.translate).format(
                name=target.user.first_name
            )
        )

        try:
            target.draw()
        except DeckEmptyError:
            messages.append(no_cards_message(game))

    else:
        game.draw_counter += 2
        messages.append(
            __(
                "{name1} didn't bluff! Giving 6 cards to {name2}", multi=game.translate
            ).format(name1=target.user.first_name, name2=player.user.first_name)
        )
        try:
            player.draw()
        except DeckEmptyError:
            messages.append(no_cards_message(game))

    messages += deck_messages(game, decks_before)
    game.turn()
    return messages


def start_player_countdown(game: Game, job_queue: JobQueue[Any] | None) -> None:
    # PTB types the job queue as optional; the job-queue extra is installed.
    assert job_queue is not None
    player = game.current_player
    assert player is not None
    time = player.waiting_time

    time = max(time, MIN_FAST_TURN_TIME)

    if game.mode == 'fast':
        if game.job:
            try:
                game.job.schedule_removal()
            except JobLookupError:
                pass

        # The skip message is translated for the game's players, whoever
        # armed the timer.
        job = job_queue.run_once(
            skip_job, time, data=Countdown(player, job_queue, game_locale_stack(game))
        )

        logger.debug("%s: %s has %d seconds", game, log_name(player.user), time)
        player.game.job = job


async def skip_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job-queue callback fired when a player's turn timer elapses.

    Runs outside the update flow, so it takes the game's lock itself.
    """
    job = context.job
    assert job is not None
    data = job.data
    assert isinstance(data, Countdown)
    player = data.player
    game = player.game
    job_queue = data.job_queue

    # Late import to avoid an import cycle at module load.
    from shared_vars import update_processor

    async with update_processor.serialized((game.chat.id, game.thread_id)):
        # The timer is stale if the game ended, a newer timer replaced it,
        # or the turn already passed while this job waited for the lock.
        if (
            not game_is_running(game)
            or job != game.job
            or game.current_player is not player
        ):
            return
        with locale_stack(data.locales):
            messages = do_skip(player)
            if game_is_running(game):
                start_player_countdown(game, job_queue)
            await announce(context.bot, game, messages, prompt_next=True)
            clear_color_keyboard(context.bot, game)
