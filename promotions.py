"""
Promote other UNO bots
"""

import random

from telegram import Chat

from utils import safe_call

# Promotion messages and their weights
PROMOTIONS = {
    """
For a more modern UNO experience, <a href="https://t.me/uno9bot/uno">try out</a> the new <a href="https://t.me/uno9bot?start=ref-unobot">@uno9bot</a>.
""": 2.0,
    """
Also check out @UnoDemoBot, a newer version of this bot with exclusive modes and features!
""": 1.0,
}


def get_promotion() -> str:
    """Get a random promotion message"""
    return random.choices(list(PROMOTIONS.keys()), weights=list(PROMOTIONS.values()))[0]


async def send_promotion(
    chat: Chat, chance: float = 1.0, message_thread_id: int | None = None
) -> None:
    """(Maybe) send a promotion message"""
    if random.random() <= chance:
        await safe_call(
            chat.send_message(
                get_promotion(), parse_mode='HTML', message_thread_id=message_thread_id
            ),
            chat.id,
        )
