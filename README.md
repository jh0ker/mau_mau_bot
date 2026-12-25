# UNO Bot

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](./LICENSE)

Telegram Bot that allows you to play the popular card game UNO via inline queries. The bot currently runs as [@unobot](http://telegram.me/unobot).

To run the bot yourself, you will need:
- Python 3.14 (Pony ORM does not support 3.15 yet)
- [uv](https://docs.astral.sh/uv/), which installs the dependencies ([python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) and [Pony ORM](https://ponyorm.com/))

## Setup
- Get a bot token from [@BotFather](http://telegram.me/BotFather) and change configurations in `config.json`.
- Convert all language files from `.po` files to `.mo` by executing the bash script `compile.sh` located in the `locales` folder.
  Another option is: `find . -maxdepth 2 -type d -name 'LC_MESSAGES' -exec bash -c 'msgfmt {}/unobot.po -o {}/unobot.mo' \;`.
- Use `/setinline` and `/setinlinefeedback` with BotFather for your bot.
- The bot registers its command list with Telegram on every start, so `/setcommands` is not needed. `commandlist.txt` holds the same list for reference.
- Install the dependencies: `uv sync`

You can change some gameplay parameters like turn times, minimum amount of players and default gamemode in `config.json`.
Current gamemodes available: classic, fast, wild and text. Check the details with the `/modes` command.

In Classic, Sanic and Wild, you send card stickers yourself by default. To keep them out of your recent stickers, choose **Let the bot send my card stickers** under `/settings` in a private chat or use `/toggle_bot_stickers`. This only changes your plays. Text mode stays text-only for played cards.

With bot-sent stickers enabled, your message mentions the next player when the turn changes hands (for example, **❤️3 → @bob**). The bot sends the matching sticker with a **Bob, your turn!** button. If the turn order changes while your hand is open or the sticker can't be sent, the bot announces the next player separately.

Use the turn button to open the right game. If you type the bot's username by hand, the bot sends a separate turn prompt in the game's chat or topic. In chats of a different type, you can only preview your cards, and a button above them names the group your game is in. Telegram does not tell the bot which group or topic received an inline result.

After a normal draw, tap **Play or pass** to open your hand. You decide when to pass even if the card is unplayable. After playing a color chooser or +4, tap a color directly under the card or open your hand to check your cards first. When you pick a color, pass or draw a penalty, the same message mentions the next player and includes their turn button.

A chat (or forum topic) holds one game at a time. `/new` over a lobby that has not started replaces it. `/new` over a running game is refused, unless nobody has made a move for `stale_game_timeout` seconds (default 600, 0 disables this) or the caller is the game's creator or a chat admin.

When every card is in someone's hand, the bot shuffles another card set into the deck and tells the chat. `max_decks` (default 4, environment variable `MAX_DECKS`) limits how many sets a game can use. It also caps the players per game so that the opening hands fit: 61 players with the default.

The bot logs to the console. `log_level` (default `INFO`) sets the detail: `INFO` logs game events such as games created, started and ended, players joining and leaving, and failed Telegram requests. `DEBUG` adds every card played and every turn timer. To also write the log to a file, set `log_file` to a path, for example `/app/data/bot.log` in Docker. The bot rotates that file at 10 MB and keeps five old files. Both options can also be set through the `LOG_LEVEL` and `LOG_FILE` environment variables.

For testing, `debug_commands` (or the `DEBUG_COMMANDS` environment variable) adds two commands for players in a running game. `/debug_draw 5` draws five cards, and `/debug_draw max` moves every card but one from the deck to your hand. `/debug_hand r_7 b_skip draw_four` replaces your hand with the named cards (colours `r`, `b`, `g`, `y`; values `0` to `9`, `draw`, `reverse`, `skip`; or `colorchooser` and `draw_four`). Anyone in a game can use them, so leave the option off on a public bot.

Then run the bot with `uv run bot.py`.

To run the tests: `uv run pytest`. CI also checks formatting, lint and types with `uv run ruff format --check`, `uv run ruff check` and `uv run ty check`.

Code documentation is minimal but there.
