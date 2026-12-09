"""Tests for ``start_bot``."""

from unittest.mock import MagicMock

import start_bot


def test_polls_only_for_update_types_the_handlers_use():
    application = MagicMock()
    start_bot.start_bot(application)
    allowed = application.run_polling.call_args.kwargs['allowed_updates']
    assert sorted(allowed) == sorted(
        ['message', 'inline_query', 'chosen_inline_result', 'callback_query']
    )
