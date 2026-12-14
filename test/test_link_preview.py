"""Tests for the Link preview user setting and inline card results."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pony.orm import db_session
from telegram import (
    Chat,
    InlineQueryResultCachedSticker,
    InputTextMessageContent,
    User,
)
from telegram.constants import ParseMode

import bot
import card as c
import results
import settings
from shared_vars import gm
from user_setting import UserSetting, user_link_preview


def _set_link_preview(user_id: int, enabled: bool | None) -> None:
    with db_session:
        us = UserSetting.get(id=user_id) or UserSetting(id=user_id)
        us.link_preview = enabled
    user_link_preview.cache_clear()


def test_user_link_preview_defaults_and_caches():
    user_link_preview.cache_clear()
    assert user_link_preview(9501) is False

    _set_link_preview(9501, True)
    assert user_link_preview(9501) is True

    # Mutate directly without clearing cache to verify caching
    with db_session:
        UserSetting[9501].link_preview = False
    assert user_link_preview(9501) is True

    user_link_preview.cache_clear()
    assert user_link_preview(9501) is False


@pytest.mark.asyncio
async def test_settings_show_and_toggle_link_preview(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(settings, 'send_async', send)
    user_id = 9502
    _set_link_preview(user_id, False)

    user = User(user_id, 'tester', is_bot=False)
    chat = Chat(user_id, 'private')
    message = SimpleNamespace(
        chat=chat,
        chat_id=chat.id,
        from_user=user,
        is_topic_message=False,
        message_thread_id=None,
    )
    update = SimpleNamespace(
        message=message,
        effective_message=message,
        effective_chat=chat,
        effective_user=user,
    )
    context = MagicMock()

    await settings.show_settings(update, context)
    assert send.await_args is not None
    kb = send.await_args.kwargs['reply_markup'].keyboard
    buttons = [btn.text for row in kb for btn in row]
    assert any(b.startswith('🔗 ') for b in buttons)

    context.match = [None, '🔗']
    await settings.kb_select(update, context)
    assert user_link_preview(user_id) is True

    await settings.show_settings(update, context)
    assert send.await_args is not None
    kb = send.await_args.kwargs['reply_markup'].keyboard
    buttons = [btn.text for row in kb for btn in row]
    assert any(b.startswith('🚫 ') for b in buttons)

    context.match = [None, '🚫']
    await settings.kb_select(update, context)
    assert user_link_preview(user_id) is False


def test_add_card_link_preview_content():
    card = c.Card(c.BLUE, c.ZERO)
    game = SimpleNamespace(mode='fast')

    out_sticker = []
    results.add_card(game, card, out_sticker, can_play=True, link_preview=False)
    assert len(out_sticker) == 1
    assert isinstance(out_sticker[0], InlineQueryResultCachedSticker)
    assert out_sticker[0].input_message_content is None

    out_preview = []
    results.add_card(game, card, out_preview, can_play=True, link_preview=True)
    assert len(out_preview) == 1
    item = out_preview[0]
    assert isinstance(item, InlineQueryResultCachedSticker)
    content = item.input_message_content
    assert isinstance(content, InputTextMessageContent)
    expected_url = c.link_preview_url(card)
    assert expected_url.startswith(
        'https://raw.githubusercontent.com/KMohZaid/mau_mau_bot/'
        'test-preview/images/landscape/500x380/classic_colorblind/'
    )
    assert expected_url.endswith('/b_0.png')
    assert content.parse_mode == ParseMode.HTML
    assert (
        f'<a href="{expected_url}">{results.INVISIBLE_CHAR}</a>' in content.message_text
    )
    assert 'Card Played: 💙0' in content.message_text
    assert content.link_preview_options is not None
    assert content.link_preview_options.is_disabled is False
    assert content.link_preview_options.url == expected_url
    assert content.link_preview_options.prefer_large_media is True


def test_add_card_text_mode_ignores_link_preview():
    card = c.Card(c.RED, c.DRAW_TWO)
    game = SimpleNamespace(mode='text')

    out = []
    results.add_card(game, card, out, can_play=True, link_preview=True)
    content = out[0].input_message_content
    assert isinstance(content, InputTextMessageContent)
    assert content.message_text == 'Card Played: ❤️+2'
    assert content.parse_mode != ParseMode.HTML
    assert not content.link_preview_options


@pytest.mark.asyncio
async def test_reply_to_query_uses_user_link_preview_setting(monkeypatch):
    answer = AsyncMock()
    monkeypatch.setattr(bot, 'answer_async', answer)

    chat = Chat(95030, 'supergroup', title='PreviewTest')
    u1 = User(9503, 'alice', is_bot=False)
    u2 = User(9504, 'bob', is_bot=False)
    game = gm.new_game(chat)
    try:
        gm.join_game(u1, chat)
        gm.join_game(u2, chat)
        game.start()
        game.last_card = c.Card(c.RED, c.FIVE)
        assert game.current_player is not None
        current = game.current_player
        current.cards = [c.Card(c.RED, c.SEVEN), c.Card(c.BLUE, c.ONE)]

        _set_link_preview(current.user.id, True)
        inline_query = SimpleNamespace(
            id='iq1', from_user=current.user, query=game.id, offset=''
        )
        update = SimpleNamespace(
            inline_query=inline_query,
            chosen_inline_result=None,
            effective_user=current.user,
            effective_chat=None,
            effective_message=None,
        )
        await bot.reply_to_query(update, SimpleNamespace(bot=MagicMock()))

        assert answer.await_args is not None
        sent_results = answer.await_args.args[2]
        playable = [
            r
            for r in sent_results
            if isinstance(r, InlineQueryResultCachedSticker)
            and r.sticker_file_id == c.STICKERS['r_7']
        ]
        assert len(playable) == 1
        assert isinstance(playable[0].input_message_content, InputTextMessageContent)
        assert playable[0].input_message_content.parse_mode == ParseMode.HTML
        assert 'r_7.png' in playable[0].input_message_content.message_text
    finally:
        gm.end_game(game)


def test_all_card_preview_pngs_exist():
    base = Path('images/landscape/500x380')
    for deck in ('classic', 'classic_colorblind'):
        for card_key in c.CARDS_CLASSIC_COLORBLIND['normal']:
            assert (base / deck / f'{card_key}.png').is_file()


@pytest.mark.asyncio
async def test_toggle_link_preview_command_and_button_callback(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(settings, 'send_async', send)
    user_id = 9508
    stranger_id = 9509
    _set_link_preview(user_id, False)

    user = User(user_id, 'grouptester', is_bot=False)
    stranger = User(stranger_id, 'stranger', is_bot=False)
    chat = Chat(95043, 'supergroup', title='GroupToggle')
    message = SimpleNamespace(
        chat=chat,
        chat_id=chat.id,
        from_user=user,
        message_id=77,
        is_topic_message=False,
        message_thread_id=None,
    )
    update = SimpleNamespace(
        message=message,
        effective_message=message,
        effective_chat=chat,
        effective_user=user,
    )
    context = MagicMock()

    await settings.toggle_link_preview(update, context)
    assert send.await_args is not None
    assert send.await_args.kwargs['parse_mode'] == ParseMode.HTML
    assert '<b>Link Preview instead of sticker</b>' in send.await_args.kwargs['text']
    assert send.await_args.kwargs['reply_to_message_id'] == 77
    btn = send.await_args.kwargs['reply_markup'].inline_keyboard[0][0]
    assert btn.text == 'Disabled 🚫'
    assert btn.callback_data == f'link_preview:{user_id}'

    # Another user tapping the button cannot toggle the owner's setting
    fake_bot = MagicMock()
    fake_bot.answer_callback_query = AsyncMock()
    fake_bot.edit_message_reply_markup = AsyncMock()
    stranger_query = SimpleNamespace(
        id='cb_stranger',
        from_user=stranger,
        data=f'link_preview:{user_id}',
        message=message,
    )
    await settings.toggle_link_preview_callback(
        SimpleNamespace(
            callback_query=stranger_query,
            effective_user=stranger,
            effective_chat=chat,
            effective_message=message,
        ),
        SimpleNamespace(bot=fake_bot),
    )
    assert user_link_preview(user_id) is False
    fake_bot.edit_message_reply_markup.assert_not_called()

    # Owner taps button -> Enabled ✅
    owner_query = SimpleNamespace(
        id='cb_owner_1',
        from_user=user,
        data=f'link_preview:{user_id}',
        message=message,
    )
    owner_update = SimpleNamespace(
        callback_query=owner_query,
        effective_user=user,
        effective_chat=chat,
        effective_message=message,
    )
    await settings.toggle_link_preview_callback(
        owner_update, SimpleNamespace(bot=fake_bot)
    )
    assert user_link_preview(user_id) is True
    assert fake_bot.edit_message_reply_markup.await_args is not None
    new_btn = fake_bot.edit_message_reply_markup.await_args.kwargs[
        'reply_markup'
    ].inline_keyboard[0][0]
    assert new_btn.text == 'Enabled ✅'

    # Owner taps button again -> Disabled 🚫
    await settings.toggle_link_preview_callback(
        owner_update, SimpleNamespace(bot=fake_bot)
    )
    assert user_link_preview(user_id) is False
    new_btn = fake_bot.edit_message_reply_markup.await_args.kwargs[
        'reply_markup'
    ].inline_keyboard[0][0]
    assert new_btn.text == 'Disabled 🚫'


def test_lobby_text_includes_link_preview_blockquote_when_not_text():
    chat = Chat(95044, 'supergroup', title='LobbyQuote')
    game = gm.new_game(chat)
    try:
        game.mode = 'fast'
        text = bot.lobby_text(game)
        assert '<blockquote>' in text
        assert '/toggle_link_preview' in text
        assert '/settings' in text

        game.mode = 'text'
        assert '<blockquote>' not in bot.lobby_text(game)

        game.mode = 'classic'
        game.started = True
        assert '<blockquote>' not in bot.lobby_text(game)
    finally:
        gm.end_game(game)
