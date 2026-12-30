import asyncio
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from rltournamentbot import bot
from rltournamentbot.liquipedia import ParseResult, parse_tournaments
from rltournamentbot.models import Tournament

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeBot:
    def __init__(self):
        self.sent: list[str] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append(text)


def _bot_data():
    fake = _FakeBot()
    data = {
        "config": SimpleNamespace(allowed_user_ids=[1]),
        "chat_store": SimpleNamespace(get_chat=lambda uid: 100),
        "parser_health": bot.ParserHealth(alerted_for=None),
        "_application": SimpleNamespace(bot=fake),
    }
    return data, fake


def _track(data, result):
    asyncio.run(bot._track_parser_health(data, result))


def _schedule(monkeypatch, *tournaments: Tournament) -> str:
    """The text /schedule answers with for these tournaments."""
    edited: list[str] = []

    async def fetch(bot_data):
        return list(tournaments)

    async def edit_text(text, **kwargs):
        edited.append(text)

    async def reply_text(text, **kwargs):
        return SimpleNamespace(edit_text=edit_text)

    monkeypatch.setattr(bot, "_fetch_tournaments", fetch)
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        effective_chat=None,
        message=SimpleNamespace(reply_text=reply_text),
    )
    config = SimpleNamespace(allowed_user_ids=[1])
    context = SimpleNamespace(bot_data={"config": config})
    asyncio.run(bot.cmd_schedule(update, context))
    return edited[-1]


def _event(name: str, event_type: str, region: str, mode: str = "3v3") -> Tournament:
    return Tournament(name, date(2099, 1, 11), None, region, "/x", event_type, mode)


def test_schedule_names_each_international_event(monkeypatch):
    text = _schedule(
        monkeypatch,
        _event("FIFAe 2026 World Cup", "International Event", "International"),
        _event("Some_Cup", "International Event", "France", mode="2v2"),
        _event("RLCS 2027: Major", "Major", "England"),
    )
    lines = [line for line in text.splitlines() if line.startswith("  •")]
    assert lines[0].startswith("  • England — ")
    assert lines[1].startswith("  • 3v3 — FIFAe 2026 World Cup — International — ")
    assert lines[2].startswith("  • 2v2 — Some\\_Cup — France — ")


def test_schedule_names_an_international_event_without_a_mode_column(monkeypatch):
    text = _schedule(
        monkeypatch, _event("FIFAe 2026 World Cup", "International Event", "International")
    )
    assert "  • FIFAe 2026 World Cup — International — " in text


def test_healthy_parser_stays_quiet():
    data, fake = _bot_data()
    _track(data, ParseResult([]))
    assert fake.sent == []


def test_unrecognized_panel_alerts_once_then_reports_recovery():
    data, fake = _bot_data()
    broken = ParseResult([], unrecognized=("Rocket League Masters 2027",))

    _track(data, broken)
    _track(data, broken)
    assert len(fake.sent) == 1
    assert "Rocket League Masters 2027" in fake.sent[0]

    _track(data, ParseResult([]))
    assert len(fake.sent) == 2
    assert fake.sent[1].startswith("✅")


def test_one_unread_box_is_named_without_claiming_a_format_change():
    data, fake = _bot_data()
    _track(data, ParseResult([], unrecognized=("FIFAe 2026 World Cup",)))
    assert fake.sent == [
        "⚠️ Hay un evento en Liquipedia que el bot no sabe leer: «FIFAe 2026 World Cup». "
        "Puede que falten avisos de ese torneo hasta que se actualice el bot."
    ]


def test_several_unread_boxes_are_all_named():
    data, fake = _bot_data()
    _track(data, ParseResult([], unrecognized=("B Cup", "A Cup")))
    assert fake.sent == [
        "⚠️ Hay eventos en Liquipedia que el bot no sabe leer: «A Cup», «B Cup». "
        "Puede que falten avisos de esos torneos hasta que se actualice el bot."
    ]


def test_a_page_with_nothing_readable_is_a_format_change():
    data, fake = _bot_data()
    _track(data, ParseResult([], blind=True))
    assert "Liquipedia cambió de formato" in fake.sent[0]


def test_a_different_problem_alerts_again():
    data, fake = _bot_data()
    _track(data, ParseResult([], unrecognized=("A",)))
    _track(data, ParseResult([], blind=True))
    assert len(fake.sent) == 2


def test_fetch_failure_is_not_a_format_change():
    data, fake = _bot_data()
    _track(data, ParseResult([], unrecognized=("A",)))
    _track(data, ParseResult([], fetched=False))
    assert len(fake.sent) == 1
    assert data["parser_health"]["alerted_for"] == ("A",)


def test_alert_is_retried_until_someone_receives_it():
    data, fake = _bot_data()
    data["chat_store"] = SimpleNamespace(get_chat=lambda uid: None)
    _track(data, ParseResult([], blind=True))
    assert fake.sent == []
    assert data["parser_health"]["alerted_for"] is None


def test_ids_of_already_announced_tournaments_do_not_change():
    html = (FIXTURES / "rlcs_events_2026-11-15.html").read_text()
    tournaments = parse_tournaments(html, today=date(2026, 11, 15)).tournaments

    rlcs = "rocketleague-rocket-league-championship-series-club-championship-2027-kick-off"
    name = "rlcs-2027-club-championship---kick-off"
    assert {bot._tournament_id(t) for t in tournaments} == {
        f"{name}-england--{rlcs}",
        f"{name}-open-north-america-north-america--{rlcs}-north-america",
        f"{name}-open-europe-europe--{rlcs}-europe",
        f"{name}-open-south-america-south-america--{rlcs}-south-america",
    }


def test_a_countdown_in_the_title_does_not_change_the_id():
    html = (FIXTURES / "rlcs_events_2026-12-30.html").read_text()
    with_countdown = html.replace(
        "FIFAe 2026 World Cup</div>", "FIFAe 2026 World Cup - 12 Days Away</div>"
    )
    assert with_countdown != html

    (plain,) = parse_tournaments(html, today=date(2026, 12, 30)).tournaments
    (counted,) = parse_tournaments(with_countdown, today=date(2026, 12, 30)).tournaments
    assert bot._tournament_id(plain) == bot._tournament_id(counted)


def test_2027_tournaments_format_and_get_distinct_ids():
    html = (FIXTURES / "rlcs_events_2026-11-15.html").read_text()
    tournaments = parse_tournaments(html, today=date(2026, 11, 15)).tournaments

    ids = {bot._tournament_id(t) for t in tournaments}
    assert len(ids) == len(tournaments)

    for t in tournaments:
        text = bot._format_tournament_message(t)
        assert t.region in text
        assert t.event_type in bot._TYPE_ICONS
