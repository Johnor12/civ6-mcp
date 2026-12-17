"""Tests for the hotseat flow helpers (parsing and control logic, no game)."""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp import hotseat
from civ_mcp.bridge import CONTEXT_FRONTEND, CONTEXT_INGAME


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _FakeBridge:
    """Answers execute_in_context from a script of (substring -> lines)."""

    def __init__(self, where="ingame"):
        self._where = where
        self.replies: list[tuple[str, list[str]]] = []
        self.sent: list[tuple[str | None, str]] = []

    async def where(self, timeout=2.0):
        return self._where

    async def execute_in_context(self, context, code, timeout=None):
        self.sent.append((context, code))
        for key, lines in self.replies:
            if key in code:
                return lines() if callable(lines) else lines
        return []

    async def execute(self, code, timeout=None):
        return await self.execute_in_context(CONTEXT_INGAME, code, timeout)


def _hs_line(
    turn=63,
    slot=2,
    leader="LEADER_POUNDMAKER",
    name="Ray",
    active=True,
    hotseat=True,
    anymp=True,
    pc_visible=True,
    controls=True,
    paused=True,
    pw=False,
    queue_off=None,
    diplomacy=False,
):
    """The status line; without queue_off, the eleven-field line from before 2026-12-17."""
    b = lambda v: "true" if v else "false"  # noqa: E731
    line = (
        f"HS|{turn}|{slot}|{leader}|{name}|{b(active)}|{b(hotseat)}|{b(anymp)}|"
        f"{b(pc_visible)}|{b(controls)}|{b(paused)}|{b(pw)}"
    )
    return line if queue_off is None else f"{line}|{b(queue_off)}|{b(diplomacy)}"


class TestParsing:
    def test_normalize_leader(self):
        assert hotseat.normalize_leader("Poundmaker") == "LEADER_POUNDMAKER"
        assert hotseat.normalize_leader("LEADER_POUNDMAKER") == "LEADER_POUNDMAKER"
        assert hotseat.normalize_leader(" mansa musa ") == "LEADER_MANSA_MUSA"
        assert hotseat.normalize_leader("basil") == "LEADER_BASIL"

    def test_ingame_status_parse(self):
        conn = _FakeBridge()
        conn.replies.append(("HS|", [_hs_line()]))
        st = _run(hotseat.ingame_status(conn))
        assert st.screen == "ingame" and st.turn == 63 and st.local_player == 2
        assert st.leader == "LEADER_POUNDMAKER" and st.player_name == "Ray"
        assert st.turn_active and st.is_hotseat and st.turn_controls_visible
        assert st.paused and not st.has_password
        assert st.leader_display == "Poundmaker"
        text = st.describe()
        assert "hotseat" in text and "Ray" in text and "Save Game / Start Turn" in text

    def test_ingame_status_no_answer(self):
        conn = _FakeBridge()
        st = _run(hotseat.ingame_status(conn))
        assert st.screen == "none"
        assert "did not answer" in st.describe()

    def test_frontend_status(self):
        conn = _FakeBridge(where="frontend")
        conn.replies.append(("FE|", ["FE|true|true"]))
        st = _run(hotseat.status(conn))
        assert st.screen == "frontend" and st.in_session and st.is_hotseat
        assert "staging room" in st.describe()

    def test_lua_str_quotes(self):
        assert hotseat._lua_str('a"b\\c') == '"a\\"b\\\\c"'
        assert "POUNDMAKER 63 150 AD" in hotseat._load_lua("POUNDMAKER 63 150 AD")


class TestWhoseTurn:
    def test_turn_active_or_turn_change_screen(self):
        conn = _FakeBridge()
        conn.replies.append(("HS|", [_hs_line(controls=False)]))
        assert _run(hotseat.whose_turn(conn)).player_name == "Ray"
        conn.replies[0] = ("HS|", [_hs_line(active=False, controls=True)])
        assert _run(hotseat.whose_turn(conn)).leader == "LEADER_POUNDMAKER"

    def test_no_turn_up(self):
        conn = _FakeBridge()
        conn.replies.append(("HS|", [_hs_line(active=False, controls=False)]))  # between players
        assert _run(hotseat.whose_turn(conn)) is None
        conn.replies[0] = ("HS|", [_hs_line(hotseat=False)])
        assert _run(hotseat.whose_turn(conn)) is None
        assert _run(hotseat.whose_turn(_FakeBridge(where="frontend"))) is None
        assert _run(hotseat.whose_turn(_FakeBridge(where=None))) is None

    def test_no_game_does_not_raise(self, monkeypatch):
        async def refuse(self):
            raise ConnectionError("Is Civ 6 running?")

        monkeypatch.setattr(hotseat.BridgeConnection, "connect", refuse)
        assert _run(hotseat.whose_turn()) is None


class TestUndrawnTurnScreen:
    """A popup queue left off by a diplomacy screen: the turn-change screen is up for Lua, not on the monitor."""

    def _status(self, **kw):
        conn = _FakeBridge()
        conn.replies.append(("HS|", [_hs_line(**kw)]))
        return _run(hotseat.ingame_status(conn))

    def test_status_lua_asks_for_the_queue_and_appends_it_last(self):
        lua = hotseat._INGAME_STATUS_LUA
        assert "UIManager:IsPopupQueueDisabled()" in lua
        # Appended after the password field: readers of the first eleven fields are untouched.
        assert lua.index("tostring(pw ~= nil and pw ~= '')") < lua.index("tostring(okq and qoff == true)")

    def test_the_old_line_still_parses(self):
        st = self._status()
        assert st.turn_controls_visible and not st.popup_queue_disabled and not st.turn_screen_undrawn
        assert "is showing" in st.describe() and "NOT DRAWN" not in st.describe()

    def test_queue_off_under_the_turn_change_screen_is_reported(self):
        st = self._status(queue_off=True)
        assert st.turn_controls_visible and st.popup_queue_disabled and st.turn_screen_undrawn
        text = st.describe()
        assert "NOT DRAWN" in text and "PLEASE WAIT" in text and "Enter" in text
        assert "is showing." not in text  # it must not also claim the screen is showing

    def test_queue_on_is_the_normal_screen(self):
        st = self._status(queue_off=False)
        assert not st.turn_screen_undrawn and "is showing" in st.describe()

    def test_an_open_diplomacy_screen_is_why_the_queue_is_off(self):
        st = self._status(pc_visible=False, controls=False, paused=False, queue_off=True, diplomacy=True)
        assert st.popup_queue_disabled and st.diplomacy_visible and not st.turn_screen_undrawn
        assert "popup queue" not in st.describe()

    def test_queue_off_mid_turn_with_no_diplomacy_screen_is_reported_too(self):
        st = self._status(pc_visible=False, controls=False, paused=False, queue_off=True)
        assert not st.turn_screen_undrawn
        assert "popup queue is disabled" in st.describe() and "dismiss_popup" in st.describe()

    def test_whose_turn_still_names_the_player_of_an_undrawn_screen(self):
        conn = _FakeBridge()
        conn.replies.append(("HS|", [_hs_line(queue_off=True)]))
        st = _run(hotseat.whose_turn(conn))
        assert st is not None and st.leader == "LEADER_POUNDMAKER" and st.turn_screen_undrawn

    def test_reopen_popup_queue_reports_the_outcome(self):
        conn = _FakeBridge()
        conn.replies.append(("PQ|", ["PQ|true|false|scene"]))
        assert _run(hotseat.reopen_popup_queue(conn)) is True
        ((context, code),) = conn.sent
        assert context == CONTEXT_INGAME
        assert "LuaEvents.DiploScene_SceneClosed()" in code and "UIManager:DisablePopupQueue(false)" in code
        conn.replies[0] = ("PQ|", ["PQ|true|true|"])  # a diplomacy screen is showing: left alone
        assert _run(hotseat.reopen_popup_queue(conn)) is False
        conn.replies[0] = ("PQ|", ["PQ|false|false|"])
        assert _run(hotseat.reopen_popup_queue(conn)) is True
        conn.replies[0] = ("PQ|", [])
        assert _run(hotseat.reopen_popup_queue(conn)) is None

    def test_reopen_popup_queue_never_raises(self):
        class _Dead(_FakeBridge):
            async def execute_in_context(self, context, code, timeout=None):
                raise ConnectionError("no reply from the game")

        assert _run(hotseat.reopen_popup_queue(_Dead())) is None


class TestAcceptTurn:
    def test_accept_turn_dismisses_and_reports(self):
        conn = _FakeBridge()
        conn.replies.append(("ACCEPTED", ["ACCEPTED"]))
        conn.replies.append(
            ("HS|", [_hs_line(pc_visible=False, controls=False, paused=False)])
        )
        st = _run(hotseat.accept_turn(conn))
        assert st.turn_active and not st.player_change_visible and not st.paused
        assert any("PlayerChange_Close" in code for _, code in conn.sent)


class TestEndTurn:
    def test_waits_for_next_player_screen(self):
        conn = _FakeBridge()
        calls = {"n": 0}

        def status_lines():
            calls["n"] += 1
            if calls["n"] < 3:
                return [_hs_line()]  # still Poundmaker
            return [_hs_line(slot=3, leader="LEADER_BARBAROSSA", name="Aidan")]

        conn.replies.append(("SENT|", ["SENT|2"]))
        conn.replies.append(("HS|", status_lines))
        st = _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=20))
        assert st.leader == "LEADER_BARBAROSSA" and st.player_name == "Aidan"
        assert any("ACTION_ENDTURN" in code for _, code in conn.sent)

    def test_turn_advance_counts_as_change(self):
        conn = _FakeBridge()
        conn.replies.append(("SENT|", ["SENT|2"]))
        conn.replies.append(("HS|", [_hs_line(turn=64)]))
        st = _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=20))
        assert st.turn == 64

    def test_reports_engine_blocker(self, monkeypatch):
        monkeypatch.setattr(hotseat, "BLOCKER_CHECK_AFTER", 1.0)
        conn = _FakeBridge()
        conn.replies.append(("SENT|", ["SENT|2"]))
        # Mid-turn: the turn-change screen is down and the seat never moves.
        conn.replies.append(("HS|", [_hs_line(pc_visible=False, controls=False, paused=False)]))
        conn.replies.append(("BLOCK|", ["BLOCK|ENDTURN_BLOCKING_TYPE_PRODUCTION"]))
        with pytest.raises(RuntimeError, match="PRODUCTION"):
            _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=6))

    def test_no_endturn_blocking_is_not_a_blocker(self, monkeypatch):
        """NO_ENDTURN_BLOCKING is the engine's 'nothing blocks' value: press
        End Turn again, then give up with a popup hint, never 'blocker NO_...'."""
        monkeypatch.setattr(hotseat, "BLOCKER_CHECK_AFTER", 1.0)
        monkeypatch.setattr(hotseat, "GIVE_UP_AFTER", 2.5)
        conn = _FakeBridge()
        conn.replies.append(("SENT|", ["SENT|2"]))
        conn.replies.append(("HS|", [_hs_line(pc_visible=False, controls=False, paused=False)]))
        conn.replies.append(("BLOCK|", ["BLOCK|NO_ENDTURN_BLOCKING"]))
        with pytest.raises(RuntimeError, match="reports no blocker") as ei:
            _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=8))
        assert "NO_ENDTURN_BLOCKING" not in str(ei.value)
        assert sum("ACTION_ENDTURN" in code for _, code in conn.sent) == 2

    def test_same_player_screen_returning_is_an_interruption(self):
        """An automated scout found a natural wonder while the turn ended:
        the engine handed the turn straight back and re-showed Start Turn."""
        conn = _FakeBridge()
        calls = {"n": 0}

        def status_lines():
            calls["n"] += 1
            if calls["n"] == 1:  # the pre-check: mid-turn, screen down
                return [_hs_line(pc_visible=False, controls=False, paused=False)]
            if calls["n"] == 2:  # turn ended, 'please wait'
                return [_hs_line(active=False, controls=False, paused=False)]
            if calls["n"] == 3:  # active again, controls not built yet
                return [_hs_line(controls=False, paused=False)]
            return [_hs_line()]  # Start Turn screen for the same player

        conn.replies.append(("SENT|", ["SENT|2"]))
        conn.replies.append(("HS|", status_lines))
        with pytest.raises(hotseat.TurnInterrupted) as ei:
            _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=20))
        assert ei.value.status.leader == "LEADER_POUNDMAKER"
        assert not any("BLOCK|" in code for _, code in conn.sent)

    def test_accepts_a_visible_screen_before_pressing_end_turn(self):
        conn = _FakeBridge()
        calls = {"n": 0}

        def status_lines():
            calls["n"] += 1
            if calls["n"] <= 2:  # pre-check and accept_turn's report: screen up
                return [_hs_line()]
            return [_hs_line(slot=3, leader="LEADER_BARBAROSSA", name="Aidan")]

        conn.replies.append(("SENT|", ["SENT|2"]))
        conn.replies.append(("ACCEPTED", ["ACCEPTED"]))
        conn.replies.append(("HS|", status_lines))
        st = _run(hotseat.end_turn_and_wait(conn, 2, 63, timeout=20))
        assert st.leader == "LEADER_BARBAROSSA"
        codes = [code for _, code in conn.sent]
        accept = next(i for i, c in enumerate(codes) if "PlayerChange_Close" in c)
        end = next(i for i, c in enumerate(codes) if "ACTION_ENDTURN" in c)
        assert accept < end

    def test_save_name_and_save(self):
        conn = _FakeBridge()
        conn.replies.append(("NAME|", ["NAME|BARBAROSSA 63 150 AD"]))
        conn.replies.append(("SAVED|", ["SAVED|3"]))
        assert _run(hotseat.default_save_name(conn)) == "BARBAROSSA 63 150 AD"
        assert _run(hotseat.suggest_save_name(conn)) == "BARBAROSSA 63 150 AD MCP"
        assert hotseat.tagged_save_name("", "MCP").startswith("HOTSEAT MCP ")
        assert _run(hotseat.save_hotseat(conn, "X 1 Y MCP")) == "X 1 Y MCP"
        code = conn.sent[-1][1]
        assert 'gf.Name = "X 1 Y MCP"' in code
        assert "GetGameConfigurationSaveType" in code  # lands in Saves/Hotseat

    def test_save_failure_raises(self):
        conn = _FakeBridge()
        with pytest.raises(RuntimeError):
            _run(hotseat.save_hotseat(conn, "X"))


class TestLoadFlow:
    def test_not_found_lists_saves(self):
        conn = _FakeBridge(where="frontend")
        conn.replies.append(("FE|", ["FE|false|false"]))
        conn.replies.append(("QUERY_SENT", ["QUERY_SENT"]))
        conn.replies.append(("LOAD|", ["LOAD|true|NOT_FOUND|A 1 B; C 2 D"]))
        with pytest.raises(RuntimeError, match="not found.*A 1 B"):
            _run(hotseat.load_hotseat_save(conn, "NOPE"))
        # The load went to the front-end context and set hotseat defaults first.
        ctxs = [c for c, _ in conn.sent]
        assert CONTEXT_FRONTEND in ctxs and CONTEXT_INGAME not in ctxs
        assert any(
            "SetToDefaults(GameModeTypes.HOTSEAT)" in code for _, code in conn.sent
        )

    def test_silent_game_is_connection_error(self):
        conn = _FakeBridge(where=None)
        with pytest.raises(ConnectionError):
            _run(hotseat.load_hotseat_save(conn, "X"))


class TestStandinLine:
    def test_mark_standin_prints_a_standin_turn_line(self):
        conn = _FakeBridge()
        _run(hotseat.mark_standin(conn))
        ((context, code),) = conn.sent
        assert context == CONTEXT_INGAME
        assert 'print("MCPB|0|T|"' in code and '"standin"' in code and "os.time()" in code

    def _begin(self, monkeypatch, st, mark_fails=False):
        """Run begin_standin_turn against fakes; the order in which the game was touched."""
        from types import SimpleNamespace

        from civ_mcp import server

        calls = []

        async def status(conn):
            return st

        async def mark(conn):
            calls.append("mark")
            if mark_fails:
                raise ConnectionError("bridge busy")

        async def accept(conn):
            calls.append("accept")
            return st

        async def reopen(conn):
            calls.append("reopen")
            return True

        async def briefing(s):
            return "BRIEFING"

        monkeypatch.setattr(server._hotseat, "status", status)
        monkeypatch.setattr(server._hotseat, "mark_standin", mark)
        monkeypatch.setattr(server._hotseat, "accept_turn", accept)
        monkeypatch.setattr(server._hotseat, "reopen_popup_queue", reopen)
        monkeypatch.setattr(server._standin, "load_config", lambda: None)
        monkeypatch.setattr(server._standin, "save_config", lambda cfg: None)
        monkeypatch.setattr(server, "_turn_briefing", briefing)
        session = SimpleNamespace(conn=_FakeBridge(), guard=SimpleNamespace(invalidate=lambda: None))
        ctx = SimpleNamespace(request_context=SimpleNamespace(lifespan_context=session))
        text = _run(server.begin_standin_turn(ctx, "Poundmaker"))
        return calls, text

    def test_begin_standin_turn_marks_the_seat_before_pressing_start_turn(self, monkeypatch):
        st = hotseat.HotseatStatus(
            screen="ingame", turn=63, local_player=2, leader="LEADER_POUNDMAKER", player_name="Ray",
            turn_active=True, is_hotseat=True, player_change_visible=True, turn_controls_visible=True,
        )
        calls, text = self._begin(monkeypatch, st)
        assert calls == ["mark", "accept"] and "Stand-in armed" in text
        st.player_change_visible = False  # the player had pressed Start Turn already
        calls, _ = self._begin(monkeypatch, st)
        assert calls == ["mark"]

    def test_begin_standin_turn_repairs_an_undrawn_turn_change_screen_first(self, monkeypatch):
        st = hotseat.HotseatStatus(
            screen="ingame", turn=63, local_player=2, leader="LEADER_POUNDMAKER", player_name="Ray",
            turn_active=True, is_hotseat=True, player_change_visible=True, turn_controls_visible=True,
            popup_queue_disabled=True,
        )
        calls, text = self._begin(monkeypatch, st)
        assert calls == ["mark", "reopen", "accept"] and "Stand-in armed" in text

    def test_a_failed_mark_does_not_stop_the_stand_in(self, monkeypatch):
        st = hotseat.HotseatStatus(
            screen="ingame", turn=63, local_player=2, leader="LEADER_POUNDMAKER", player_name="Ray",
            turn_active=True, is_hotseat=True, player_change_visible=True, turn_controls_visible=True,
        )
        calls, text = self._begin(monkeypatch, st, mark_fails=True)
        assert calls == ["mark", "accept"] and "Stand-in armed" in text
