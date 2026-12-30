"""Runs the bot's real `main()` with its edges faked, for tests/test_logging.py.

Usage: python -m tests.fake_bot <case>

It is a separate process because `init_logging` adds no handlers under pytest, and because
what Python prints for an uncaught exception is part of what is under test.
"""

import asyncio
import os
import signal
import socket
import sys

import httpx
from logger import get_logger

import main
from rltournamentbot import config

CASE = sys.argv[1]
TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]

polled = asyncio.Event()
get_updates_calls = 0


async def _fake_telegram(transport, request: httpx.Request) -> httpx.Response:
    global get_updates_calls
    method = request.url.path.rsplit("/", 1)[-1]
    if method == "getMe" and CASE == "rejected-token":
        error = {"ok": False, "error_code": 401, "description": "Unauthorized"}
        return httpx.Response(401, json=error)

    result: object = True
    if method == "getMe":
        result = {"id": 1, "is_bot": True, "first_name": "Fake", "username": "fake_bot"}
    elif method == "getUpdates":
        get_updates_calls += 1
        # By the second call, httpx has logged the first one.
        if get_updates_calls > 1:
            polled.set()
        await asyncio.sleep(0.05)
        result = []
    elif method == "sendMessage":
        result = {"message_id": 1, "date": 0, "chat": {"id": 1, "type": "private"}}
    return httpx.Response(200, json={"ok": True, "result": result})


async def _scenario(app, _config) -> None:
    """Takes the place of the Liquipedia poll loop."""
    if CASE == "rejected-token":
        await asyncio.Event().wait()  # startup fails and cancels this

    async with asyncio.timeout(30):
        await polled.wait()
        while not app.running:
            await asyncio.sleep(0.01)

    logger = get_logger("fake_bot")
    match CASE:
        case "request":
            await app.bot.send_message(chat_id=1, text="hi")
        case "message":
            logger.info("token: %s", TOKEN)
        case "traceback":
            try:
                raise RuntimeError(f"failed with {TOKEN}")
            except RuntimeError:
                logger.exception("Request failed")
        case "bad-args":
            logger.info("%d", TOKEN)
    os.kill(os.getpid(), signal.SIGTERM)


def _no_network(*args, **kwargs):
    raise OSError("tests must not reach the network")


if __name__ == "__main__":
    socket.getaddrinfo = _no_network
    httpx.AsyncHTTPTransport.handle_async_request = _fake_telegram
    config.load_dotenv = lambda **kwargs: False  # a local .env must not replace the fake token
    main._poll_task = _scenario
    if CASE == "terminal":
        sys.stdout.isatty = lambda: True
    main.main()
