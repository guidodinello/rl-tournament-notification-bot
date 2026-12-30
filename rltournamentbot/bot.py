import asyncio
import json
import re
from datetime import UTC, date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from typing import Any, TypedDict

import aiohttp
from logger import get_logger
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackContext,
    CommandHandler,
)
from telegram.helpers import escape_markdown

from .config import Config
from .liquipedia import ParseResult, fetch_upcoming_tournaments
from .models import Tournament
from .twitch_drops import enrich_with_drops

logger = get_logger(__name__)

_DROPS_FAILURE_ALERT_THRESHOLD = 3
# Stand-in "problem" for a page on which no panel at all was recognized.
_PARSER_BLIND = "<blind>"


class DropsHealth(TypedDict):
    consecutive_failures: int
    alerted: bool


class ParserHealth(TypedDict):
    # The problem we last alerted about (unrecognized panel headings, or a
    # marker for "nothing recognized at all"); None while the parser is healthy.
    alerted_for: tuple[str, ...] | None


class BotData(TypedDict):
    config: Config
    chat_store: ChatStore
    announced: AnnouncedTracker
    notify_lock: asyncio.Lock
    drops_health: DropsHealth
    parser_health: ParserHealth
    _application: Application


CustomContext = CallbackContext[Any, dict, dict, BotData]

_TYPE_ICONS = {
    "World Championship": "\U0001f3c6",
    "Major": "\U0001f30d",
    "Championship": "\U0001f3c5",
    "Open": "\U0001f3b2",
    "Last Chance Qualifier": "\U0001f3aa",
    "Qualifier": "\U0001f39f",
    "International Event": "\U0001f30e",
}

_TYPE_LABELS = {
    "World Championship": "World Championship",
    "Major": "Major",
    "Championship": "Championship",
    "Open": "Opens",
    "Last Chance Qualifier": "Last Chance Qualifier",
    "Qualifier": "Clasificatorios",
    "International Event": "Eventos Internacionales",
}

MONTHS_ES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]


# Uruguay is permanently UTC-3 (no DST since 2015), so a fixed offset is exact.
UY_TZ = timezone(timedelta(hours=-3))


def _format_date(d: date) -> str:
    return f"{d.day} de {MONTHS_ES[d.month - 1]}"


def _local_date_and_time(t: Tournament) -> tuple[date, str | None]:
    # When we have a precise timestamp, derive BOTH the displayed date and time
    # from the same Uruguay-local instant, so a late-UTC event (e.g. 01:00 UTC)
    # doesn't show its UTC calendar date next to a previous-day local time.
    # Worlds/Majors are date-only (parsed from "N Days Away"), so no time.
    if t.start_time is None:
        return t.start_date, None
    local = t.start_time.astimezone(UY_TZ)
    return local.date(), local.strftime("%H:%M")


def _days_until(t: Tournament) -> int:
    # Count days against the same Uruguay-local reference used for display, so
    # "¡Hoy!"/"X días" never contradicts the printed date.
    start, _ = _local_date_and_time(t)
    today = datetime.now(UY_TZ).date()
    return (start - today).days


def _tournament_id(t: Tournament) -> str:
    # Excludes start_date so a Liquipedia date nudge isn't seen as a new event
    # (which would re-fire or, mid-window, drop the alert). Includes the
    # Liquipedia URL -- stable per event page -- so distinct same-name/region
    # occurrences (e.g. two Opens in a season) stay distinct; the name already
    # carries the year and mode. Falls back to name+region when no URL is set.
    raw = f"{t.name}-{t.region}-{t.liquipedia_url}".lower()
    return re.sub(r"[^a-z0-9-]+", "-", raw).strip("-")


def _build_tournament_keyboard(t: Tournament) -> InlineKeyboardMarkup:
    full_url = f"https://liquipedia.net{t.liquipedia_url}"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Ver en Liquipedia", url=full_url)],
        ]
    )


def _build_multi_tournament_keyboard(tournaments: list[Tournament]) -> InlineKeyboardMarkup:
    rows = []
    for t in tournaments:
        full_url = f"https://liquipedia.net{t.liquipedia_url}"
        rows.append([InlineKeyboardButton(f"Ver {t.region} en Liquipedia", url=full_url)])
    return InlineKeyboardMarkup(rows)


def _is_live(t: Tournament) -> bool:
    # Date-only events (Worlds/Majors parsed from "N Days Away") have no
    # start_time, so we can't know if they've started -- never mark them live.
    if t.start_time is None:
        return False
    return datetime.now(UTC) >= t.start_time


def _format_tournament_message(t: Tournament, *, live: bool = False) -> str:
    icon = _TYPE_ICONS.get(t.event_type, "\U0001f3c6")
    mode_tag = f" [{t.mode}]" if t.mode else ""
    name = f"{icon} *{escape_markdown(t.name, version=1)}*{mode_tag}"
    local_date, time_str = _local_date_and_time(t)
    days_left = _days_until(t)
    date_str = _format_date(local_date)
    if live:
        day_str = "\U0001f534 EN VIVO"
    elif days_left > 0:
        day_str = f"\U0001f4c5 *{days_left} d\u00edas*"
    else:
        day_str = "\U0001f4c5 \u00a1Hoy!"

    lines = [
        name,
        "",
        f"\U0001f4c5 Comienza: {date_str} {day_str}",
        f"\U0001f30d Regi\u00f3n: {t.region}",
    ]

    if time_str:
        lines.append(f"\U0001f552 Hora: {time_str} (GMT\u22123)")

    if t.drops_campaign:
        campaign = escape_markdown(t.drops_campaign, version=1)
        lines.append(f"\U0001f381 Drops activos: {campaign}")

    return "\n".join(lines)


def _format_short_tournament(t: Tournament, *, live: bool = False) -> str:
    icon = "\U0001f534" if live else _TYPE_ICONS.get(t.event_type, "\U0001f3c6")
    mode_tag = f" [{t.mode}]" if t.mode else ""
    name = f"{icon} *{escape_markdown(t.name, version=1)}*{mode_tag}"
    _, time_str = _local_date_and_time(t)

    lines = [
        name,
        f"   \U0001f30d Regi\u00f3n: {t.region}",
    ]

    if time_str:
        time_line = f"   \U0001f552 {time_str} (GMT\u22123)"
        if live:
            time_line += " \u2014 \U0001f534 EN VIVO"
        lines.append(time_line)
    elif live:
        lines.append("   \U0001f534 EN VIVO")

    return "\n".join(lines)


class ChatStore:
    def __init__(self, path: Path = Path("user_chats.json")):
        self.path = path
        self._chats: dict[str, int] = {}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                self._chats = {str(k): v for k, v in data.get("chats", {}).items()}
            except json.JSONDecodeError, OSError:
                self._chats = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"chats": self._chats}, indent=2))

    def set_chat(self, user_id: int, chat_id: int) -> None:
        if self._chats.get(str(user_id)) == chat_id:
            return
        self._chats[str(user_id)] = chat_id
        self._save()

    def get_chat(self, user_id: int) -> int | None:
        return self._chats.get(str(user_id))


class AnnouncedTracker:
    def __init__(self, path: Path = Path("announced.json")):
        self.path = path
        self._announced: set[str] = set()
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                self._announced = set(data.get("announced", []))
            except json.JSONDecodeError, OSError:
                self._announced = set()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"announced": list(self._announced)}, indent=2))

    def is_announced(self, tid: str) -> bool:
        return tid in self._announced

    def mark_announced(self, tid: str) -> None:
        self._announced.add(tid)
        self._save()

    def clear(self) -> None:
        self._announced.clear()
        self._save()

    def remove(self, tid: str) -> None:
        self._announced.discard(tid)
        self._save()


def _require_auth(handler):
    @wraps(handler)
    async def wrapper(update: Update, context: CustomContext):
        user = update.effective_user
        config = context.bot_data["config"]
        if user is None or user.id not in config.allowed_user_ids:
            logger.warning("Unauthorized access attempt from user %s", user)
            if update.callback_query:
                await update.callback_query.answer("Access denied.")
            elif update.message:
                await update.message.reply_text("Access denied.")
            return
        # Remember the chat for every authorized interaction (not just /start),
        # so a user who only ever runs /next is still reachable for push alerts.
        chat = update.effective_chat
        if chat is not None:
            context.bot_data["chat_store"].set_chat(user.id, chat.id)
        return await handler(update, context)

    return wrapper


@_require_auth
async def cmd_start(update: Update, context: CustomContext) -> None:
    if update.message is None:
        return
    # The chat is registered by @_require_auth, so no need to do it here.
    await update.message.reply_text(
        "\U0001f916 \u00a1Hola! Soy el bot de notificaciones de torneos RLCS.\n\n"
        "Te avisar\u00e9 cuando se acerque un torneo.\n\n"
        "Comandos:\n"
        "/next \u2014 Pr\u00f3ximo torneo RLCS\n"
        "/schedule \u2014 Todos los pr\u00f3ximos torneos\n"
        "/refresh \u2014 Recargar datos desde Liquipedia\n"
        "/help \u2014 Este mensaje"
    )


@_require_auth
async def cmd_help(update: Update, context: CustomContext) -> None:
    await cmd_start(update, context)


@_require_auth
async def cmd_next(update: Update, context: CustomContext) -> None:
    if update.message is None:
        return

    msg = await update.message.reply_text("Buscando pr\u00f3ximo torneo...")
    tournaments = await _fetch_tournaments(context.bot_data)
    if not tournaments:
        await msg.edit_text("No se encontraron torneos RLCS pr\u00f3ximos.")
        return

    groups: dict[int, list[Tournament]] = {}
    for t in tournaments:
        # Clamp to 0 so a still-running event whose local calendar date has
        # already ticked over to "yesterday" (e.g. started late UTC, near
        # midnight UY-local) still groups with today instead of vanishing
        # into its own single-item "past" bucket.
        groups.setdefault(max(_days_until(t), 0), []).append(t)

    min_days = min(groups.keys())
    next_group = groups[min_days]

    if len(next_group) == 1 and min_days > 0:
        # Single future tournament -- keep the existing single-item format.
        text = _format_tournament_message(next_group[0], live=False)
        keyboard = _build_tournament_keyboard(next_group[0])
    else:
        # Multiple tournaments, or tournaments starting today -- grouped list.
        header_date = datetime.now(UY_TZ).date() + timedelta(days=min_days)
        date_str = _format_date(header_date)

        lines = [f"\U0001f4c5 *Pr\u00f3ximos torneos \u2014 {date_str}*\n"]
        for t in next_group:
            lines.append(_format_short_tournament(t, live=_is_live(t)))
            lines.append("")

        text = "\n".join(lines)
        keyboard = _build_multi_tournament_keyboard(next_group)

    await msg.edit_text(text, parse_mode="Markdown", reply_markup=keyboard)


@_require_auth
async def cmd_schedule(update: Update, context: CustomContext) -> None:
    if update.message is None:
        return

    msg = await update.message.reply_text("Cargando calendario...")
    tournaments = await _fetch_tournaments(context.bot_data)
    if not tournaments:
        await msg.edit_text("No se encontraron torneos RLCS pr\u00f3ximos.")
        return

    groups: dict[str, list[Tournament]] = {}
    for t in tournaments:
        groups.setdefault(t.event_type, []).append(t)

    lines: list[str] = ["\U0001f4cb *Pr\u00f3ximos torneos RLCS:*\n"]

    type_order = [
        "World Championship",
        "Major",
        "Championship",
        "Open",
        "Last Chance Qualifier",
        "Qualifier",
        "International Event",
    ]
    # A type the parser starts emitting later must still be listed.
    type_order += [et for et in groups if et not in type_order]

    for event_type in type_order:
        group = groups.get(event_type)
        if not group:
            continue

        icon = _TYPE_ICONS.get(event_type, "\U0001f3c6")
        label = _TYPE_LABELS.get(event_type, event_type)
        lines.append(f"{icon} *{label}*")
        # 3v3 is the default format; only spell the mode out when it varies.
        show_mode = any(t.mode not in (None, "3v3") for t in group)

        for t in group:
            days = _days_until(t)
            local_date, time_str = _local_date_and_time(t)
            date_str = _format_date(local_date)
            where = escape_markdown(t.region, version=1)
            # These have no common series: the region alone doesn't say which is which.
            if event_type == "International Event":
                where = f"{escape_markdown(t.name, version=1)} \u2014 {where}"
            if _is_live(t):
                day_str = "\U0001f534 EN VIVO"
            else:
                day_str = f"{days} d\u00edas" if days > 0 else "\u00a1Hoy!"

            when = f"{date_str} {time_str}h" if time_str else date_str

            if show_mode:
                entry = f"  \u2022 {t.mode} \u2014 {where} \u2014 {day_str} ({when})"
            else:
                entry = f"  \u2022 {where} \u2014 {day_str} ({when})"

            if t.drops_campaign:
                entry += f" \U0001f381 {escape_markdown(t.drops_campaign, version=1)}"

            lines.append(entry)

        lines.append("")

    await msg.edit_text("\n".join(lines), parse_mode="Markdown")


@_require_auth
async def cmd_refresh(update: Update, context: CustomContext) -> None:
    if update.message is None:
        return

    await update.message.reply_text("Recargando datos desde Liquipedia...")
    tournaments = await _fetch_tournaments(context.bot_data)
    if tournaments:
        await update.message.reply_text(f"Listo. {len(tournaments)} torneo(s) encontrado(s).")
        await _check_and_notify(context.bot_data, tournaments, force_notify=False)
    else:
        await update.message.reply_text("No se encontraron torneos o hubo un error.")


async def _track_drops_health(bot_data: BotData, had_failure: bool) -> None:
    health = bot_data["drops_health"]

    if had_failure:
        health["consecutive_failures"] += 1
        if health["consecutive_failures"] < _DROPS_FAILURE_ALERT_THRESHOLD or health["alerted"]:
            return
        health["alerted"] = True
        text = (
            f"⚠️ El chequeo de Twitch Drops falló "
            f"{health['consecutive_failures']} veces seguidas. Las notificaciones de "
            f"torneos siguen funcionando normalmente, sin el dato de drops."
        )
    else:
        was_alerted = health["alerted"]
        health["consecutive_failures"] = 0
        health["alerted"] = False
        if not was_alerted:
            return
        text = "✅ El chequeo de Twitch Drops volvió a funcionar."

    await _broadcast(bot_data, text)


async def _track_parser_health(bot_data: BotData, result: ParseResult) -> None:
    """Tell the users when Liquipedia's layout outgrows the parser.

    Without this the bot just goes quiet: an unreadable page looks exactly
    like "no upcoming tournaments".
    """
    if not result.fetched:
        return

    health = bot_data["parser_health"]
    problem: tuple[str, ...] | None = None
    if result.blind:
        problem = (_PARSER_BLIND,)
    elif result.unrecognized:
        problem = tuple(sorted(result.unrecognized))

    if problem == health["alerted_for"]:
        return

    if problem is None:
        text = "\u2705 Volv\u00ed a leer bien la p\u00e1gina de eventos de Liquipedia."
    elif result.blind:
        text = (
            "\u26a0\ufe0f Liquipedia cambi\u00f3 de formato: no pude leer ning\u00fan torneo "
            "de la p\u00e1gina de eventos. No voy a poder avisarte hasta que se "
            "actualice el bot."
        )
    else:
        panels = ", ".join(f"\u00ab{h}\u00bb" for h in problem)
        one = len(problem) == 1
        events = "un evento" if one else "eventos"
        of_those = "ese torneo" if one else "esos torneos"
        text = (
            f"\u26a0\ufe0f Hay {events} en Liquipedia que el bot no sabe leer: {panels}. "
            f"Puede que falten avisos de {of_those} hasta que se actualice el bot."
        )

    if await _broadcast(bot_data, text):
        health["alerted_for"] = problem


async def _broadcast(bot_data: BotData, text: str) -> bool:
    """Send a plain-text notice to every allowed user; True if anyone got it."""
    app = bot_data.get("_application")
    if app is None:
        logger.warning("Application not ready yet; skipping notice: %s", text)
        return False

    delivered = False
    for uid in bot_data["config"].allowed_user_ids:
        chat_id = bot_data["chat_store"].get_chat(uid)
        if chat_id is None:
            continue
        try:
            await app.bot.send_message(chat_id=chat_id, text=text)
            delivered = True
        except Exception:
            logger.exception("Failed to send notice to user %s", uid)
    return delivered


async def _fetch_tournaments(bot_data: BotData) -> list[Tournament]:
    result = await fetch_upcoming_tournaments()
    tournaments = result.tournaments
    config = bot_data["config"]

    try:
        await _track_parser_health(bot_data, result)
    except Exception:
        logger.exception("Parser health check failed unexpectedly")

    if not config.twitch_drops_enabled or not tournaments:
        return tournaments

    try:
        async with aiohttp.ClientSession() as session:
            tournaments, failures = await enrich_with_drops(tournaments, session)
        await _track_drops_health(bot_data, failures > 0)
    except Exception:
        logger.exception("Twitch drops enrichment failed unexpectedly")
        await _track_drops_health(bot_data, True)

    return tournaments


async def _check_and_notify(
    bot_data: BotData,
    tournaments: list[Tournament],
    *,
    force_notify: bool = False,
) -> None:
    config = bot_data["config"]
    announced = bot_data["announced"]
    chat_store = bot_data["chat_store"]
    lock = bot_data["notify_lock"]
    app = bot_data.get("_application")

    if app is None:
        logger.warning("Application not ready yet; skipping notification check")
        return

    # Serialize against a concurrent caller (background poll vs. /refresh): both
    # share one tracker, so without this the check-then-send-then-mark window
    # (which spans an await) could let both send the same notification.
    async with lock:
        for t in tournaments:
            days = _days_until(t)
            if days > config.notify_days_ahead and not force_notify:
                continue

            tid = _tournament_id(t)
            text = _format_tournament_message(t, live=_is_live(t))
            keyboard = _build_tournament_keyboard(t)

            for uid in config.allowed_user_ids:
                # Dedup per user: a missing chat or a failed send for one user
                # must not suppress the alert for the others.
                key = f"{tid}:{uid}"
                if announced.is_announced(key) and not force_notify:
                    continue

                chat_id = chat_store.get_chat(uid)
                if chat_id is None:
                    logger.warning("No chat_id stored for user %s, skipping notification", uid)
                    continue

                try:
                    await app.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode="Markdown",
                        reply_markup=keyboard,
                    )
                    # Mark only after this user's delivery succeeds, so a missing
                    # chat or a transient failure stays retryable on the next poll.
                    announced.mark_announced(key)
                    logger.info("Notified user %s about %s (starts in %d days)", uid, t.name, days)
                except Exception:
                    logger.exception("Failed to send notification for %s to user %s", t.name, uid)


async def _poll_task(app: Application, config: Config) -> None:
    logger.info(
        "Poll task started (interval=%d min, notify_days_ahead=%d)",
        config.poll_interval_minutes,
        config.notify_days_ahead,
    )

    while True:
        try:
            logger.info("Polling Liquipedia for new tournaments...")
            tournaments = await _fetch_tournaments(app.bot_data)
            if tournaments:
                await _check_and_notify(app.bot_data, tournaments)
        except asyncio.CancelledError:
            logger.info("Poll task cancelled")
            break
        except Exception:
            logger.exception("Error in poll task")

        # Sleep outside the work try/except so an error never skips the wait
        # and busy-loops on Liquipedia.
        try:
            await asyncio.sleep(config.poll_interval_minutes * 60)
        except asyncio.CancelledError:
            logger.info("Poll task cancelled")
            break


def build_application(config: Config, app: Application) -> Application:
    app.bot_data["config"] = config
    app.bot_data["chat_store"] = ChatStore(config.state_dir / "user_chats.json")
    app.bot_data["announced"] = AnnouncedTracker(config.state_dir / "announced.json")
    app.bot_data["notify_lock"] = asyncio.Lock()
    app.bot_data["drops_health"] = DropsHealth(consecutive_failures=0, alerted=False)
    app.bot_data["parser_health"] = ParserHealth(alerted_for=None)
    app.bot_data["_application"] = app

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("next", cmd_next))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CommandHandler("refresh", cmd_refresh))

    return app
