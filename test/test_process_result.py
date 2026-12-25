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


"""Chosen inline results only act when they are a legal move right now."""

import asyncio
import logging
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pony.orm import db_session
from telegram import Chat, User
from telegram.error import Forbidden, RetryAfter

import bot
import card as c
import load_stats
import settings
from errors import DeckEmptyError
from internationalization import user_locale_code
from shared_vars import gm
from user_setting import UserSetting, user_bot_stickers

CHAT = Chat(20, 'supergroup', title='Group')


class FakeBot:
    def __init__(self):
        self.sent = []
        self.answered = []
        self.offsets = []
        self.buttons = []

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append(text)
        await asyncio.sleep(0)

    async def answer_inline_query(
        self, inline_query_id, results, current_offset=None, button=None, **kwargs
    ):
        self.answered.append(results)
        self.buttons.append(button)
        self.offsets.append(current_offset)


class FakeJob:
    def schedule_removal(self):
        pass


class FakeJobQueue:
    def __init__(self):
        self.scheduled = []

    def run_once(self, callback, when, data=None, **kwargs):
        self.scheduled.append((callback, when, data))
        return FakeJob()


def _context():
    return SimpleNamespace(bot=FakeBot(), job_queue=FakeJobQueue())


def _chosen(user, result_id, inline_message_id=None):
    return SimpleNamespace(
        chosen_inline_result=SimpleNamespace(
            from_user=user, result_id=result_id, inline_message_id=inline_message_id
        ),
        effective_user=user,
        effective_chat=None,
        effective_message=None,
        message=None,
        callback_query=None,
        inline_query=None,
    )


def _inline_query(user, query='', offset='', chat_type=CHAT.type):
    return SimpleNamespace(
        inline_query=SimpleNamespace(
            from_user=user, id='q1', query=query, offset=offset, chat_type=chat_type
        ),
        effective_user=user,
        effective_chat=None,
        effective_message=None,
        message=None,
        callback_query=None,
        chosen_inline_result=None,
    )


def _result(player, base_id):
    return f'{player.game.id}:{base_id}:{player.anti_cheat}'


async def _act(player, base_id, context=None):
    """Submit an inline result for ``player`` as the current list would encode it."""
    context = context or _context()
    await bot.process_result(_chosen(player.user, _result(player, base_id)), context)
    return context


def _user(user_id):
    return User(user_id, f'user{user_id}', is_bot=False)


@pytest.fixture(autouse=True)
def clean_game_manager():
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
    ):
        index.clear()
    yield
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
    ):
        index.clear()


def _started_game(*users, mode='classic', thread_id=None):
    game = gm.new_game(CHAT, thread_id=thread_id)
    game.mode = mode
    for user in users:
        gm.join_game(user, CHAT, thread_id=thread_id)
    game.start()
    for player in game.players:
        player.draw_first_hand()
    # The first card may already have had an effect; start from a known state.
    game.last_card = c.Card(c.RED, '5')
    game.draw_counter = 0
    game.choosing_color = False
    return game


def _other_player(game):
    return next(p for p in game.players if p is not game.current_player)


@pytest.fixture
def sticker_users():
    users = (_user(8101), _user(8102))
    yield users
    with db_session:
        for user in users:
            row = UserSetting.get(id=user.id)
            if row is not None:
                row.delete()
    user_bot_stickers.cache_clear()
    user_locale_code.cache_clear()


def _message_update(user, chat=CHAT, thread_id=None):
    message = SimpleNamespace(
        chat=chat,
        from_user=user,
        message_id=42,
        is_topic_message=thread_id is not None,
        message_thread_id=thread_id,
    )
    return SimpleNamespace(
        message=message,
        effective_message=message,
        effective_chat=chat,
        effective_user=user,
    )


async def _toggle_stickers(user):
    await settings.toggle_bot_stickers(_message_update(user), _context())


async def _card_result(player, card_id):
    context = _context()
    await bot.reply_to_query(_inline_query(player.user, player.game.id), context)
    return next(
        result
        for result in context.bot.answered[0]
        if result.sticker_file_id == c.STICKERS[card_id]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['classic', 'fast', 'wild', 'text'])
async def test_bot_stickers_follow_the_selected_hand_and_respect_text_mode(
    mode, sticker_users
):
    game = _started_game(*sticker_users, mode=mode, thread_id=7)
    current = game.current_player
    current.cards = [c.Card(c.RED, '3'), c.Card(c.BLUE, '2')]
    assert not user_bot_stickers(current.user.id)
    original = await _card_result(current, 'r_3')
    assert (original.input_message_content is None) == (mode != 'text')

    await _toggle_stickers(current.user)
    assert not user_bot_stickers(current.next.user.id)
    result = await _card_result(current, 'r_3')
    if mode == 'text':
        assert result.input_message_content.message_text == 'Card Played: ❤️3'
    else:
        assert (
            result.input_message_content.message_text
            == f'❤️3 → {current.next.user.mention_html()}'
        )
        assert result.input_message_content.parse_mode == 'HTML'
    # Changing the setting with the picker open only affects future hands.
    await _toggle_stickers(current.user)
    context = _context()
    context.bot = AsyncMock()
    chosen = _chosen(current.user, result.id)
    await bot.process_result(chosen, context)

    assert game.last_card == c.Card(c.RED, '3')
    assert context.bot.send_message.await_args_list[0].kwargs['text'] == 'UNO!'
    if mode == 'text':
        context.bot.send_sticker.assert_not_awaited()
        assert context.bot.send_message.await_args.kwargs['text'].startswith(
            'Next player:'
        )
    else:
        assert context.bot.mock_calls[0][0] == 'send_sticker'
        sticker = context.bot.send_sticker.await_args
        assert sticker.args == (CHAT.id,)
        assert sticker.kwargs['sticker'] == c.STICKERS['r_3']
        assert sticker.kwargs['message_thread_id'] == 7
        _assert_choice(sticker, game)
        assert context.bot.send_message.await_count == 1
        await bot.process_result(chosen, context)
        assert context.bot.send_sticker.await_count == 1


def _assert_choice(call, game):
    button = call.kwargs['reply_markup'].inline_keyboard[0][0]
    assert button.switch_inline_query_current_chat == game.id


@pytest.mark.asyncio
async def test_sticker_uses_username_in_chat_and_next_players_name_on_button(
    sticker_users,
):
    alice = User(sticker_users[0].id, 'Alice', False, username='alice_01')
    bob = User(sticker_users[1].id, 'Bob', False, username='bob_02')
    game = _started_game(alice, bob)
    game.current_player = gm.player_for_user_in_chat(alice, CHAT)
    await _toggle_stickers(alice)
    await _toggle_stickers(bob)
    with db_session:
        UserSetting[bob.id].lang = 'de_DE'
    user_locale_code.cache_clear()
    context = _context()
    context.bot = AsyncMock()
    for mention, label in [
        ('@bob_02', 'Bob, du bist dran!'),
        ('@alice_01', 'Alice, your turn!'),
    ]:
        current = game.current_player
        assert current is not None
        current.cards = [c.Card(c.RED, '3'), c.Card(c.BLUE, '2'), c.Card(c.GREEN, '1')]
        result = await _card_result(current, 'r_3')
        assert result.input_message_content.message_text == f'❤️3 → {mention}'
        await bot.process_result(_chosen(current.user, result.id), context)
        sticker = context.bot.send_sticker.await_args
        _assert_choice(sticker, game)
        assert sticker.kwargs['reply_markup'].inline_keyboard[0][0].text == label
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'card_id, players',
    [
        ('r_3', 2),
        ('r_draw', 3),
        ('r_reverse', 2),
        ('r_reverse', 3),
        ('r_skip', 2),
        ('r_skip', 4),
        (c.DRAW_FOUR, 2),
        (c.CHOOSE, 3),
    ],
)
async def test_bot_sticker_mentions_whoever_must_act_next(
    sticker_users, card_id, players
):
    game = _started_game(*sticker_users)
    game.open = True
    for i in range(2, players):
        gm.join_game(_user(8101 + i), CHAT)
    game.reversed = True
    current = game.current_player
    current.cards = [c.from_str(card_id), c.Card(c.BLUE, '2'), c.Card(c.GREEN, '1')]
    await _toggle_stickers(current.user)
    result = await _card_result(current, card_id)
    context = _context()
    context.bot = AsyncMock()
    await bot.process_result(_chosen(current.user, result.id), context)

    if game.current_player is current:
        assert '→' not in result.input_message_content.message_text
    else:
        assert result.input_message_content.message_text.endswith(
            ' → ' + game.current_player.user.mention_html()
        )
    _assert_choice(context.bot.send_sticker.await_args, game)
    context.bot.send_message.assert_not_awaited()


async def _inline_colors(player):
    context = _context()
    await bot.reply_to_query(_inline_query(player.user, player.game.id), context)
    *colors, hand = context.bot.answered[0]
    assert hand.id == _result(player, 'hand')
    return colors


@pytest.mark.asyncio
@pytest.mark.parametrize('card_id', [c.CHOOSE, c.DRAW_FOUR])
async def test_inline_color_choice_prompts_the_next_player_on_the_color_message(
    sticker_users, card_id, monkeypatch
):
    alice = sticker_users[0]
    bob = User(sticker_users[1].id, 'Bob', False, username='bob_02')
    game = _started_game(alice, bob, mode='fast', thread_id=7)
    game.current_player = gm.player_for_user_in_chat(alice, CHAT, thread_id=7)
    current = game.current_player
    assert current is not None
    game.translate = True
    with db_session:
        UserSetting(id=alice.id, lang='de_DE')
    user_locale_code.cache_clear()
    current.cards = [c.from_str(card_id), c.Card(c.BLUE, '2'), c.Card(c.GREEN, '1')]
    context = _context()
    context.bot = AsyncMock()
    context.bot.send_message.return_value = SimpleNamespace(message_id=98)
    await _act(current, card_id, context)
    assert game.color_message_id == 98

    colors = await _inline_colors(current)
    assert len(colors) == len(c.COLORS)
    for color, result in zip(c.COLORS, colors, strict=True):
        assert result.id == _result(current, f'{color}@{bob.id}')
        assert result.input_message_content.parse_mode == 'HTML'
        assert result.input_message_content.message_text.endswith(' → @bob_02')
        # The next player only needs a hand button, not another color picker.
        ((button,),) = result.reply_markup.inline_keyboard
        assert button.text == 'Bob, your turn!'
        assert button.switch_inline_query_current_chat == game.id
    blue = colors[c.COLORS.index(c.BLUE)]
    assert blue.input_message_content.message_text == '💙 Blau\n💙 Blue → @bob_02'
    context.bot.reset_mock()
    monkeypatch.setenv('PTB_TIMEDELTA', '1')
    context.bot.edit_message_reply_markup.side_effect = RetryAfter(1)
    await bot.process_result(_chosen(alice, blue.id), context)
    await bot.drain_background_tasks()

    context.bot.send_message.assert_not_awaited()
    context.bot.edit_message_reply_markup.assert_awaited_once_with(
        chat_id=CHAT.id, message_id=98, reply_markup=None
    )
    assert game.color_message_id is None
    assert not game.choosing_color
    assert game.last_card.color == c.BLUE
    assert game.draw_counter == (4 if card_id == c.DRAW_FOUR else 0)
    assert game.current_player is current.next
    assert context.job_queue.scheduled[-1][2].player is current.next


def _tap_color(player, button, thread_id=None):
    update = _message_update(player.user, thread_id=thread_id)
    update.callback_query = SimpleNamespace(
        id='tap',
        from_user=player.user,
        data=button.callback_data,
        message=update.message,
    )
    return update


@pytest.mark.asyncio
@pytest.mark.parametrize('card_id', [c.CHOOSE, c.DRAW_FOUR])
async def test_color_buttons_under_the_sticker_finish_the_move_in_one_tap(
    sticker_users, card_id
):
    game = _started_game(*sticker_users, mode='fast', thread_id=7)
    current = game.current_player
    current.cards = [c.from_str(card_id), c.Card(c.BLUE, '2'), c.Card(c.GREEN, '1')]
    await _toggle_stickers(current.user)
    result = await _card_result(current, card_id)
    context = _context()
    context.bot = AsyncMock()
    context.bot.send_sticker.return_value = SimpleNamespace(message_id=42)
    await bot.process_result(_chosen(current.user, result.id), context)

    context.bot.send_message.assert_not_awaited()
    sticker = context.bot.send_sticker.await_args
    keyboard = sticker.kwargs['reply_markup'].inline_keyboard
    assert keyboard[0][0].text == f'{current.user.first_name}, choose a color!'
    assert keyboard[0][0].switch_inline_query_current_chat == game.id
    colors = [button for row in keyboard[1:] for button in row]
    assert [button.text for button in colors] == [
        '❤️ Red',
        '💙 Blue',
        '💚 Green',
        '💛 Yellow',
    ]
    assert all(len(button.callback_data.encode()) <= 64 for button in colors)
    for player, topic in [(current.next, 7), (current, 8)]:
        await bot.choose_color(_tap_color(player, colors[0], topic), context)
        assert context.bot.answer_callback_query.await_args.kwargs['text']
        assert game.choosing_color
        assert current.anti_cheat == 1
        context.bot.send_message.assert_not_awaited()
        context.bot.edit_message_reply_markup.assert_not_called()

    await bot.choose_color(_tap_color(current, colors[1], 7), context)
    await bot.drain_background_tasks()
    context.bot.edit_message_reply_markup.assert_awaited_once_with(
        chat_id=CHAT.id, message_id=42, reply_markup=None
    )
    assert current.anti_cheat == 2
    assert not game.choosing_color
    assert game.last_card.color == c.BLUE
    assert game.draw_counter == (4 if card_id == c.DRAW_FOUR else 0)
    assert game.current_player is current.next
    assert context.job_queue.scheduled[-1][2].player is current.next
    context.bot.send_message.assert_awaited_once()
    prompt = context.bot.send_message.await_args
    assert prompt.kwargs['message_thread_id'] == 7
    assert (
        prompt.kwargs['text']
        == f'💙 Blue\nNext player: {current.next.user.mention_html()}'
    )
    _assert_choice(prompt, game)

    await bot.choose_color(_tap_color(current, colors[2], 7), context)
    context.bot.edit_message_reply_markup.assert_called_once()
    assert game.last_card.color == c.BLUE
    assert context.bot.answer_callback_query.await_count == 4
    context.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_old_color_button_cannot_act_on_a_new_wild_from_the_same_player():
    game = _started_game(_user(1), _user(2), mode='text')
    current = game.current_player
    current.cards = [c.from_str(c.CHOOSE), c.from_str(c.CHOOSE), c.Card(c.RED, '4')]
    current.next.cards = [c.Card(c.RED, '7'), c.Card(c.RED, '5')]
    context = _context()
    context.bot = AsyncMock()
    await _act(current, c.CHOOSE, context)
    markup = context.bot.send_message.await_args.kwargs['reply_markup']
    old_button = markup.inline_keyboard[1][0]
    await _act(current, c.RED, context)
    await _act(current.next, 'r_7', context)
    await _act(current, c.CHOOSE, context)
    context.bot.reset_mock()

    await bot.choose_color(_tap_color(current, old_button), context)

    assert game.choosing_color
    assert game.last_card.color is None
    context.bot.send_message.assert_not_awaited()
    assert context.bot.answer_callback_query.await_args.kwargs['text']


@pytest.mark.asyncio
async def test_delayed_inline_color_after_button_is_ignored_even_during_another_choice():
    game = _started_game(_user(1), _user(2), mode='fast')
    current = game.current_player
    current.cards = [c.from_str(c.CHOOSE), c.from_str(c.CHOOSE), c.Card(c.RED, '4')]
    current.next.cards = [c.Card(c.RED, '7'), c.Card(c.RED, '5')]
    context = _context()
    context.bot = AsyncMock()
    await _act(current, c.CHOOSE, context)
    red = context.bot.send_message.await_args.kwargs['reply_markup'].inline_keyboard[1][
        0
    ]
    stale_id = (await _inline_colors(current))[1].id
    await bot.choose_color(_tap_color(current, red), context)
    await bot.drain_background_tasks()

    async def check_stale():
        context.bot.reset_mock()
        job = game.job
        await bot.process_result(_chosen(current.user, stale_id), context)
        assert not context.bot.method_calls
        # A message with a button can be edited, so the chat does not keep
        # a color that was never played.
        await bot.process_result(_chosen(current.user, stale_id, 'inline1'), context)
        await bot.drain_background_tasks()
        context.bot.edit_message_text.assert_awaited_once_with(
            text='This color choice has expired.', inline_message_id='inline1'
        )
        assert len(context.bot.method_calls) == 1
        assert game.job is job

    await check_stale()
    assert game.last_card.color == c.RED
    await _act(current.next, 'r_7', context)
    await _act(current, c.CHOOSE, context)
    await check_stale()
    assert game.choosing_color
    assert game.last_card.color is None


@pytest.mark.asyncio
async def test_late_join_changes_reverse_target_and_moves_button_to_correction(
    sticker_users,
):
    game = _started_game(*sticker_users, thread_id=7)
    current = game.current_player
    current.cards = [
        c.Card(c.RED, c.REVERSE),
        c.Card(c.BLUE, '2'),
        c.Card(c.GREEN, '1'),
    ]
    await _toggle_stickers(current.user)
    result = await _card_result(current, 'r_reverse')
    assert '→' not in result.input_message_content.message_text

    # Reverse would have given the same player another turn in a two-player game.
    newcomer = User(8103, 'A & <B>', is_bot=False)
    game.open = True
    gm.join_game(newcomer, CHAT, thread_id=7)
    context = _context()
    context.bot = AsyncMock()
    await bot.process_result(_chosen(current.user, result.id), context)

    assert game.current_player.user == newcomer
    assert context.bot.send_sticker.await_args.kwargs.get('reply_markup') is None
    context.bot.send_message.assert_awaited_once()
    correction = context.bot.send_message.await_args
    assert (
        correction.kwargs['text']
        == 'Next player: <a href="tg://user?id=8103">A &amp; &lt;B&gt;</a>'
    )
    assert correction.kwargs['parse_mode'] == 'HTML'
    assert correction.kwargs['message_thread_id'] == 7
    _assert_choice(correction, game)
    assert (
        correction.kwargs['reply_markup'].inline_keyboard[0][0].text
        == 'A & <B>, your turn!'
    )


@pytest.mark.asyncio
async def test_game_ending_bot_sticker_has_no_mention_or_button(sticker_users):
    game = _started_game(*sticker_users)
    current = game.current_player
    current.cards = [c.Card(c.RED, '3')]
    await _toggle_stickers(current.user)
    result = await _card_result(current, 'r_3')
    assert result.input_message_content.message_text == '❤️3'
    context = _context()
    context.bot = AsyncMock()
    await bot.process_result(_chosen(current.user, result.id), context)

    assert game.id not in gm.games_by_id
    assert context.bot.send_sticker.await_args.kwargs.get('reply_markup') is None
    assert context.bot.send_message.await_args.kwargs['text'] == 'Game ended!'


@pytest.mark.asyncio
async def test_failed_bot_sticker_still_prompts_for_colour(sticker_users):
    game = _started_game(*sticker_users)
    current = game.current_player
    current.cards = [c.Card(None, None, c.DRAW_FOUR), c.Card(c.BLUE, '2')]
    await _toggle_stickers(current.user)
    result = await _card_result(current, c.DRAW_FOUR)
    assert result.input_message_content.message_text == '⬛️+4'
    context = _context()
    context.bot = AsyncMock()
    context.bot.send_sticker = AsyncMock(side_effect=Forbidden('No stickers'))
    await bot.process_result(_chosen(current.user, result.id), context)

    assert game.choosing_color
    assert context.bot.send_message.await_args_list[0].kwargs['text'] == 'UNO!'
    fallback = context.bot.send_message.await_args
    assert fallback.kwargs['text'] == f'{current.user.mention_html()}, choose a color!'
    assert fallback.kwargs['reply_markup'].inline_keyboard[1][0].text == '❤️ Red'
    _assert_choice(fallback, game)
    await _act(current, c.BLUE, context)
    assert context.bot.send_sticker.await_count == 1


@pytest.mark.asyncio
async def test_group_toggle_replies_to_the_command_in_its_topic(sticker_users):
    update = _message_update(sticker_users[0], thread_id=7)
    context = SimpleNamespace(bot=AsyncMock())
    await settings.toggle_bot_stickers(update, context)
    reply = context.bot.send_message.await_args.kwargs
    assert reply['text'] == "I'll send your card stickers."
    assert reply['reply_to_message_id'] == update.message.message_id
    assert reply['message_thread_id'] == 7
    assert reply.get('reply_markup') is None
    await settings.toggle_bot_stickers(update, context)
    assert (
        context.bot.send_message.await_args.kwargs['text']
        == "You'll send your own card stickers."
    )


@pytest.mark.asyncio
async def test_private_toggle_does_not_open_settings(sticker_users):
    user = sticker_users[0]
    update = _message_update(user, Chat(user.id, 'private'))
    context = SimpleNamespace(bot=AsyncMock())
    await settings.toggle_bot_stickers(update, context)
    assert user_bot_stickers(user.id)
    assert context.bot.send_message.await_args.kwargs.get('reply_markup') is None


@pytest.mark.asyncio
async def test_private_settings_keyboard_switches_sticker_sender(sticker_users):
    user = sticker_users[0]
    update = _message_update(user, Chat(user.id, 'private'))
    context = SimpleNamespace(bot=AsyncMock(), match=None)
    await settings.show_settings(update, context)
    assert not user_bot_stickers(user.id)
    for emoji, enabled in [('🤖', True), ('👤', False)]:
        keyboard = context.bot.send_message.await_args.kwargs['reply_markup'].keyboard
        assert any(row[0].text.startswith(emoji) for row in keyboard)
        context.match = [None, emoji]
        await settings.kb_select(update, context)
        assert user_bot_stickers(user.id) is enabled
        with db_session:
            assert UserSetting[user.id].bot_stickers is enabled


@pytest.mark.asyncio
async def test_a_fresh_list_fetched_during_the_send_cannot_draw_again():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.waiting_time = 1  # Send a timer reset notice during the draw.
    before = len(current.cards)
    context = _context()

    first = bot.process_result(_chosen(current.user, _result(current, 'draw')), context)

    async def second():
        await asyncio.sleep(0)  # the first move is now inside its send
        # An inline query answered in that window carries the new anti_cheat.
        await bot.process_result(
            _chosen(current.user, _result(current, 'draw')), context
        )

    await asyncio.gather(first, second())

    assert len(current.cards) == before + 1
    assert current.drew


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['pass', 'pass@123'])
async def test_pass_needs_a_draw_first(action):
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player

    await _act(current, action)
    assert game.current_player is current

    await _act(current, 'draw')
    assert game.current_player is current
    await _act(current, 'pass')
    assert game.current_player is not current


@pytest.mark.asyncio
@pytest.mark.parametrize('drawn', ['b_4', 'r_4'])
async def test_draw_has_one_inline_prompt_whether_or_not_the_card_is_playable(
    drawn, sticker_users
):
    game = _started_game(*sticker_users, mode='fast', thread_id=7)
    game.translate = True
    current = game.current_player
    with db_session:
        UserSetting(id=current.next.user.id, lang='de_DE')
    user_locale_code.cache_clear()
    current.cards = [c.Card(c.RED, '7')]  # An older playable card does not count.
    game.deck.cards.append(c.from_str(drawn))
    result = await _card_result(current, 'option_draw')
    assert (
        result.input_message_content.message_text == 'Drawing 1 card\nIch ziehe 1 Karte'
    )
    button = result.reply_markup.inline_keyboard[0][0]
    assert button.text == f'{current.user.first_name}, play or pass!'
    assert button.switch_inline_query_current_chat == game.id
    context = _context()
    context.bot = AsyncMock()

    await bot.process_result(_chosen(current.user, result.id), context)

    assert current.cards[-1] == c.from_str(drawn)
    assert game.current_player is current
    assert context.job_queue.scheduled[-1][2].player is current
    assert not context.bot.method_calls
    await bot.reply_to_query(
        _inline_query(current.user, button.switch_inline_query_current_chat), context
    )
    hand = context.bot.answer_inline_query.await_args.args[1]
    passing = hand[0]
    following = current.next.user
    assert passing.sticker_file_id == c.STICKERS['option_pass']
    assert passing.id == _result(current, f'pass@{following.id}')
    assert (
        passing.input_message_content.message_text
        == f'Pass\nPasse → {following.mention_html()}'
    )
    assert passing.input_message_content.parse_mode == 'HTML'
    pass_button = passing.reply_markup.inline_keyboard[0][0]
    assert pass_button.text == f'{following.first_name}, du bist dran!'
    assert pass_button.switch_inline_query_current_chat == game.id
    context.bot.reset_mock()
    await bot.process_result(_chosen(current.user, passing.id), context)
    assert game.current_player is current.next
    assert context.job_queue.scheduled[-1][2].player is current.next
    assert not context.bot.method_calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'penalty, expected',
    [(None, 'Pass'), (2, 'Drawing 2 cards'), (4, 'Drawing 4 cards')],
)
async def test_pass_and_penalty_draw_mention_the_next_player_inline(
    penalty, expected, sticker_users
):
    alice = sticker_users[0]
    bob = User(sticker_users[1].id, 'Bob', False, username='bob_02')
    game = _started_game(alice, bob, mode='text')
    game.current_player = gm.player_for_user_in_chat(alice, CHAT)
    current = game.current_player
    assert current is not None
    with db_session:
        UserSetting(id=bob.id, lang='de_DE')
    user_locale_code.cache_clear()
    game.translate = False
    game.deck.cards.extend([c.Card(c.RED, '7') for _ in range(penalty or 1)])
    if penalty is None:
        await _act(current, 'draw')
        result = await _card_result(current, 'option_pass')
    else:
        game.last_card = (
            c.Card(c.RED, c.DRAW_TWO)
            if penalty == 2
            else c.Card(c.RED, None, c.DRAW_FOUR)
        )
        game.draw_counter = penalty
        result = await _card_result(current, 'option_draw')
    assert result.input_message_content.message_text == f'{expected} → @bob_02'
    button = result.reply_markup.inline_keyboard[0][0]
    assert button.text == 'Bob, du bist dran!'
    assert button.switch_inline_query_current_chat == game.id
    context = _context()
    context.bot = AsyncMock()

    await bot.process_result(_chosen(current.user, result.id), context)

    assert not context.bot.method_calls
    assert game.current_player is current.next
    assert game.draw_counter == 0
    assert current.cards[-1] == c.Card(c.RED, '7')


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['pass', 'draw', 'color'])
async def test_inline_prompt_is_corrected_if_the_next_player_left(action):
    game = _started_game(_user(1), _user(2), _user(3), thread_id=7)
    current = game.current_player
    if action == 'color':
        current.cards = [c.from_str(c.CHOOSE), c.Card(c.BLUE, '2')]
        await _act(current, c.CHOOSE)
        result = (await _inline_colors(current))[0]
    else:
        if action == 'pass':
            await _act(current, 'draw')
        else:
            game.last_card = c.Card(c.RED, c.DRAW_TWO)
            game.draw_counter = 2
        result = await _card_result(current, f'option_{action}')
    assert result.input_message_content.message_text.endswith(
        current.next.user.mention_html()
    )
    gm.leave_game(current.next.user, CHAT, thread_id=7)
    context = _context()
    context.bot = AsyncMock()

    await bot.process_result(_chosen(current.user, result.id), context)

    context.bot.send_message.assert_awaited_once()
    correction = context.bot.send_message.await_args
    assert correction.kwargs['message_thread_id'] == 7
    assert (
        correction.kwargs['text'] == f'Next player: {current.next.user.mention_html()}'
    )
    _assert_choice(correction, game)


@pytest.mark.asyncio
async def test_non_current_player_cannot_play_a_card():
    game = _started_game(_user(1), _user(2), _user(3))
    other = _other_player(game)
    other.cards = [c.Card(c.RED, '7')]  # would match the last card
    anti_cheat, bluffing = other.anti_cheat, other.bluffing

    context = await _act(other, 'r_7')

    assert other.cards == [c.Card(c.RED, '7')]
    assert other.anti_cheat == anti_cheat
    assert other.bluffing is bluffing
    assert context.bot.sent == []


@pytest.mark.asyncio
async def test_colour_chooser_cannot_draw_pass_or_call_bluff():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.cards = [c.Card(None, None, c.DRAW_FOUR), c.Card(c.BLUE, '2')]

    await _act(current, c.DRAW_FOUR)
    assert game.choosing_color
    assert game.current_player is current

    for action in ('draw', 'pass', 'call_bluff'):
        before = len(current.cards)
        await _act(current, action)
        assert len(current.cards) == before
        assert game.choosing_color
        assert game.current_player is current


@pytest.mark.asyncio
async def test_next_player_cannot_draw_while_a_colour_choice_is_pending():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.cards = [c.Card(None, None, c.DRAW_FOUR), c.Card(c.BLUE, '2')]
    await _act(current, c.DRAW_FOUR)
    following = current.next
    before = len(following.cards)

    await _act(following, 'draw')

    assert len(following.cards) == before
    assert game.draw_counter == 4
    assert game.current_player is current


@pytest.mark.asyncio
async def test_card_that_is_not_playable_is_rejected_without_side_effects():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.cards = [c.Card(c.BLUE, '2'), c.Card(c.GREEN, '9')]
    anti_cheat, bluffing = current.anti_cheat, current.bluffing

    for base_id in ('b_2', 'g_9', 'r_5', 'not_a_card', 'r_5_x'):
        context = await _act(current, base_id)
        assert context.bot.sent == []

    assert current.cards == [c.Card(c.BLUE, '2'), c.Card(c.GREEN, '9')]
    assert current.anti_cheat == anti_cheat
    assert current.bluffing is bluffing
    assert game.current_player is current


@pytest.mark.asyncio
async def test_mode_change_only_by_the_creator_and_only_before_start():
    creator, other = _user(1), _user(2)
    game = gm.new_game(CHAT)
    game.mode = 'classic'
    game.owner.append(creator.id)
    gm.join_game(creator, CHAT)
    gm.join_game(other, CHAT)
    creator_player = gm.player_for_user_in_chat(creator, CHAT)
    other_player = gm.player_for_user_in_chat(other, CHAT)

    await _act(other_player, 'mode_wild')
    assert game.mode == 'classic'

    await _act(creator_player, 'mode_wild')
    assert game.mode == 'wild'

    game.start()
    await _act(creator_player, 'mode_fast')
    assert game.mode == 'wild'


@pytest.mark.asyncio
async def test_bluff_call_against_a_real_bluff_returns_the_cards():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    following = current.next
    # Holding red while playing a +4 on a red card is a bluff.
    current.cards = [
        c.Card(c.RED, '9'),
        c.Card(None, None, c.DRAW_FOUR),
        c.Card(c.GREEN, '3'),
    ]

    await _act(current, c.DRAW_FOUR)
    assert current.bluffing is True

    await _act(current, c.BLUE)
    assert game.current_player is following
    assert game.last_card.color == c.BLUE

    before_current, before_following = len(current.cards), len(following.cards)
    context = await _act(following, 'call_bluff')

    assert len(current.cards) == before_current + 4
    assert len(following.cards) == before_following
    assert game.draw_counter == 0
    assert game.current_player is following.next
    assert context.bot.sent[0].startswith('Bluff called!')


async def _bluffed_draw_four(game):
    """The current player bluffs with a +4 and picks blue. Returns them."""
    bluffer = game.current_player
    bluffer.cards = [c.Card(c.RED, '9'), c.Card(None, None, c.DRAW_FOUR)]
    await _act(bluffer, c.DRAW_FOUR)
    await _act(bluffer, c.BLUE)
    assert bluffer.bluffing is True
    return bluffer


@pytest.mark.asyncio
async def test_bluff_call_after_a_late_join_goes_to_the_draw_four_player():
    game = _started_game(_user(1), _user(2), _user(3))
    game.open = True
    bluffer = await _bluffed_draw_four(game)
    following = game.current_player
    # A late joiner sits down right before the current player.
    gm.join_game(_user(4), CHAT)
    newcomer = following.prev
    assert newcomer is not bluffer
    before_bluffer, before_newcomer = len(bluffer.cards), len(newcomer.cards)

    context = await _act(following, 'call_bluff')

    assert len(bluffer.cards) == before_bluffer + 4
    assert len(newcomer.cards) == before_newcomer
    assert context.bot.sent[0].startswith('Bluff called!')


@pytest.mark.asyncio
async def test_no_bluff_call_once_the_draw_four_player_left():
    game = _started_game(_user(1), _user(2), _user(3), _user(4))
    bluffer = await _bluffed_draw_four(game)
    following = game.current_player
    gm.leave_game(bluffer.user, CHAT)
    hand = len(following.cards)

    context = await _act(following, 'call_bluff')

    assert game.bluff_target() is None
    assert game.current_player is following
    assert game.draw_counter == 4
    assert len(following.cards) == hand
    assert context.bot.sent == []


@pytest.mark.asyncio
async def test_result_for_an_ended_game_tells_the_user_by_direct_message():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    result_id = _result(current, 'draw')
    gm.end_game(game)
    context = _context()

    await bot.process_result(_chosen(current.user, result_id), context)

    assert context.bot.sent == ['This game has already ended.']


@pytest.mark.asyncio
async def test_result_from_a_player_who_left_tells_them_by_direct_message():
    game = _started_game(_user(1), _user(2), _user(3))
    other = _other_player(game)
    result_id = _result(other, 'draw')
    gm.leave_game(other.user, CHAT)
    context = _context()

    await bot.process_result(_chosen(other.user, result_id), context)

    assert context.bot.sent == ['You are no longer in this game.']


def test_chosen_result_is_attributed_to_the_game_in_its_result_id():
    """Locales come from the game the result belongs to, even when the user
    has selected a different game for inline queries."""
    from internationalization import _user_chat_from_update

    user = _user(1)
    gm.new_game(CHAT)
    gm.join_game(user, CHAT)
    other_chat = Chat(21, 'supergroup', title='Other')
    gm.new_game(other_chat, thread_id=7)
    gm.join_game(user, other_chat, thread_id=7)
    current = gm.player_for_user_in_chat(user, CHAT)
    assert current is not None
    gm.userid_current[user.id] = current
    player_b = gm.player_for_user_in_chat(user, other_chat, thread_id=7)
    assert player_b is not None

    _, chat, thread_id = _user_chat_from_update(
        _chosen(user, _result(player_b, 'draw'))
    )
    assert chat is other_chat
    assert thread_id == 7

    # A result without a game, and a plain inline query, use the selection.
    assert _user_chat_from_update(_chosen(user, 'none:nogame:0'))[1] is CHAT
    assert _user_chat_from_update(_inline_query(user))[1] is CHAT

    # An inline query from a turn button names its game.
    assert (
        _user_chat_from_update(_inline_query(user, player_b.game.id))[1] is other_chat
    )


def _two_games(user):
    """``user`` plays in a game here and in one elsewhere, with this one
    selected. Returns the other game."""
    _started_game(user, _user(2))
    other_chat = Chat(21, 'supergroup', title='Other')
    other = gm.new_game(other_chat)
    gm.join_game(user, other_chat)
    gm.join_game(_user(3), other_chat)
    current = gm.player_for_user_in_chat(user, CHAT)
    assert current is not None
    gm.userid_current[user.id] = current
    return other


def _answered_game_ids(context):
    return {result.id.split(':')[0] for result in context.bot.answered[0]}


@pytest.mark.asyncio
@pytest.mark.parametrize('action', ['draw', 'pass', 'penalty', 'color'])
async def test_hand_typed_actions_always_prompt_the_game_topic(action):
    game = _started_game(_user(1), _user(2), mode='fast', thread_id=7)
    player = game.current_player
    if action == 'pass':
        await _act(player, 'draw')
    elif action == 'penalty':
        game.last_card = c.Card(c.RED, c.DRAW_TWO)
        game.draw_counter = 2
    elif action == 'color':
        player.cards = [c.from_str(c.CHOOSE), c.Card(c.BLUE, '2')]
        await _act(player, c.CHOOSE)
    context = _context()
    await bot.reply_to_query(_inline_query(player.user), context)
    result = context.bot.answered[0][0]
    assert result.reply_markup is None
    assert '→' not in result.input_message_content.message_text
    context.bot = AsyncMock()
    await bot.process_result(_chosen(player.user, result.id), context)
    assert game.current_player is (player if action == 'draw' else player.next)
    context.bot.send_message.assert_awaited_once()
    prompt = context.bot.send_message.await_args
    assert prompt.args == (CHAT.id,)
    assert prompt.kwargs['message_thread_id'] == 7
    _assert_choice(prompt, game)
    if action == 'draw':
        assert (
            prompt.kwargs['reply_markup']
            .inline_keyboard[0][0]
            .text.endswith('play or pass!')
        )


@pytest.mark.asyncio
@pytest.mark.parametrize('chat_type', ['sender', 'private', 'channel', 'group'])
async def test_incompatible_chat_type_can_only_preview_cards_even_with_game_id(
    chat_type,
):
    game = _started_game(_user(1), _user(2))
    player = game.current_player
    player.cards = [c.Card(c.RED, '3'), c.from_str(c.CHOOSE)]
    context = _context()
    await bot.reply_to_query(
        _inline_query(player.user, game.id, chat_type=chat_type), context
    )
    assert _cards(context.bot.answered[0]) == ['grey', 'grey']
    assert len(context.bot.answered[0]) == 2
    (button,) = context.bot.buttons
    assert button.text == 'Wrong chat! Your game is in Group.'


@pytest.mark.asyncio
@pytest.mark.parametrize('is_creator', [True, False])
async def test_lobby_opened_from_another_chat_type_names_the_right_group(is_creator):
    game = gm.new_game(CHAT)
    user = _user(1)
    gm.join_game(user, CHAT)
    if is_creator:
        game.owner.append(user.id)
    context = _context()

    await bot.reply_to_query(_inline_query(user, game.id, chat_type='private'), context)

    (result,) = context.bot.answered[0]
    assert result.title == "The game wasn't started yet"
    (button,) = context.bot.buttons
    assert button.text == 'Wrong chat! Your game is in Group.'

    # In a chat of the right type the creator still gets the modes.
    await bot.reply_to_query(_inline_query(user, game.id), context)
    assert len(context.bot.answered[1]) == (4 if is_creator else 1)
    assert context.bot.buttons[1] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('use_id', [True, False])
async def test_bot_sticker_prompt_falls_back_without_chat_type_or_game_id(
    sticker_users, use_id
):
    game = _started_game(*sticker_users, thread_id=7)
    player = game.current_player
    player.cards = [c.from_str(k) for k in ('r_3', 'b_2', 'g_0')]
    await _toggle_stickers(player.user)
    context = _context()
    query = (
        _inline_query(player.user, game.id, chat_type=None)
        if use_id
        else _inline_query(player.user)
    )
    await bot.reply_to_query(query, context)
    result = next(
        r for r in context.bot.answered[0] if r.sticker_file_id == c.STICKERS['r_3']
    )
    assert result.input_message_content.message_text == '❤️3'
    context.bot = AsyncMock()
    await bot.process_result(_chosen(player.user, result.id), context)
    context.bot.send_sticker.assert_awaited_once()
    context.bot.send_message.assert_awaited_once()
    _assert_choice(context.bot.send_message.await_args, game)


@pytest.mark.asyncio
async def test_inline_query_with_a_game_id_opens_that_game_and_selects_it():
    user = _user(1)
    other = _two_games(user)
    context = _context()

    await bot.reply_to_query(_inline_query(user, other.id), context)

    assert _answered_game_ids(context) == {other.id}
    assert gm.userid_current[user.id].game is other

    # Typing @bot by hand afterwards stays in that game.
    context = _context()
    await bot.reply_to_query(_inline_query(user), context)
    assert _answered_game_ids(context) == {other.id}


@pytest.mark.asyncio
@pytest.mark.parametrize('query', ['', 'ended0000000', 'some text'])
async def test_inline_query_without_a_known_game_id_uses_the_selection(query):
    user = _user(1)
    _two_games(user)
    selected = gm.userid_current[user.id].game
    context = _context()

    await bot.reply_to_query(_inline_query(user, query), context)

    assert _answered_game_ids(context) == {selected.id}


@pytest.mark.asyncio
async def test_inline_query_for_a_game_the_user_is_not_in_uses_the_selection():
    user = _user(1)
    _two_games(user)
    selected = gm.userid_current[user.id].game
    stranger_chat = Chat(22, 'supergroup', title='Stranger')
    strangers = gm.new_game(stranger_chat)
    gm.join_game(_user(4), stranger_chat)
    context = _context()

    await bot.reply_to_query(_inline_query(user, strangers.id), context)

    assert _answered_game_ids(context) == {selected.id}
    assert gm.userid_current[user.id].game is selected


@pytest.mark.asyncio
async def test_turn_button_names_the_next_player_with_default_stickers(sticker_users):
    game = _started_game(*sticker_users)
    current = game.current_player
    current.cards = [c.Card(c.RED, '7'), c.Card(c.BLUE, '2')]
    result = await _card_result(current, 'r_7')
    assert result.input_message_content is None
    context = _context()
    context.bot = AsyncMock()
    await bot.process_result(_chosen(current.user, result.id), context)

    context.bot.send_sticker.assert_not_awaited()
    prompt = context.bot.send_message.await_args
    button = prompt.kwargs['reply_markup'].inline_keyboard[0][0]
    assert button.text == f'{game.current_player.user.first_name}, your turn!'
    assert button.switch_inline_query_current_chat == game.id


@pytest.mark.asyncio
async def test_inline_list_offers_no_draw_to_the_next_player_during_colour_choice():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.cards = [c.Card(None, None, c.DRAW_FOUR), c.Card(c.BLUE, '2')]
    await _act(current, c.DRAW_FOUR)
    following = current.next
    context = _context()

    await bot.reply_to_query(_inline_query(following.user), context)

    base_ids = [result.id.split(':')[1] for result in context.bot.answered[0]]
    assert 'draw' not in base_ids


def _big_hand():
    """62 cards: three playable on a red 5, the rest greyed out."""
    return (
        [c.Card(c.GREEN, '3')] * 30
        + [c.Card(c.YELLOW, '9')] * 29
        + [c.Card(c.RED, '7'), c.Card(c.BLUE, '5'), c.Card(None, None, c.DRAW_FOUR)]
    )


def _cards(results):
    """Hand cards in a result list: playable ones by name, greyed-out ones
    (uuid ids) as 'grey'."""
    base_ids = [result.id.split(':')[1] for result in results]
    return [
        b if len(b) != 32 + 4 else 'grey'
        for b in base_ids
        if b not in ('draw', 'gameinfo')
    ]


@pytest.mark.asyncio
async def test_first_page_of_a_big_hand_has_every_option_and_playable_card():
    game = _started_game(_user(1), _user(2))
    current = game.current_player
    current.cards = _big_hand()
    context = _context()

    await bot.reply_to_query(_inline_query(current.user), context)

    results = context.bot.answered[0]
    base_ids = [result.id.split(':')[1] for result in results]
    assert context.bot.offsets == ['']
    assert len(results) == 64  # draw, 62 cards, game info
    first_page = base_ids[:50]
    assert first_page[0] == 'draw'
    assert first_page[-1] == 'gameinfo'
    assert {'r_7', 'b_5', 'draw_four'} <= set(first_page)
    assert _cards(results[50:]) == ['grey'] * 14


@pytest.mark.asyncio
async def test_playable_cards_beyond_the_first_page_stay_playable():
    """A bigger deck could give more than 50 playable cards."""
    game = _started_game(_user(1), _user(2))
    current = game.current_player
    every_card = [c.Card(color, value) for color in c.COLORS for value in c.VALUES] + [
        c.Card(None, None, c.CHOOSE),
        c.Card(None, None, c.DRAW_FOUR),
    ]
    current.cards = every_card + [c.Card(c.BLUE, '3')]
    current.playable_cards = lambda: every_card
    context = _context()

    await bot.reply_to_query(_inline_query(current.user), context)

    results = context.bot.answered[0]
    assert _cards(results) == sorted(str(card) for card in every_card) + ['grey']
    assert results[-2].id.split(':')[1] == 'gameinfo'


@pytest.mark.asyncio
async def test_inline_list_of_a_big_hand_pages_for_a_waiting_player():
    game = _started_game(_user(1), _user(2))
    waiting = game.current_player.next
    waiting.cards = _big_hand()
    context = _context()

    await bot.reply_to_query(_inline_query(waiting.user, offset='1'), context)

    assert len(context.bot.answered[0]) == 62
    assert context.bot.offsets == ['1']


@pytest.mark.asyncio
async def test_inline_offset_from_the_client_must_be_a_number():
    game = _started_game(_user(1), _user(2))
    context = _context()

    await bot.reply_to_query(
        _inline_query(game.current_player.user, offset='x'), context
    )

    assert context.bot.offsets == ['']


@pytest.fixture
def features(monkeypatch):
    counts = Counter()
    monkeypatch.setattr(load_stats, 'feature_counts', counts)
    return counts


@pytest.mark.asyncio
async def test_colors_are_counted_by_button_and_list(features):
    game = _started_game(_user(1), _user(2))
    context = _context()
    context.bot = AsyncMock()
    for by_button in (True, False):
        current = game.current_player
        current.cards = [c.from_str(c.CHOOSE), c.Card(c.BLUE, '2'), c.Card(c.RED, '1')]
        game.last_card = c.Card(c.RED, '5')
        await _act(current, c.CHOOSE, context)
        markup = context.bot.send_message.await_args.kwargs['reply_markup']
        if by_button:
            red = markup.inline_keyboard[1][0]
            await bot.choose_color(_tap_color(current, red), context)
        else:
            await _act(current, c.RED, context)
    await bot.drain_background_tasks()

    assert features == {'color button': 1, 'color list': 1}


@pytest.mark.asyncio
async def test_sticker_setting_is_unset_until_the_user_chooses(sticker_users):
    user = sticker_users[0]

    def stored():
        with db_session:
            return UserSetting.get(id=user.id).bot_stickers

    with db_session:
        UserSetting(id=user.id)
    assert stored() is None
    assert user_bot_stickers(user.id) is False
    await _toggle_stickers(user)
    assert stored() is True
    await _toggle_stickers(user)
    assert stored() is False


@pytest.mark.asyncio
async def test_sticker_setting_is_counted_when_it_changes(sticker_users, features):
    user = sticker_users[0]
    await _toggle_stickers(user)
    await settings._set_bot_stickers(AsyncMock(), _message_update(user).message, True)
    assert features == {'bot stickers on': 1}
    await _toggle_stickers(user)
    assert features == {'bot stickers on': 1, 'bot stickers off': 1}


@pytest.mark.asyncio
async def test_outdated_results_are_logged_with_both_counters(caplog):
    game = _started_game(_user(1), _user(2))
    current = game.current_player
    current.anti_cheat = 3
    with caplog.at_level(logging.INFO, logger='bot'):
        for action in ('draw@2', 'r@2'):
            stale = f'{game.id}:{action}:1'
            await bot.process_result(_chosen(current.user, stale), _context())

    cheat, late = caplog.messages
    assert 'cheat attempt by' in cheat
    assert cheat.endswith('draw with counter 1 instead of 3')
    assert 'ignoring late color r by' in late
    assert late.endswith('counter 1 instead of 3')


@pytest.mark.asyncio
async def test_bluff_random_color_and_empty_deck_are_logged(monkeypatch, caplog):
    game = _started_game(_user(1), _user(2), _user(3))
    bluffer = await _bluffed_draw_four(game)
    caller = game.current_player

    def no_cards():
        raise DeckEmptyError

    monkeypatch.setattr(game.deck, 'draw', no_cards)
    with caplog.at_level(logging.INFO, logger='actions'):
        await _act(caller, 'call_bluff')
        game.last_card = c.Card(c.RED, '5')
        current = game.current_player
        current.cards = [c.from_str(c.CHOOSE), c.Card(c.BLUE, '2'), c.Card(c.RED, '1')]
        await _act(current, c.CHOOSE)
        await bot.skip_player(_message_update(current.user), _context())

    called, empty, empty_skip, _skipped, picked = caplog.messages
    assert called.endswith(
        f'called the bluff of {bot.log_name(bluffer.user)}, who bluffed'
    )
    assert 'no more cards' in empty and 'no more cards' in empty_skip
    assert 'no color chosen, picked ' in picked


@pytest.mark.asyncio
async def test_mode_changes_are_counted_by_button_and_list(features):
    creator = _user(1)
    game = gm.new_game(CHAT)
    game.mode = 'classic'
    game.owner.append(creator.id)
    gm.join_game(creator, CHAT)
    player = gm.player_for_user_in_chat(creator, CHAT)
    context = _context()
    context.bot = AsyncMock()

    # Picking the current mode again changes nothing and does not count.
    for mode in ('wild', 'wild'):
        await _act(player, f'mode_{mode}', context)
    for mode in ('fast', 'fast'):
        update = _message_update(creator)
        update.callback_query = SimpleNamespace(
            id='tap', from_user=creator, data=f'mode:{game.id}:{mode}', message=None
        )
        await bot.change_mode(update, context)

    assert game.mode == 'fast'
    assert features == {'mode list': 1, 'mode button': 1}
