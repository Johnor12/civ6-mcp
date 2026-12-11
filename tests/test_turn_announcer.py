"""The turn announcer: who gets @'d in the game channel, when, and never twice."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import players  # noqa: E402
import turn_announcer  # noqa: E402
import turn_logger  # noqa: E402

MONDAY = datetime(2026, 10, 26)
RANDY = "U0B7FQ1GJ7N"
HELDI = "U0B1J1T47QC"
HUNTER = "U07G75S7JBS"
JOHN = "U035CAQE34H"
AARON = "U0AN2M2PENR"
BOT_USER, BOT_ID = "U0CC4C1D4BV", "B0CD50C6MDW"


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    """Day 0 is Monday 26 Oct 2026."""
    return MONDAY + timedelta(days=day, hours=hour, minutes=minute)


class FakeSlack:
    """conversations.history, chat.postMessage and auth.test on one channel, two messages a page."""

    PAGE = 2

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.posts: list[str] = []
        self.history_calls = 0
        self.fail_history = 0
        self.now = MONDAY

    def say(self, at: datetime, text: str, user: str = HELDI) -> None:
        self.messages.append({"ts": f"{at.timestamp():.6f}", "text": text, "user": user})

    def conversations_history(self, channel, oldest, limit, cursor=None, inclusive=False):
        assert channel == turn_announcer.CHANNEL
        self.history_calls += 1
        if self.fail_history:
            self.fail_history -= 1
            raise ConnectionError("slack is down")
        msgs = sorted(
            (m for m in self.messages if float(m["ts"]) > float(oldest) or (inclusive and float(m["ts"]) == float(oldest))),
            key=lambda m: -float(m["ts"]),
        )
        start = int(cursor or 0)
        more = start + self.PAGE < len(msgs)
        return {
            "messages": msgs[start : start + self.PAGE],
            "response_metadata": {"next_cursor": str(start + self.PAGE) if more else ""},
        }

    def chat_postMessage(self, channel, text):
        assert channel == turn_announcer.CHANNEL
        self.posts.append(text)
        self.messages.append({"ts": f"{self.now.timestamp():.6f}", "text": text, "user": BOT_USER, "bot_id": BOT_ID})
        return {"ok": True}

    def auth_test(self):
        return {"user_id": BOT_USER, "bot_id": BOT_ID}


@pytest.fixture
def slack(tmp_path, monkeypatch) -> FakeSlack:
    monkeypatch.setattr(turn_logger, "TURN_LOG_PATH", tmp_path / "turn_log.jsonl")
    monkeypatch.setattr(turn_logger, "log_current_turn", lambda path=None: pytest.fail("asked the game"))
    monkeypatch.setattr(turn_announcer, "LOCK_PATH", tmp_path / "turn_announcer.lock")
    monkeypatch.setattr(turn_announcer, "SAVES_DIR", tmp_path / "saves")  # no saves
    monkeypatch.setattr(turn_announcer, "_sent", set())
    monkeypatch.setattr(turn_announcer, "_bot_ids", None)
    monkeypatch.setattr(turn_announcer, "_retry_at", None)
    return FakeSlack()


def _turn(at: datetime, player: str = "Randy", turn: int = 3, leader: str = "LEADER_GENGHIS_KHAN") -> None:
    """The row the turn logger writes from the turn's line in Lua.log: its exact start."""
    turn_logger.record(turn, leader, player, at, poll_s=0)


def _taken(at: datetime, player: str = "Randy", turn: int = 3, leader: str = "LEADER_GENGHIS_KHAN", by: str = "player") -> None:
    """The taken log row the turn logger writes when the player presses Start Turn, or Claude takes the seat."""
    taken = turn_logger.turn_watch.TurnTaken(at, turn, leader, player, by)
    assert turn_logger.log_taken([taken]) == 1


def _check(slack: FakeSlack, at: datetime) -> bool:
    slack.now = at
    return turn_announcer.announce(slack, now=at)


class TestTurnStart:
    def test_new_turn_pings_the_player_once(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert slack.posts == [f"<@{RANDY}> it's your turn (today's turns: 0)."]  # the log begins here: no finished turn
        calls = slack.history_calls
        assert not _check(slack, _at(0, 10, 6))
        assert slack.history_calls == calls  # remembered, the channel is not read again

    def test_a_ping_by_another_player_counts(self, slack):
        # The finishing player pinged Randy before the logger saw the turn change.
        slack.say(_at(0, 9, 59), f"<@{RANDY}|Randy Schwemmer>")
        _turn(_at(0, 10))
        assert not _check(slack, _at(0, 10, 1))
        assert slack.posts == []

    def test_a_mention_from_an_earlier_turn_does_not_count(self, slack):
        slack.say(_at(0, 9), f"<@{RANDY}>")
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))

    def test_a_mention_on_a_later_page_counts(self, slack):
        _turn(_at(0, 10))
        slack.say(_at(0, 10), f"<@{RANDY}> go")
        for minute in range(1, 6):
            slack.say(_at(0, 10, minute), "chatter")
        assert not _check(slack, _at(0, 10, 6))
        assert slack.history_calls == 3

    def test_next_player_is_pinged_when_the_turn_changes(self, slack):
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 1))
        _turn(_at(0, 10, 30))  # Randy, the next seat
        assert _check(slack, _at(0, 10, 30))
        # Heldi's turn: half a poll before her row to half a poll before Randy's.
        assert slack.posts[-1] == f"<@{RANDY}> it's your turn (today's turns: 1). Since my last post: Heldi 30m 00s."

    def test_a_player_not_in_players_is_skipped(self, slack):
        _turn(_at(0, 10), player="Player 1")
        assert not _check(slack, _at(0, 10, 1))
        assert slack.posts == []


class TestRecentTurns:
    """The turn message lists the turns finished since the bot last posted, hand-pinged ones included."""

    def test_turns_since_the_last_post_are_listed_with_their_times(self, slack):
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 1))  # the bot's post
        _turn(_at(0, 10, 30))  # Randy
        slack.say(_at(0, 10, 30), f"<@{RANDY}>")  # pinged by hand: the bot stays quiet
        assert not _check(slack, _at(0, 10, 31))
        _turn(_at(0, 10, 40), player="Hunter", leader="LEADER_AMANITORE")
        slack.say(_at(0, 10, 40), f"<@{HUNTER}> go", user=RANDY)
        assert not _check(slack, _at(0, 10, 41))
        _turn(_at(0, 10, 50), player="John", leader="LEADER_LIME_THULE_DAVE")
        assert _check(slack, _at(0, 10, 51))
        assert slack.posts[-1] == (
            f"<@{JOHN}> it's your turn (today's turns: 3). Since my last post: Heldi 30m 00s, Randy 10m 00s, Hunter 10m 00s."
        )
        # The next post starts over from this one.
        _turn(_at(0, 11), player="Aaron", leader="LEADER_CLEOPATRA", turn=4)
        assert _check(slack, _at(0, 11, 1))
        assert slack.posts[-1] == f"<@{AARON}> it's your turn (today's turns: 4). Since my last post: John 10m 00s."

    def test_an_eliminated_player_is_not_listed(self, slack):
        # Heldi was eliminated after her turn 2: on turn 3 the game goes from Cameron straight to Randy.
        _turn(_at(0, 9), player="Heldi", turn=2, leader="LEADER_GITARJA")
        _turn(_at(0, 10), player="Cameron", leader="LEADER_JULIUS_CAESAR")
        assert _check(slack, _at(0, 10, 1))  # the bot's post
        _turn(_at(0, 10, 30))  # Randy
        assert _check(slack, _at(0, 10, 31))
        # Today's turns: Heldi's turn 2, the eight seats from Randy's turn 2 to Mike's turn 3, Cameron's.
        assert slack.posts[-1] == f"<@{RANDY}> it's your turn (today's turns: 10). Since my last post: Cameron 30m 00s."

    def test_the_list_gives_each_turns_play_time(self, slack):
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 20), player="Heldi", leader="LEADER_GITARJA")
        _turn(_at(0, 10, 30))  # Randy
        slack.say(_at(0, 10, 30), f"<@{RANDY}>")
        assert not _check(slack, _at(0, 10, 31))
        _taken(_at(0, 11, 30), by="claude")  # the hour was up: Claude took it
        _turn(_at(0, 11, 34), player="Hunter", leader="LEADER_AMANITORE")
        assert _check(slack, _at(0, 11, 35))
        assert slack.posts[-1] == (
            f"<@{HUNTER}> it's your turn (today's turns: 2). Since my last post: "
            "Heldi 30m 00s (play time: 10m 00s), Randy 1h 04m 00s (Claude, play time: 4m 00s)."
        )

    def test_a_hybrid_turn_is_listed_with_its_split(self, slack):
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 1))
        # Heldi takes her turn through Claude: three messages, Claude at work 1 + 2 + 5 of the 40 minutes.
        key = (3, "LEADER_GITARJA", "Heldi")
        turn_logger.log_run(key, _at(0, 10, 9), _at(0, 10, 11), "S1")
        _taken(_at(0, 10, 10), player="Heldi", leader="LEADER_GITARJA", by="claude")
        turn_logger.log_run(key, _at(0, 10, 20), _at(0, 10, 22), "S1")
        turn_logger.log_run(key, _at(0, 10, 45), _at(0, 10, 51), "S1")
        _turn(_at(0, 10, 50))  # Randy
        assert _check(slack, _at(0, 10, 51))
        assert slack.posts[-1] == (
            f"<@{RANDY}> it's your turn (today's turns: 1). Since my last post: "
            "Heldi 50m 00s (hybrid, play time: 40m 00s = Claude 8m 00s + Heldi 32m 00s)."
        )

    def test_the_list_counts_play_after_the_workday(self, slack):
        # Heldi's turn waited from 16:30, and she played it from 16:50 to 17:20:
        # 30m of workday time plus the 20m played after 17:00.
        _turn(_at(0, 16, 30), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 16, 31))
        _taken(_at(0, 16, 50), player="Heldi", leader="LEADER_GITARJA")
        _turn(_at(0, 17, 20))  # Randy
        assert _check(slack, _at(0, 17, 21))
        assert slack.posts[-1] == (
            f"<@{RANDY}> it's your turn (today's turns: 1). Since my last post: Heldi 50m 00s (play time: 30m 00s)."
        )

    def test_without_a_post_of_its_own_the_bot_lists_the_last_day(self, slack):
        _turn(_at(0, 9), player="Cameron", leader="LEADER_JULIUS_CAESAR")
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")  # Cameron's turn ended on Monday
        _turn(_at(1, 10, 30))  # Randy: Heldi held the turn overnight
        _turn(_at(1, 10, 40), player="Hunter", leader="LEADER_AMANITORE")
        for at, who in ((_at(0, 10), HELDI), (_at(1, 10, 30), RANDY), (_at(1, 10, 40), HUNTER)):
            slack.say(at, f"<@{who}>")
        _turn(_at(1, 10, 50), player="John", leader="LEADER_LIME_THULE_DAVE")
        assert _check(slack, _at(1, 10, 51))
        # Cameron's turn ended on Monday: listed (the last day), but not one of today's turns.
        # Heldi: Monday 10:00 to Tuesday 10:30 is 8h 30m of workday hours, less Monday's grace period.
        assert slack.posts == [
            f"<@{JOHN}> it's your turn (today's turns: 3). Since my last post: Heldi 8h 00m 00s, Randy 10m 00s, Hunter 10m 00s."
        ]

    def test_a_seat_turn_times_does_not_know_does_not_stop_the_ping(self, slack, caplog):
        _turn(_at(0, 10), player="Heldi", leader="LEADER_NOBODY")
        _turn(_at(0, 10, 30))
        assert _check(slack, _at(0, 10, 31))
        assert slack.posts == [f"<@{RANDY}> it's your turn."]  # without today's turns or the list
        assert "could not work out the finished turns" in caplog.text


class TestReminders:
    def test_fifteen_minutes_half_an_hour_then_an_hour(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert not _check(slack, _at(0, 10, 14))
        assert _check(slack, _at(0, 10, 15))
        assert slack.posts[-1].startswith(f"<@{RANDY}> reminder: your turn (today's turns: 0) has been waiting 15m")
        assert not _check(slack, _at(0, 10, 25))
        assert _check(slack, _at(0, 10, 30))
        assert slack.posts[-1].startswith(f"<@{RANDY}> reminder: your turn (today's turns: 0) has been waiting 30m")
        assert not _check(slack, _at(0, 10, 35))
        assert _check(slack, _at(0, 11))
        assert slack.posts[-1].startswith(f"<@{RANDY}> your turn (today's turns: 0) has been waiting 1h")
        assert "any other player can now have it played for you through this app" in slack.posts[-1]
        assert not _check(slack, _at(0, 13))
        assert len(slack.posts) == 4

    def test_the_fifteen_minute_reminder_does_not_count_for_the_half_hour(self, slack):
        # A restart at 10:31 must still send the 30m reminder: the 15m one fell due before it.
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 10, 15))
        turn_announcer._sent.clear()
        assert _check(slack, _at(0, 10, 31))
        assert "waiting 30m" in slack.posts[-1]
        assert len(slack.posts) == 3

    def test_only_the_bots_own_mention_counts_as_a_reminder(self, slack):
        _turn(_at(0, 10))
        slack.say(_at(0, 10), f"<@{RANDY}>")
        assert not _check(slack, _at(0, 10, 1))
        slack.say(_at(0, 10, 32), f"<@{RANDY}> hurry up")
        assert _check(slack, _at(0, 10, 35))
        assert "reminder" in slack.posts[-1]

    def test_a_restart_sends_nothing_twice(self, slack, monkeypatch):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 11))
        monkeypatch.setattr(turn_announcer, "_sent", set())
        assert not _check(slack, _at(0, 11, 5))
        assert len(slack.posts) == 2

    def test_a_turn_found_late_gets_only_the_latest_message(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 12, 30))
        assert len(slack.posts) == 1 and "through this app" in slack.posts[0]

    def test_no_reminder_once_start_turn_is_pressed(self, slack, caplog):
        caplog.set_level("INFO", logger="turn_announcer")
        # Aaron's turn 33: Start Turn pressed just before the hour was up.
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 58))
        assert _check(slack, _at(0, 10, 58))  # "Randy started turn 3."
        calls = slack.history_calls
        assert not _check(slack, _at(0, 11))
        assert not _check(slack, _at(0, 13))
        assert len(slack.posts) == 2
        assert slack.history_calls == calls  # Slack is not even asked
        assert "no 1h message for Randy, who pressed Start Turn at 10:58:00" in caplog.text

    def test_a_turn_taken_after_the_first_reminder_gets_no_more(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 10, 15))
        _taken(_at(0, 10, 20))
        assert not _check(slack, _at(0, 10, 30))
        assert not _check(slack, _at(0, 11))
        assert len(slack.posts) == 2 and "waiting 15m" in slack.posts[-1]

    def test_no_reminder_while_claude_plays_the_turn(self, slack, caplog):
        caplog.set_level("INFO", logger="turn_announcer")
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 20), by="claude")
        assert not _check(slack, _at(0, 10, 30))
        assert not _check(slack, _at(0, 11))
        assert len(slack.posts) == 1
        assert "Claude took the seat at 10:20:00" in caplog.text

    def test_another_turn_taken_does_not_count(self, slack):
        _turn(_at(0, 9), turn=2)
        _taken(_at(0, 9, 5), turn=2)  # Randy's previous turn
        _turn(_at(0, 9, 30), player="Heldi", turn=2, leader="LEADER_GITARJA")
        _taken(_at(0, 9, 35), player="Heldi", turn=2, leader="LEADER_GITARJA")
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 10, 30))
        assert "reminder" in slack.posts[-1]

    def test_the_turn_message_still_goes_out_when_already_taken(self, slack):
        # It carries the list of finished turns; only reminders are dropped.
        _turn(_at(0, 10))
        _taken(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert slack.posts == [f"<@{RANDY}> it's your turn (today's turns: 0).", "Randy started turn 3."]

    def test_hunter_gets_no_fifteen_minute_reminder_but_the_rest(self, slack, caplog):
        caplog.set_level("INFO", logger="turn_announcer")
        _turn(_at(0, 10), player="Hunter", leader="LEADER_AMANITORE")
        assert _check(slack, _at(0, 10, 1))
        assert slack.posts[-1].startswith(f"<@{HUNTER}> it's your turn")
        calls = slack.history_calls
        assert not _check(slack, _at(0, 10, 15))
        assert slack.history_calls == calls  # Slack is not even asked
        assert "no 15m message for Hunter, who opted out of it" in caplog.text
        assert not _check(slack, _at(0, 10, 16))
        assert _check(slack, _at(0, 10, 30))
        assert slack.posts[-1].startswith(f"<@{HUNTER}> reminder: your turn (today's turns: 0) has been waiting 30m")
        assert _check(slack, _at(0, 11))
        assert "through this app" in slack.posts[-1]
        assert len(slack.posts) == 3

    def test_an_opt_out_is_one_players_only(self, slack):
        _turn(_at(0, 10))  # Randy
        assert _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 10, 15))
        assert "waiting 15m" in slack.posts[-1]

    def test_opt_outs_name_real_players_and_messages(self):
        names = {p.name for p in players.PLAYERS}
        stages = {after for after, _ in turn_announcer.STAGES}
        for name, skipped in turn_announcer.OPTED_OUT.items():
            assert name in names, name
            assert skipped <= stages, (name, skipped - stages)

    def test_the_clock_runs_in_workday_hours_only(self, slack):
        _turn(_at(4, 15, 50))  # Friday afternoon; Friday ends at 16:00
        assert _check(slack, _at(4, 15, 51))
        assert not _check(slack, _at(7, 9, 4))  # Monday: 14 min so far
        assert _check(slack, _at(7, 9, 5))
        assert "waiting 15m" in slack.posts[-1]


class TestStarted:
    """When the player presses Start Turn the channel hears of it, without a mention."""

    def test_start_turn_is_announced_once_without_a_mention(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        assert not _check(slack, _at(0, 10, 11))
        _taken(_at(0, 10, 12))
        assert _check(slack, _at(0, 10, 12))
        assert slack.posts[-1] == "Randy started turn 3."
        calls = slack.history_calls
        assert not _check(slack, _at(0, 10, 13))
        assert len(slack.posts) == 2 and slack.history_calls == calls

    def test_a_hand_pinged_turn_is_announced_too(self, slack):
        _turn(_at(0, 10), player="Jake DuRegger", turn=46, leader="LEADER_JFD_STANISLAW")
        slack.say(_at(0, 10), "<@U09E350TA30> your turn")
        assert not _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 5), player="Jake DuRegger", turn=46, leader="LEADER_JFD_STANISLAW")
        assert _check(slack, _at(0, 10, 5))
        assert slack.posts == ["Jake DuRegger started turn 46."]

    def test_not_when_claude_takes_the_seat(self, slack):
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 5), by="claude")
        assert not _check(slack, _at(0, 10, 5))
        assert len(slack.posts) == 1

    def test_a_restart_sends_nothing_twice(self, slack, monkeypatch):
        _turn(_at(0, 10))
        _taken(_at(0, 10, 5))
        assert _check(slack, _at(0, 10, 5))
        monkeypatch.setattr(turn_announcer, "_sent", set())
        assert not _check(slack, _at(0, 10, 6))
        assert slack.posts == [f"<@{RANDY}> it's your turn (today's turns: 0).", "Randy started turn 3."]

    def test_a_press_found_late_is_old_news(self, slack, caplog):
        caplog.set_level("INFO", logger="turn_announcer")
        _turn(_at(0, 10))
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 5))  # the announcer was down from 10:02 to 10:11
        assert not _check(slack, _at(0, 10, 11))
        assert len(slack.posts) == 1
        assert "Randy pressed Start Turn at 10:05:00, too long ago to announce" in caplog.text

    def test_start_turn_posts_do_not_hide_turns_from_the_list(self, slack):
        # The list runs from the bot's last post; were the Start Turn posts
        # counted, Heldi's turn (ended before Randy's press) would be lost.
        _turn(_at(0, 10), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 1))
        _taken(_at(0, 10, 5), player="Heldi", leader="LEADER_GITARJA")
        assert _check(slack, _at(0, 10, 5))
        _turn(_at(0, 10, 30))  # Randy, pinged by hand
        slack.say(_at(0, 10, 30), f"<@{RANDY}>")
        assert not _check(slack, _at(0, 10, 31))
        _taken(_at(0, 10, 35))
        assert _check(slack, _at(0, 10, 35))
        _turn(_at(0, 10, 40), player="Hunter", leader="LEADER_AMANITORE")
        assert _check(slack, _at(0, 10, 41))
        assert slack.posts == [
            f"<@{HELDI}> it's your turn (today's turns: 0).",
            "Heldi started turn 3.",
            "Randy started turn 3.",
            f"<@{HUNTER}> it's your turn (today's turns: 2). Since my last post: "
            "Heldi 30m 00s (play time: 25m 00s), Randy 10m 00s (play time: 5m 00s).",
        ]

    def test_the_pattern_matches_the_message(self):
        assert turn_announcer.STARTED_RE.fullmatch(turn_announcer.STARTED.format(name="Jake DuRegger", turn=46))
        assert not turn_announcer.STARTED_RE.fullmatch(f"<@{RANDY}> it's your turn (today's turns: 3).")


class TestFailures:
    def test_a_slack_error_is_retried_on_the_next_check(self, slack):
        _turn(_at(0, 10))
        slack.fail_history = 1
        assert not _check(slack, _at(0, 10, 1))
        assert _check(slack, _at(0, 10, 6))
        assert len(slack.posts) == 1

    def test_after_a_failure_slack_is_left_alone_for_a_minute(self, slack):
        _turn(_at(0, 10))
        slack.fail_history = 1
        assert not _check(slack, _at(0, 10, 0) + timedelta(seconds=1))
        calls = slack.history_calls
        for s in range(2, 61):  # the checks once a second that follow
            assert not _check(slack, _at(0, 10, 0) + timedelta(seconds=s))
        assert slack.history_calls == calls
        assert _check(slack, _at(0, 10, 1) + timedelta(seconds=1))
        assert len(slack.posts) == 1

    def test_checks_once_a_second_read_the_channel_once_per_message(self, slack):
        _turn(_at(0, 10))
        for s in range(1, 120):
            _check(slack, _at(0, 10, 0) + timedelta(seconds=s))
        assert len(slack.posts) == 1
        assert slack.history_calls <= 2  # the mention check, and the bot's last post for the turn list

    def test_an_empty_turn_log_does_nothing(self, slack):
        assert not _check(slack, _at(0, 10))
        assert slack.history_calls == 0


def _returned(at: datetime, event: str = "returned", by: str = "player", player: str = "Randy", turn: int = 3,
              leader: str = "LEADER_GENGHIS_KHAN") -> None:
    """The returned log row the turn logger writes when a taken turn is back on its turn-change screen, or leaves it."""
    assert turn_logger.log_returns([turn_logger.turn_watch.TurnReturn(at, turn, leader, player, event, by)]) == 1


class TestPendingInput:
    """A taken turn back on its turn-change screen: the end of turn was interrupted and the game waits for input."""

    STILL = f"<@{RANDY}> it's still your turn: the game is back on your Start Turn screen"

    def _interrupted(self, slack) -> datetime:
        """Randy's turn begins at 16:28 (two posts by then), he presses Start Turn at 16:31 and the screen is back at 16:35."""
        _turn(_at(0, 16, 28))
        assert _check(slack, _at(0, 16, 28))
        _taken(_at(0, 16, 31))
        assert _check(slack, _at(0, 16, 31))  # "Randy started turn 3."
        _returned(_at(0, 16, 35))
        return _at(0, 16, 35)

    def test_after_thirty_seconds_the_player_is_told_once(self, slack):
        back = self._interrupted(slack)
        assert not _check(slack, back + timedelta(seconds=29))
        assert _check(slack, back + timedelta(seconds=30))
        assert slack.posts[-1].startswith(self.STILL) and len(slack.posts) == 3
        calls = slack.history_calls
        assert not _check(slack, back + timedelta(seconds=31))
        assert not _check(slack, _at(1, 9, 30))  # nor the next morning: no reminder either, the turn was taken
        assert len(slack.posts) == 3 and slack.history_calls == calls

    def test_it_goes_out_at_any_hour(self, slack):
        _turn(_at(0, 16, 28))
        _taken(_at(0, 19))
        _returned(_at(0, 19, 5))
        _check(slack, _at(0, 19, 5))
        assert _check(slack, _at(0, 19, 6))
        assert slack.posts[-1].startswith(self.STILL)

    def test_not_when_start_turn_was_pressed_again_in_time(self, slack):
        back = self._interrupted(slack)
        _returned(back + timedelta(seconds=20), event="resumed")
        assert not _check(slack, back + timedelta(seconds=40))
        assert len(slack.posts) == 2

    def test_each_time_the_screen_comes_back(self, slack):
        back = self._interrupted(slack)
        assert _check(slack, back + timedelta(seconds=30))
        _returned(back + timedelta(minutes=2), event="resumed")
        _returned(back + timedelta(minutes=3))
        assert not _check(slack, back + timedelta(minutes=3, seconds=10))
        assert _check(slack, back + timedelta(minutes=3, seconds=30))
        assert len(slack.posts) == 4

    def test_not_when_claude_had_taken_the_turn(self, slack):
        _turn(_at(0, 16, 28))
        assert _check(slack, _at(0, 16, 28))
        _taken(_at(0, 16, 31), by="claude")
        _returned(_at(0, 16, 35), by="claude")  # its end_turn takes the seat back by itself
        assert not _check(slack, _at(0, 16, 36))
        assert len(slack.posts) == 1

    def test_not_once_the_game_moved_on(self, slack):
        back = self._interrupted(slack)
        _turn(back + timedelta(seconds=10), player="Hunter", leader="LEADER_AMANITORE")
        assert _check(slack, back + timedelta(seconds=40))
        assert len(slack.posts) == 3 and slack.posts[-1].startswith(f"<@{HUNTER}> it's your turn")

    def test_a_restart_sends_nothing_twice(self, slack, monkeypatch):
        back = self._interrupted(slack)
        assert _check(slack, back + timedelta(seconds=30))
        monkeypatch.setattr(turn_announcer, "_sent", set())  # the announcer restarted
        assert not _check(slack, back + timedelta(seconds=40))  # the Start Turn post is still within STARTED_FRESH_S
        assert not _check(slack, back + timedelta(minutes=5))
        assert len(slack.posts) == 3

    def test_a_player_not_in_players_is_skipped(self, slack):
        _turn(_at(0, 16, 28), player="Player 1")
        _returned(_at(0, 16, 35), player="Player 1")
        assert not _check(slack, _at(0, 16, 36))
        assert slack.posts == []
