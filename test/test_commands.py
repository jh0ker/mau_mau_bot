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


"""Command handlers: /skip, /kill, /kick, /join and the game selection."""

import asyncio
from types import SimpleNamespace

import pytest
from telegram import Chat, User
from telegram.error import BadRequest, Forbidden

import bot
import card as c
import internationalization
import simple_commands
import utils
from shared_vars import gm

CHAT = Chat(50, 'supergroup', title='Group')


class FakeBot:
    def __init__(self, admins=()):
        self.sent = []
        self.markups = []
        self.answered = []
        self.edited = []
        self.edited_markups = []
        self.admins = admins

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append(text)
        self.markups.append(kwargs.get('reply_markup'))
        await asyncio.sleep(0)

    async def send_sticker(self, chat_id, sticker=None, **kwargs):
        pass

    async def get_chat_administrators(self, chat_id):
        return [SimpleNamespace(user=user) for user in self.admins]

    async def answer_callback_query(
        self, callback_query_id, text=None, show_alert=False, **kwargs
    ):
        self.answered.append((text, show_alert))

    async def edit_message_text(
        self, chat_id=None, message_id=None, text=None, reply_markup=None, **kwargs
    ):
        self.edited.append(text)
        self.edited_markups.append(reply_markup)


class FakeJob:
    def schedule_removal(self):
        pass


class FakeJobQueue:
    def __init__(self):
        self.scheduled = []

    def run_once(self, callback, when, data=None, **kwargs):
        self.scheduled.append((callback, when, data))
        return FakeJob()


def _context(admins=()):
    return SimpleNamespace(bot=FakeBot(admins), job_queue=FakeJobQueue(), args=[])


def _message_update(user, reply_to=None, thread_id=None, is_topic_message=False):
    msg = SimpleNamespace(
        chat=CHAT,
        from_user=user,
        message_id=1,
        message_thread_id=thread_id,
        is_topic_message=is_topic_message,
        left_chat_member=None,
        reply_to_message=reply_to,
    )
    return SimpleNamespace(
        message=msg,
        effective_message=msg,
        effective_chat=CHAT,
        effective_user=user,
        callback_query=None,
        chosen_inline_result=None,
        inline_query=None,
    )


def _callback_update(user, data):
    private = SimpleNamespace(id=user.id, type='private')
    msg = SimpleNamespace(
        chat=private,
        chat_id=user.id,
        message_id=5,
        message_thread_id=None,
        is_topic_message=False,
        left_chat_member=None,
    )
    query = SimpleNamespace(data=data, from_user=user, id='cb1', message=msg)
    return SimpleNamespace(
        message=None,
        effective_message=msg,
        effective_chat=private,
        effective_user=user,
        callback_query=query,
        chosen_inline_result=None,
        inline_query=None,
    )


def _user(user_id):
    return User(user_id, f'user{user_id}', is_bot=False)


CREATOR = _user(1)
ADMIN = _user(9)


@pytest.fixture(autouse=True)
def clean_state():
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        utils._admin_cache,
    ):
        index.clear()
    yield
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        utils._admin_cache,
    ):
        index.clear()


def _lobby(*users, mode='fast'):
    game = gm.new_game(CHAT)
    game.mode = mode
    game.starter = CREATOR
    game.owner.append(CREATOR.id)
    for user in (CREATOR, *users):
        gm.join_game(user, CHAT)
    return game


def _started(*users, mode='fast'):
    game = _lobby(*users, mode=mode)
    game.start()
    for player in game.players:
        player.draw_first_hand()
    return game


def _ids(game):
    return {p.user.id for p in game.players}


@pytest.mark.asyncio
async def test_skip_in_an_unstarted_lobby_is_refused_and_arms_no_timer():
    game = _lobby(_user(2))
    context = _context()

    await bot.skip_player(_message_update(CREATOR), context)

    assert 'not started' in context.bot.sent[0]
    assert context.job_queue.scheduled == []
    assert not game.started
    assert _ids(game) == {1, 2}


@pytest.mark.asyncio
async def test_current_player_may_skip_themselves_and_the_timer_is_rearmed():
    game = _started(_user(2), _user(3))
    current = game.current_player
    context = _context()

    await bot.skip_player(_message_update(current.user), context)

    assert game.current_player is not current
    assert 'reduced' in context.bot.sent[0]
    assert context.bot.markups[-1] == bot.choice_keyboard(game.current_player)
    assert len(context.job_queue.scheduled) == 1


def _choosing_after_draw_four(game):
    """The current player, who is not the creator, plays a +4 and has
    not chosen a color yet."""
    while game.current_player.user.id == CREATOR.id:
        game.turn()
    chooser = game.current_player
    game.last_card = c.Card(c.RED, c.FIVE)
    game.draw_counter = 0
    # A separate object, as do_play_card builds one from the result id.
    chooser.cards.append(c.Card(None, None, c.DRAW_FOUR))
    chooser.play(c.Card(None, None, c.DRAW_FOUR))
    assert game.choosing_color
    return chooser


@pytest.mark.asyncio
async def test_skip_during_the_color_choice_picks_a_color_and_passes_on_the_draw_four():
    game = _started(_user(2), _user(3))
    chooser = _choosing_after_draw_four(game)
    hand = len(chooser.cards)
    context = _context()

    await bot.skip_player(_message_update(chooser.user), context)

    assert game.current_player is not chooser
    assert not game.choosing_color
    assert game.last_card.color in c.COLORS
    assert game.draw_counter == 4
    assert len(chooser.cards) == hand + 1
    assert any('No color was chosen' in text for text in context.bot.sent)
    assert context.bot.markups == [None, bot.choice_keyboard(game.current_player)]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['leave', 'kick', 'left the group'])
async def test_leaving_during_the_color_choice_picks_a_color(how):
    game = _started(_user(2), _user(3))
    chooser = _choosing_after_draw_four(game)
    context = _context()

    if how == 'leave':
        await bot.leave_game(_message_update(chooser.user), context)
    elif how == 'kick':
        reply = SimpleNamespace(from_user=chooser.user, forum_topic_created=None)
        await bot.kick_player(_message_update(CREATOR, reply_to=reply), context)
    else:
        await bot.remove_departed_player(context, game, chooser.user)

    assert chooser.user.id not in _ids(game)
    assert context.bot.markups[-1] == bot.choice_keyboard(game.current_player)
    assert not any(context.bot.markups[:-1])
    assert not game.choosing_color
    assert game.last_card.color in c.COLORS
    assert game.draw_counter == 4
    assert any('No color was chosen' in text for text in context.bot.sent)


@pytest.mark.asyncio
async def test_admin_who_is_not_playing_can_kill_the_game():
    game = _started(_user(2), _user(3))
    context = _context(admins=[ADMIN])

    await bot.kill_game(_message_update(ADMIN), context)

    assert gm.game_for_chat_topic(CHAT.id, None) is None
    assert gm.game_by_id(game.id) is None
    assert context.bot.sent == ['Game ended!']


@pytest.mark.asyncio
async def test_stranger_cannot_kill_the_game():
    game = _started(_user(2), _user(3))
    context = _context()

    await bot.kill_game(_message_update(_user(7)), context)

    assert gm.game_for_chat_topic(CHAT.id, None) is game
    assert 'Only the game creator' in context.bot.sent[0]


@pytest.mark.asyncio
async def test_kick_removes_the_replied_to_player():
    game = _started(_user(2), _user(3), _user(4))
    victim = next(p.user for p in game.players if p is not game.current_player)
    reply = SimpleNamespace(from_user=victim, forum_topic_created=None)
    context = _context()

    await bot.kick_player(_message_update(CREATOR, reply_to=reply), context)

    assert victim.id not in _ids(game)
    assert any('was kicked by' in text for text in context.bot.sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('players', 'kicked', 'expected'),
    [
        ((2, 3, 4), 2, 'user2, user1 tarafından atıldı!'),
        ((2,), 2, 'user2, user1 tarafından atıldı!'),
        ((2, 3), 7, 'Oyuncu user7 mevcut oyunda bulunamadı.'),
    ],
    ids=['kicked', 'game-ending', 'not-found'],
)
async def test_kick_messages_are_translated(monkeypatch, players, kicked, expected):
    monkeypatch.setattr(internationalization, 'user_locale_code', lambda _: 'tr_TR')
    _started(*(_user(n) for n in players))
    reply = SimpleNamespace(from_user=_user(kicked), forum_topic_created=None)
    context = _context()

    await bot.kick_player(_message_update(CREATOR, reply_to=reply), context)

    assert context.bot.sent[0] == expected


@pytest.mark.asyncio
async def test_kick_in_a_forum_topic_without_a_real_reply_kicks_nobody():
    """Telegram attaches the topic's creation message as reply_to_message to
    every plain message in a topic."""
    game = _started(_user(2), _user(3), _user(4))
    pseudo_reply = SimpleNamespace(
        from_user=_user(2), forum_topic_created=SimpleNamespace()
    )
    context = _context()

    await bot.kick_player(_message_update(CREATOR, reply_to=pseudo_reply), context)

    assert _ids(game) == {1, 2, 3, 4}
    assert 'Please reply' in context.bot.sent[0]


@pytest.mark.asyncio
async def test_join_sent_as_a_reply_in_a_normal_group_joins_the_game():
    game = _lobby()
    context = _context()

    # A reply carries the reply thread's id but is not a topic message.
    await bot.join_game(_message_update(_user(2), thread_id=555), context)

    assert _ids(game) == {1, 2}
    assert context.bot.sent == ['Joined the game']


@pytest.mark.asyncio
async def test_start_removes_the_mode_buttons_from_the_new_reply():
    game = _lobby(_user(2), mode='wild')
    game.lobby_message_id = 101
    context = _context()

    await bot.start_game(_message_update(CREATOR), context)
    await utils.drain_background_tasks()

    [text] = context.bot.edited
    assert text.startswith('Created a new game!')
    assert text.endswith('/start\n\nGame mode: 🐉 Wild')
    assert context.bot.edited_markups == [None]


@pytest.mark.asyncio
async def test_start_with_more_players_than_one_deck_holds():
    users = [_user(i) for i in range(2, 21)]
    game = _lobby(*users)
    context = _context()

    await bot.start_game(_message_update(CREATOR), context)

    assert game.started
    assert all(len(p.cards) == 7 for p in game.players)
    assert len(context.job_queue.scheduled) == 1
    assert context.bot.sent[-1].startswith(
        "2 decks are in play for this many players.\nFirst player:"
    )


@pytest.mark.asyncio
async def test_late_join_that_adds_a_set_says_so():
    game = _started(_user(2))
    current = game.current_player
    current.cards += game.deck.cards + game.deck.graveyard
    game.deck.cards = []
    game.deck.graveyard = []
    context = _context()

    await bot.join_game(_message_update(_user(3)), context)

    assert _ids(game) == {1, 2, 3}
    assert context.bot.sent == [
        'Joined the game',
        'The deck ran out, so I shuffled in another one. Decks in play: 2',
    ]


@pytest.mark.asyncio
async def test_join_past_the_player_cap_is_refused(monkeypatch):
    import game_manager

    monkeypatch.setattr(game_manager, 'MAX_PLAYERS', 2)
    monkeypatch.setattr(bot, 'MAX_PLAYERS', 2)
    game = _lobby(_user(2))
    context = _context()

    await bot.join_game(_message_update(_user(3)), context)

    assert _ids(game) == {1, 2}
    assert context.bot.sent == ['The game is full. At most 2 players can join.']


@pytest.mark.asyncio
async def test_select_game_switches_the_current_game_by_id():
    user = _user(5)
    game_here = _lobby(user)
    other_chat = Chat(51, 'supergroup', title='Elsewhere')
    game_there = gm.new_game(other_chat, thread_id=7)
    gm.join_game(user, other_chat, thread_id=7)
    current = gm.player_for_user_in_chat(user, CHAT)
    assert current is not None
    gm.userid_current[user.id] = current
    context = _context()

    await bot.select_game(_callback_update(user, game_there.id), context)

    assert gm.userid_current[user.id].game is game_there
    assert 'Elsewhere' in context.bot.edited[0]
    assert 'topic 7' in context.bot.edited[0]
    assert gm.userid_current[user.id].game is not game_here


@pytest.mark.asyncio
async def test_select_game_with_a_stale_id_answers_the_callback():
    user = _user(5)
    game_here = _lobby(user)
    context = _context()

    await bot.select_game(_callback_update(user, 'gone'), context)

    assert context.bot.answered == [('Game not found.', True)]
    assert context.bot.edited == []
    assert gm.userid_current[user.id].game is game_here


class RefusingBot(FakeBot):
    """Every call fails the way Telegram refuses a removed or muted bot."""

    async def send_message(self, chat_id, text=None, **kwargs):
        raise Forbidden("Forbidden: bot was kicked from the supergroup chat")

    async def get_chat_administrators(self, chat_id):
        raise Forbidden("Forbidden: bot was kicked from the supergroup chat")

    async def edit_message_text(self, *args, **kwargs):
        raise BadRequest("Message to edit not found")


@pytest.mark.asyncio
async def test_help_logs_a_refused_send(monkeypatch, caplog):
    async def no_promotion(*args, **kwargs):
        return None

    monkeypatch.setattr(simple_commands, 'send_promotion', no_promotion)
    context = SimpleNamespace(bot=RefusingBot())
    update = _message_update(_user(2))
    update.message.chat_id = CHAT.id

    await simple_commands.help_handler(update, context)

    assert 'bot was kicked' in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'lang, expected', [('en_US', 'more than 45 seconds'), ('de_DE', 'als 45 Sekunden')]
)
async def test_help_names_the_configured_waiting_time(monkeypatch, lang, expected):
    async def no_promotion(*args, **kwargs):
        return None

    monkeypatch.setattr(simple_commands, 'send_promotion', no_promotion)
    monkeypatch.setattr(simple_commands, 'WAITING_TIME', 45)
    monkeypatch.setattr(internationalization, 'user_locale_code', lambda _id: lang)
    context = SimpleNamespace(bot=FakeBot())
    update = _message_update(_user(2))
    update.message.chat_id = CHAT.id

    await simple_commands.help_handler(update, context)

    assert expected in context.bot.sent[0]


@pytest.mark.asyncio
async def test_select_game_survives_a_deleted_game_list():
    user = _user(5)
    _lobby(user)
    other_chat = Chat(51, 'supergroup', title='Elsewhere')
    game_there = gm.new_game(other_chat)
    gm.join_game(user, other_chat)
    context = SimpleNamespace(bot=RefusingBot())

    await bot.select_game(_callback_update(user, game_there.id), context)

    assert gm.userid_current[user.id].game is game_there


@pytest.mark.asyncio
async def test_admin_check_in_a_chat_the_bot_left_is_false_and_not_cached():
    assert not await utils.user_is_admin(RefusingBot(), CHAT, ADMIN)
    assert CHAT.id not in utils._admin_cache
