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
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pony.orm import db_session
from telegram import Chat, User
from telegram.error import Forbidden

import bot
import card as c
import settings
from shared_vars import gm
from user_setting import UserSetting, user_bot_stickers

CHAT = Chat(20, 'supergroup', title='Group')


class FakeBot:
    def __init__(self):
        self.sent = []
        self.answered = []
        self.offsets = []

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append(text)
        await asyncio.sleep(0)

    async def answer_inline_query(
        self, inline_query_id, results, current_offset=None, **kwargs
    ):
        self.answered.append(results)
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


def _chosen(user, result_id):
    return SimpleNamespace(
        chosen_inline_result=SimpleNamespace(from_user=user, result_id=result_id),
        effective_user=user,
        effective_chat=None,
        effective_message=None,
        message=None,
        callback_query=None,
        inline_query=None,
    )


def _inline_query(user, query='', offset=''):
    return SimpleNamespace(
        inline_query=SimpleNamespace(
            from_user=user, id='q1', query=query, offset=offset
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


def _settings_update(user, chat=CHAT, thread_id=None):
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
    await settings.toggle_bot_stickers(_settings_update(user), _context())


async def _card_result(player, card_id):
    context = _context()
    await bot.reply_to_query(_inline_query(player.user), context)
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
    original = await _card_result(current, 'r_3')
    assert (original.input_message_content is None) == (mode != 'text')

    await _toggle_stickers(current.user)
    assert not user_bot_stickers(current.next.user.id)
    result = await _card_result(current, 'r_3')
    assert result.input_message_content.message_text == 'Card Played: ❤️3'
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
    else:
        assert context.bot.mock_calls[0][0] == 'send_sticker'
        context.bot.send_sticker.assert_awaited_once_with(
            CHAT.id, sticker=c.STICKERS['r_3'], message_thread_id=7
        )
        await bot.process_result(chosen, context)
        assert context.bot.send_sticker.await_count == 1


@pytest.mark.asyncio
async def test_failed_bot_sticker_still_prompts_for_colour(sticker_users):
    game = _started_game(*sticker_users)
    current = game.current_player
    current.cards = [c.Card(None, None, c.DRAW_FOUR), c.Card(c.BLUE, '2')]
    await _toggle_stickers(current.user)
    result = await _card_result(current, c.DRAW_FOUR)
    assert result.input_message_content.message_text == 'Card Played: ⬛️+4'
    context = _context()
    context.bot.send_sticker = AsyncMock(side_effect=Forbidden('No stickers'))
    await bot.process_result(_chosen(current.user, result.id), context)

    assert game.choosing_color
    assert context.bot.sent[0] == 'Please choose a color'
    await _act(current, c.BLUE, context)
    assert context.bot.send_sticker.await_count == 1


@pytest.mark.asyncio
async def test_group_toggle_replies_to_the_command_in_its_topic(sticker_users):
    update = _settings_update(sticker_users[0], thread_id=7)
    context = SimpleNamespace(bot=AsyncMock())
    await settings.toggle_bot_stickers(update, context)
    reply = context.bot.send_message.await_args.kwargs
    assert reply['reply_to_message_id'] == update.message.message_id
    assert reply['message_thread_id'] == 7
    assert reply.get('reply_markup') is None


@pytest.mark.asyncio
async def test_private_toggle_does_not_open_settings(sticker_users):
    user = sticker_users[0]
    update = _settings_update(user, Chat(user.id, 'private'))
    context = SimpleNamespace(bot=AsyncMock())
    await settings.toggle_bot_stickers(update, context)
    assert user_bot_stickers(user.id)
    assert context.bot.send_message.await_args.kwargs.get('reply_markup') is None


@pytest.mark.asyncio
async def test_private_settings_keyboard_switches_sticker_sender(sticker_users):
    user = sticker_users[0]
    update = _settings_update(user, Chat(user.id, 'private'))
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
async def test_pass_needs_a_draw_first():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player

    await _act(current, 'pass')
    assert game.current_player is current

    await _act(current, 'draw')
    await _act(current, 'pass')
    assert game.current_player is not current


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

    # An inline query from a "Make your choice!" button names its game.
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
async def test_make_your_choice_button_carries_the_game_id():
    game = _started_game(_user(1), _user(2), _user(3))
    current = game.current_player
    current.cards = [c.Card(c.RED, '7'), c.Card(c.BLUE, '2')]
    markups = []

    async def send_message(chat_id, text=None, reply_markup=None, **kwargs):
        markups.append(reply_markup)

    context = _context()
    context.bot.send_message = send_message
    await _act(current, 'r_7', context)

    button = markups[-1].inline_keyboard[0][0]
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
