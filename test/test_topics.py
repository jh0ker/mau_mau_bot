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


"""Replies land in the topic they answer, and games show their topic's name."""

import asyncio
from types import SimpleNamespace

import pytest
from pony.orm import db_session
from telegram import Chat, User

import bot
import settings
import utils
from shared_vars import gm
from topic import Topic

CHAT = Chat(60, 'supergroup', title='Group')
TOPIC = 7


class FakeBot:
    def __init__(self):
        self.sent = []
        self.answered = []
        self.edited = []

    async def send_message(self, chat_id, text=None, **kwargs):
        self.sent.append((text, kwargs.get('message_thread_id')))
        await asyncio.sleep(0)

    async def answer_inline_query(self, inline_query_id, results, **kwargs):
        self.answered.append(kwargs.get('button'))

    async def answer_callback_query(self, callback_query_id, **kwargs):
        pass

    async def edit_message_text(self, text=None, **kwargs):
        self.edited.append(text)


def _context():
    return SimpleNamespace(bot=FakeBot(), job_queue=None, args=[])


def _user(user_id):
    return User(user_id, f'user{user_id}', is_bot=False)


def _update(msg, user):
    return SimpleNamespace(
        message=msg,
        effective_message=msg,
        effective_chat=msg.chat,
        effective_user=user,
        callback_query=None,
        chosen_inline_result=None,
        inline_query=None,
    )


def _topic_message(user, text='', topic_name='Uno', thread_id=TOPIC):
    creation = SimpleNamespace(forum_topic_created=SimpleNamespace(name=topic_name))
    msg = SimpleNamespace(
        chat=CHAT,
        chat_id=CHAT.id,
        from_user=user,
        message_id=1,
        text=text,
        message_thread_id=thread_id,
        is_topic_message=True,
        left_chat_member=None,
        reply_to_message=creation,
    )
    return _update(msg, user)


def _topic_edited(name, thread_id=TOPIC):
    msg = SimpleNamespace(
        chat=CHAT,
        message_thread_id=thread_id,
        is_topic_message=thread_id is not None,
        left_chat_member=None,
        forum_topic_edited=SimpleNamespace(name=name),
    )
    return _update(msg, None)


def _clear():
    for index in (
        gm.chatid_games,
        gm.games_by_id,
        gm.userid_players,
        gm.userid_current,
        gm.remind_dict,
        utils._admin_cache,
    ):
        index.clear()
    with db_session:
        Topic.select().delete(bulk=True)


@pytest.fixture(autouse=True)
def clean_state():
    _clear()
    yield
    _clear()


@pytest.mark.asyncio
async def test_settings_in_a_topic_replies_in_that_topic():
    context = _context()

    await settings.show_settings(_topic_message(_user(1), '/settings'), context)

    assert [thread for _, thread in context.bot.sent] == [TOPIC]


@pytest.mark.asyncio
async def test_new_in_a_topic_names_the_game_after_the_topic():
    await bot.new_game(_topic_message(_user(1), '/new'), _context())

    game = gm.game_for_chat_topic(CHAT.id, TOPIC)
    assert game is not None
    assert game.topic_name == 'Uno'
    assert bot.game_title(game) == 'Group › Uno'


@pytest.mark.asyncio
async def test_a_game_without_a_known_topic_name_shows_the_topic_id():
    game = gm.new_game(CHAT, thread_id=TOPIC)

    assert bot.game_title(game) == 'Group (topic 7)'


@pytest.mark.asyncio
async def test_renaming_a_topic_renames_its_game():
    await bot.new_game(_topic_message(_user(1), '/new'), _context())
    game = gm.game_for_chat_topic(CHAT.id, TOPIC)
    assert game is not None

    await bot.topic_edited(_topic_edited('Uno night'), _context())
    assert game.topic_name == 'Uno night'

    # An icon change carries no name.
    await bot.topic_edited(_topic_edited(None), _context())
    assert game.topic_name == 'Uno night'


@pytest.mark.asyncio
async def test_a_rename_carries_over_to_later_games_in_the_topic():
    await bot.topic_edited(_topic_edited('Uno night'), _context())
    await bot.topic_edited(_topic_edited('Uno nights'), _context())

    # The creation message still has the name the topic was created with.
    await bot.new_game(_topic_message(_user(1), '/new', topic_name='Uno'), _context())

    game = gm.game_for_chat_topic(CHAT.id, TOPIC)
    assert game is not None
    assert game.topic_name == 'Uno nights'
    with db_session:
        assert Topic.select().count() == 1


@pytest.mark.asyncio
async def test_inline_button_names_the_topic_of_the_current_game():
    user = _user(1)
    other_chat = Chat(61, 'supergroup', title='Elsewhere')
    gm.new_game(other_chat)
    gm.join_game(user, other_chat)
    await bot.new_game(_topic_message(user, '/new'), _context())
    gm.join_game(user, CHAT, thread_id=TOPIC)
    context = _context()

    query = SimpleNamespace(
        inline_query=SimpleNamespace(
            from_user=user, id='q1', query='', offset='', chat_type=CHAT.type
        ),
        effective_user=user,
        effective_chat=None,
        effective_message=None,
        message=None,
        callback_query=None,
        chosen_inline_result=None,
    )
    await bot.reply_to_query(query, context)

    assert context.bot.answered[0].text == 'Current game: Group › Uno'


@pytest.mark.asyncio
async def test_game_switcher_marks_the_current_game():
    user = _user(1)
    other_chat = Chat(61, 'supergroup', title='Elsewhere')
    gm.new_game(other_chat)
    gm.join_game(user, other_chat)
    await bot.new_game(_topic_message(user, '/new'), _context())
    gm.join_game(user, CHAT, thread_id=TOPIC)
    markups = []

    async def send_message(chat_id, text=None, reply_markup=None, **kwargs):
        markups.append(reply_markup)

    context = _context()
    context.bot.send_message = send_message
    context.args = ['select']
    private = SimpleNamespace(id=user.id, type='private')
    msg = SimpleNamespace(
        chat=private,
        chat_id=user.id,
        from_user=user,
        message_id=5,
        message_thread_id=None,
        is_topic_message=False,
        left_chat_member=None,
    )
    await bot.start_game(_update(msg, user), context)

    titles = [row[0].text for row in markups[0].inline_keyboard]
    assert titles == ['Elsewhere', '▶️ Group › Uno']


@pytest.mark.asyncio
async def test_game_selection_escapes_markup_in_the_topic_name():
    user = _user(1)
    await bot.new_game(
        _topic_message(user, '/new', topic_name='UNO <cards>'), _context()
    )
    game = gm.game_for_chat_topic(CHAT.id, TOPIC)
    assert game is not None
    gm.join_game(user, CHAT, thread_id=TOPIC)
    context = _context()

    private = SimpleNamespace(id=user.id, type='private')
    msg = SimpleNamespace(
        chat=private,
        chat_id=user.id,
        message_id=5,
        message_thread_id=None,
        is_topic_message=False,
        left_chat_member=None,
    )
    query = SimpleNamespace(data=game.id, from_user=user, id='cb1', message=msg)
    update = SimpleNamespace(
        message=None,
        effective_message=msg,
        effective_chat=private,
        effective_user=user,
        callback_query=query,
        chosen_inline_result=None,
        inline_query=None,
    )
    await bot.select_game(update, context)

    assert 'Group › UNO &lt;cards&gt;' in context.bot.edited[0]


@pytest.mark.asyncio
async def test_renaming_general_saves_nothing():
    await bot.topic_edited(_topic_edited('Lobby', thread_id=None), _context())

    with db_session:
        assert Topic.select().count() == 0
