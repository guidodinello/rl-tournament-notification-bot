from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from rltournamentbot.liquipedia import parse_tournaments

FIXTURES = Path(__file__).parent / "fixtures"
RLCS = "/rocketleague/Rocket_League_Championship_Series"


def _parse(name: str, today: date):
    return parse_tournaments((FIXTURES / name).read_text(), today=today)


def _page(*panels: str) -> str:
    return f'<div class="mw-parser-output">{"".join(panels)}</div>'


def _panel(heading: str, body: str = "") -> str:
    return (
        '<div class="panel-box">'
        f'<div class="panel-box-heading">{heading}</div>'
        f'<div class="panel-box-body">{body}</div>'
        "</div>"
    )


def _region_col(region: str, when: datetime | None) -> str:
    timer = (
        f'<span class="timer-object" data-timestamp="{int(when.timestamp())}"></span>'
        if when
        else ""
    )
    return f'<div class="lp-col"><a href="/rocketleague/X/{region}">{region}</a>{timer}</div>'


TODAY = date(2026, 11, 15)
SOON = datetime(2026, 11, 20, 18, 0, tzinfo=UTC)


class TestClubChampionship2027:
    """The layout that went unparsed: RLCS 2027 "Club Championship - Kick-Off"."""

    result = _parse("rlcs_events_2026-11-15.html", TODAY)

    def test_nothing_is_left_unread(self):
        assert self.result.unrecognized == ()
        assert not self.result.blind

    def test_headline_event(self):
        (event,) = (t for t in self.result.tournaments if t.event_type == "Championship")
        assert event.name == "RLCS 2027: Club Championship - Kick-Off"
        assert event.start_date == date(2026, 12, 9)  # "24 Days Away"
        assert event.region == "England"
        assert event.liquipedia_url == f"{RLCS}/Club_Championship/2027/Kick-Off"
        assert event.start_time is None
        # The regional Opens' streams belong to the Opens, not to the headline.
        assert event.twitch_channels == ()

    def test_regional_opens(self):
        opens = {t.region: t for t in self.result.tournaments if t.event_type == "Open"}
        # Middle East & North Africa has no start timer yet, so it is left out.
        assert set(opens) == {"North America", "Europe", "South America"}

        na = opens["North America"]
        assert na.name == "RLCS 2027 Club Championship - Kick-Off Open — North America"
        assert na.mode == "3v3"
        assert na.start_time == datetime(2026, 11, 15, 18, 0, tzinfo=UTC)
        assert na.liquipedia_url == f"{RLCS}/Club_Championship/2027/Kick-Off/North_America"
        assert na.twitch_channels == ("Rocket_League",)

        assert opens["Europe"].start_time == datetime(2026, 11, 15, 17, 0, tzinfo=UTC)
        assert opens["South America"].start_time == datetime(2026, 11, 15, 19, 0, tzinfo=UTC)
        assert opens["South America"].twitch_channels == ("dudsmelow",)

    def test_only_these_events(self):
        assert len(self.result.tournaments) == 4


class TestWorlds2026:
    """Regression: the 2026 layout must parse exactly as it did before."""

    result = _parse("rlcs_events_2026-06-14.html", date(2026, 6, 14))

    def test_nothing_is_left_unread(self):
        assert self.result.unrecognized == ()
        assert not self.result.blind

    def test_events(self):
        got = [
            (t.name, t.start_date.isoformat(), t.event_type, t.mode)
            for t in self.result.tournaments
        ]
        lcq, open_ = "Last Chance Qualifier", "Open"
        assert got == [
            ("RLCS 2026: World Championship", "2026-09-08", "World Championship", "3v3"),
            (f"RLCS 2026 {lcq} — North America", "2026-07-03", lcq, "3v3"),
            (f"RLCS 2026 {lcq} — Europe", "2026-07-03", lcq, "3v3"),
            (f"RLCS 2026 {lcq} — South America", "2026-07-03", lcq, "3v3"),
            (f"RLCS 2026 {lcq} — Middle East & North Africa", "2026-07-02", lcq, "3v3"),
            ("RLCS 2026 1v1 Open — North America", "2026-06-21", open_, "1v1"),
            ("RLCS 2026 1v1 Open — Europe", "2026-06-19", open_, "1v1"),
            ("RLCS 2026 1v1 Open — Oceania", "2026-06-21", open_, "1v1"),
            ("RLCS 2026 1v1 Open — South America", "2026-06-19", open_, "1v1"),
            ("RLCS 2026 1v1 Open — Middle East & North Africa", "2026-06-20", open_, "1v1"),
            ("RLCS 2026 1v1 Open — Asia-Pacific", "2026-06-19", open_, "1v1"),
            ("RLCS 2026 1v1 Open — Sub-Saharan Africa", "2026-06-21", open_, "1v1"),
            ("Esports World Cup 2026", "2026-08-11", "International Event", "3v3"),
            ("Esports Nations Cup 2026", "2026-11-02", "International Event", "3v3"),
        ]

    def test_details(self):
        by_name = {t.name: t for t in self.result.tournaments}
        worlds = by_name["RLCS 2026: World Championship"]
        assert worlds.region == "United States"
        assert worlds.liquipedia_url == f"{RLCS}/2026"
        assert worlds.twitch_channels == ("Rocket_League",)

        oce = by_name["RLCS 2026 1v1 Open — Oceania"]
        assert oce.start_time == datetime(2026, 6, 21, 7, 0, tzinfo=UTC)
        assert oce.liquipedia_url == f"{RLCS}/2026/1v1/Oceania"
        assert oce.twitch_channels == ("RocketLeagueOCE", "CJCJ")

    def test_past_opens_are_dropped(self):
        # The 2v2 Opens were already played on the snapshot date.
        assert not [t for t in self.result.tournaments if t.mode == "2v2"]


class TestPage2026_12_30:
    """The page on which a finished Kick-Off and the FIFAe World Cup were misread."""

    result = _parse("rlcs_events_2026-12-30.html", date(2026, 12, 30))

    def test_the_finished_kick_off_is_not_listed(self):
        assert not [t for t in self.result.tournaments if "Kick-Off" in t.name]

    def test_the_world_cup_is_the_only_tournament(self):
        (cup,) = self.result.tournaments
        assert cup.name == "FIFAe 2026 World Cup"
        assert cup.start_time == datetime(2027, 1, 11, 4, 0, tzinfo=UTC)
        assert cup.start_date == date(2027, 1, 11)
        assert cup.liquipedia_url == "/rocketleague/FIFAe_World_Cup/2026"
        assert cup.event_type == "International Event"
        assert cup.region == "International"
        assert cup.mode == "3v3"

    def test_nothing_is_left_unread(self):
        assert self.result.unrecognized == ()
        assert not self.result.blind


def _phase_col(phase: str, when: datetime | None, extra: str = "") -> str:
    timer = (
        f'<span class="timer-object" data-timestamp="{int(when.timestamp())}"></span>'
        if when
        else ""
    )
    href = f"/rocketleague/Cup/2028#{phase}"
    return f'<div class="lp-col"><a href="{href}">{phase}</a>{extra}{timer}</div>'


class TestPhasedEvents:
    """A box with one timer per phase of the same event, not per region."""

    LATER = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)
    PAST = datetime(2026, 11, 10, 18, 0, tzinfo=UTC)

    def _cup(self, title: str, first: datetime | None, second: datetime | None):
        cols = _phase_col("Playoffs", second) + _phase_col("Group_Stage", first)
        return parse_tournaments(_page(_panel(title, cols)), today=TODAY)

    def test_one_tournament_at_the_earliest_phase(self):
        result = self._cup("Cup 2028", SOON, self.LATER)
        (cup,) = result.tournaments
        assert cup.start_time == SOON
        assert cup.liquipedia_url == "/rocketleague/Cup/2028"

    def test_listed_on_its_start_day(self):
        started = datetime(2026, 11, 15, 1, 0, tzinfo=UTC)
        (cup,) = self._cup("Cup 2028", started, self.LATER).tournaments
        assert cup.start_time == started

    def test_not_listed_nor_reported_once_it_has_started(self):
        result = self._cup("Cup 2028", self.PAST, self.LATER)
        assert result.tournaments == []
        assert result.unrecognized == ()
        assert not result.blind

    @pytest.mark.parametrize(
        "title, nested",
        [
            ("Champions Cup 2028", ""),
            ("Cup 2028 Champions", ""),
            ("Cup 2028", _panel("2027 Champions")),
        ],
    )
    def test_champions_does_not_hide_it_through_its_start_day(self, title, nested):
        tonight = datetime(2026, 11, 15, 23, 0, tzinfo=UTC)
        cols = _phase_col("Group_Stage", tonight) + _phase_col("Playoffs", self.LATER)
        html = _page(_panel(title, cols + nested))

        start_day = parse_tournaments(html, today=TODAY)
        assert [t.name for t in start_day.tournaments] == [title]
        assert parse_tournaments(html, today=date(2026, 11, 16)).tournaments == []

    def test_reported_when_its_countdown_contradicts_a_past_timer(self):
        result = self._cup("Cup 2028 - 5 Days Away", self.PAST, self.LATER)
        assert result.tournaments == []
        assert result.unrecognized == ("Cup 2028",)

    def test_the_phase_streams_belong_to_the_event(self):
        stream = '<a href="/rocketleague/Special:Stream/twitch/Cup_TV">watch</a>'
        html = _page(_panel("Cup 2028", _phase_col("Playoffs", SOON, stream)))
        (cup,) = parse_tournaments(html, today=TODAY).tournaments
        assert cup.twitch_channels == ("Cup_TV",)

    def test_sections_of_different_pages_are_not_phases(self):
        cols = "".join(
            f'<div class="lp-col"><a href="/rocketleague/Cup/{region}#Bracket">{region}</a>'
            f'<span class="timer-object" data-timestamp="{int(SOON.timestamp())}"></span></div>'
            for region in ("Europe", "Oceania")
        )
        result = parse_tournaments(_page(_panel("Cup 2028", cols)), today=TODAY)
        assert result.tournaments == []
        assert result.unrecognized == ("Cup 2028",)


class TestFutureLayouts:
    """Panels are read by structure, so renamed events keep working."""

    def test_renamed_headline_event(self):
        result = parse_tournaments(
            _page(_panel("RLCS 2028: Grand Prix - 10 Days Away")), today=TODAY
        )
        (event,) = result.tournaments
        assert event.name == "RLCS 2028: Grand Prix"
        assert event.event_type == "Championship"
        assert event.start_date == date(2026, 11, 25)

    def test_renamed_regional_panel(self):
        cols = _region_col("Europe", SOON) + _region_col("Oceania", None)
        html = _page(_panel("RLCS 2028: Grand Prix", _panel("Grand Prix - Play-Ins", cols)))
        result = parse_tournaments(html, today=TODAY)
        (play_in,) = (t for t in result.tournaments if t.event_type == "Qualifier")
        assert play_in.name == "RLCS 2028 Grand Prix - Play-Ins — Europe"
        assert play_in.start_time == SOON
        assert result.unrecognized == ()

    def test_finished_headline_event_is_dropped(self):
        html = _page(
            _panel("RLCS 2027: Club Championship - Kick-Off", _panel("Kick-Off Champions"))
        )
        assert parse_tournaments(html, today=TODAY).tournaments == []

    def test_side_mode_champions_do_not_finish_the_event(self):
        html = _page(_panel("RLCS 2027: World Championship", _panel("2v2 Champions")))
        (event,) = parse_tournaments(html, today=TODAY).tournaments
        assert event.start_date == TODAY

    @pytest.mark.parametrize("result_title", ["Champions", "1v1 Champion", "2v2 Champions"])
    def test_event_whose_own_title_announces_champions_is_dropped(self, result_title):
        html = _page(_panel(f"RLCS 2027: Kick-Off {result_title}"))
        assert parse_tournaments(html, today=TODAY).tournaments == []

    def test_a_championship_title_does_not_finish_the_event(self):
        html = _page(_panel("RLCS 2027: World Championship"))
        (event,) = parse_tournaments(html, today=TODAY).tournaments
        assert event.start_date == TODAY

    def test_a_countdown_wins_over_a_champions_title(self):
        html = _page(_panel("RLCS 2028: Champions - 10 Days Away"))
        (event,) = parse_tournaments(html, today=TODAY).tournaments
        assert event.start_date == date(2026, 11, 25)

    def test_a_finished_title_needs_no_body(self):
        html = _page(
            '<div class="panel-box">'
            '<div class="panel-box-heading">RLCS 2027: Kick-Off Champions</div>'
            "</div>"
        )
        assert parse_tournaments(html, today=TODAY).tournaments == []


class TestBlindSpots:
    def test_unknown_countdown_panel_is_reported(self):
        html = _page(
            _panel("RLCS 2027: Major - 5 Days Away"),
            _panel("Rocket League Masters 2027 - 12 Days Away"),
        )
        result = parse_tournaments(html, today=TODAY)
        assert [t.name for t in result.tournaments] == ["RLCS 2027: Major"]
        assert result.unrecognized == ("Rocket League Masters 2027",)
        assert not result.blind

    def test_unknown_panel_with_upcoming_timers_is_reported(self):
        html = _page(_panel("Rocket League Masters", _region_col("Europe", SOON)))
        assert parse_tournaments(html, today=TODAY).unrecognized == ("Rocket League Masters",)

    def test_ignored_and_stale_panels_are_not_reported(self):
        past = datetime(2026, 10, 24, 18, 0, tzinfo=UTC)
        html = _page(
            _panel("RLCS 2027: Major - 5 Days Away"),
            _panel("Collegiate Rocket League Spring 2027", _region_col("Europe", SOON)),
            _panel("Some Old Cup", _region_col("Europe", past)),
        )
        assert parse_tournaments(html, today=TODAY).unrecognized == ()

    def test_page_with_no_recognized_panel_is_blind(self):
        assert parse_tournaments(_page(_panel("Something Else")), today=TODAY).blind
        assert parse_tournaments("<div>unexpected</div>", today=TODAY).blind
