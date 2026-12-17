"""Diplomacy tools leave the UI as the game's own Close() does.

On 2026-12-17 propose_trade hid DiplomacyActionView from outside. The leader
scene stayed up with the popup queue off, and the next player's Start Turn
screen (a queued popup) was never drawn. These tests pin the rules that came
out of it: the Lua that closes a session touches no screen, a later bridge
call lets the screen close itself (GameState.restore_diplo_ui), and every
tool that opens or closes a session ends with that call. What the Lua does
is tested in test_diplo_ui_lua.py.
"""

from __future__ import annotations

import asyncio

import pytest

from civ_mcp import lua as lq
from civ_mcp.game_state import GameState
from civ_mcp.lua._helpers import _lua_close_diplo_session


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _ui(open_sessions=0, view=False, scene=False, queue_off=False, did="") -> str:
    b = lambda v: "true" if v else "false"  # noqa: E731
    return f"DIPLO_UI|{open_sessions}|{b(view)}|{b(scene)}|{b(queue_off)}|{did}"


CLEAN = _ui()


class _Conn:
    """Scripted bridge: the restore call gets the next answer of its script, the rest get a rule's."""

    def __init__(self, *restore_answers: str):
        self.restore_answers = list(restore_answers) or [CLEAN]
        self.rules: list[tuple[str, list[str]]] = []
        self.sent: list[str] = []

    def on(self, key: str, lines: list[str]) -> None:
        self.rules.append((key, lines))

    async def execute(self, code, timeout=None):
        self.sent.append(code)
        if 'print("DIPLO_UI|"' in code:
            answer = self.restore_answers.pop(0) if len(self.restore_answers) > 1 else self.restore_answers[0]
            return [answer] if answer else []
        for key, lines in self.rules:
            if key in code:
                return lines
        return []

    @property
    def restores(self) -> list[str]:
        return [c for c in self.sent if 'print("DIPLO_UI|"' in c]


def _gs(conn: _Conn) -> GameState:
    gs = GameState(conn)  # type: ignore[arg-type]
    gs.DIPLO_UI_SETTLE_S = 0
    gs.RESPONSE_SETTLE_S = 0.001
    return gs


def _forced(code: str) -> bool:
    return "SetHide(true)" in code


# --- the Lua builders -------------------------------------------------------


def test_closing_a_session_touches_no_screen():
    close = _lua_close_diplo_session()
    assert "DiplomacyManager.CloseSession(sid)" in close
    for ui_call in ("ShowIngameUI", "HideLeaderScreen", "SetHide", "DiploScene_SceneClosed"):
        assert ui_call not in close


@pytest.mark.parametrize(
    "lua",
    [
        lq.build_diplomacy_respond(3, "EXIT"),
        lq.build_check_diplomacy_session_state(3),
        lq.build_send_diplo_action(3, "DECLARE_FRIENDSHIP"),
        lq.build_respond_to_deal(3, False),
        lq.build_propose_trade(3, [], [{"type": "GOLD", "amount": 400}]),
        lq.build_test_trade(3, [], [{"type": "GOLD", "amount": 400}]),
        lq.build_form_alliance(3, "RESEARCH"),
        lq.build_propose_peace(3),
        lq.build_war_close_session(3),
    ],
    ids=["exit", "session_state", "friendship", "respond_to_deal", "propose_trade", "test_trade", "alliance", "peace", "war_close"],
)
def test_no_session_lua_shows_or_hides_the_diplomacy_ui_itself(lua):
    """A show without the screen's own hide is one BulkHide(false) and one Input.PopContext too many."""
    assert "DiplomacyActionView_ShowIngameUI" not in lua
    assert "HideLeaderScreen" not in lua
    assert '"/InGame/DiplomacyActionView"):SetHide' not in lua


def test_restore_lua_uses_the_games_own_close_and_guards_open_sessions():
    lua = lq.build_restore_diplo_ui()
    assert "if open == 0 then" in lua  # a real encounter keeps its screen
    assert "LuaEvents.NaturalWonderPopup_Shown()" in lua and "LuaEvents.NaturalWonderPopup_Closed()" in lua
    assert "LuaEvents.DiploScene_SceneClosed()" in lua
    assert "UIManager:DisablePopupQueue(false)" in lua
    assert not _forced(lua) and "DiplomacyActionView_ShowIngameUI" not in lua
    assert _forced(lq.build_restore_diplo_ui(force=True))


def test_the_queue_is_never_turned_on_while_a_diplomacy_screen_shows():
    lua = lq.build_restore_diplo_ui(force=True)
    guard = lua.index('if mcpShown("/InGame/DiplomacyActionView") or mcpShown("/InGame/DiplomacyDealView") then return end')
    assert guard < lua.index("LuaEvents.DiploScene_SceneClosed()") < lua.index("UIManager:DisablePopupQueue(false)")


def test_parse_restore_answer():
    ui = lq.parse_restore_diplo_ui(["noise", _ui(view=True, scene=True, queue_off=True, did="close,scene")])
    assert ui == lq.DiploUi(0, True, True, True, ["close", "scene"]) and not ui.clean
    assert lq.parse_restore_diplo_ui([CLEAN]).clean
    assert lq.parse_restore_diplo_ui([CLEAN]).did == []
    assert lq.parse_restore_diplo_ui(["NONE"]) is None and lq.parse_restore_diplo_ui([]) is None


# --- GameState.restore_diplo_ui ---------------------------------------------


def test_looks_again_until_the_screen_is_up_and_stops_once_it_closed_it():
    conn = _Conn(CLEAN, _ui(did="close"), CLEAN)  # not up yet, then up and closed
    ui = _run(_gs(conn).restore_diplo_ui())
    assert ui.did == ["close"] and ui.clean
    assert len(conn.restores) == 2 and not any(_forced(c) for c in conn.restores)


def test_only_the_last_look_may_force():
    conn = _Conn(_ui(view=True, scene=True, queue_off=True, did="close"))  # the screen will not close
    _run(_gs(conn).restore_diplo_ui())
    assert [_forced(c) for c in conn.restores] == [False, False, True]


def test_an_open_session_ends_the_looking_at_once():
    conn = _Conn(_ui(open_sessions=1, view=True, scene=True, queue_off=True))
    ui = _run(_gs(conn).restore_diplo_ui())
    assert ui.open_sessions == 1 and len(conn.restores) == 1 and not _forced(conn.restores[0])


def test_a_silent_or_failing_game_does_not_fail_the_tool():
    conn = _Conn("")
    assert _run(_gs(conn).restore_diplo_ui()) is None and len(conn.restores) == 1

    class _Broken(_Conn):
        async def execute(self, code, timeout=None):
            raise ConnectionError("no reply from the game")

    assert _run(_gs(_Broken()).restore_diplo_ui()) is None


# --- every session tool ends with the restore -------------------------------


def _after(conn: _Conn, key: str) -> bool:
    """A restore came in a bridge call of its own, after the call that held ``key``."""
    idx = [i for i, c in enumerate(conn.sent) if key in c]
    assert idx, f"{key} was never sent"
    assert not any('print("DIPLO_UI|"' in conn.sent[i] for i in idx)  # never in the same chunk
    return any('print("DIPLO_UI|"' in c for c in conn.sent[idx[-1] + 1 :])


def test_propose_trade_lets_the_screen_close_itself():
    conn = _Conn(_ui(did="close"))
    conn.on('RequestSession(me, target, "MAKE_DEAL")', ["OK:REJECTED|Trade rejected with Thule"])
    result = _run(_gs(conn).propose_trade(9, [], [{"type": "GOLD", "amount": 400}]))
    assert result == "REJECTED|Trade rejected with Thule"  # the answer itself is unchanged
    assert _after(conn, 'RequestSession(me, target, "MAKE_DEAL")')
    assert len(conn.restores) == 1 and not _forced(conn.restores[0])
    assert not any("DiplomacyActionView_ShowIngameUI" in c for c in conn.sent)


def test_a_refused_trade_opened_nothing_so_nothing_is_restored():
    conn = _Conn()
    conn.on('RequestSession(me, target, "MAKE_DEAL")', ["ERR:AT_WAR|Cannot trade while at war"])
    assert _run(_gs(conn).propose_trade(9, [], [])).startswith("Error: AT_WAR")
    assert conn.restores == []


def test_test_trade_restores_too():
    conn = _Conn(_ui(did="close"))
    conn.on("DealProposalAction.EQUALIZE", ["CIV|9|Thule", "PROPOSED_ITEMS", "AI_COUNTER", "REJECTED"])
    _run(_gs(conn).test_trade(9, [], [{"type": "GOLD", "amount": 400}]))
    assert _after(conn, "DealProposalAction.EQUALIZE")


def test_respond_to_deal_restores():
    conn = _Conn()
    conn.on("DealProposalAction.REJECTED", ["OK:DEAL_REJECTED|Thule"])
    assert _run(_gs(conn).respond_to_deal(9, False)) == "DEAL_REJECTED|Thule"
    assert _after(conn, "DealProposalAction.REJECTED")


def test_form_alliance_restores():
    conn = _Conn(_ui(did="close"))
    conn.on("DealAgreementTypes.ALLIANCE", ["OK:REJECTED|Thule rejected the RESEARCH alliance proposal"])
    _run(_gs(conn).form_alliance(9, "research"))
    assert _after(conn, "DealAgreementTypes.ALLIANCE")


def test_propose_peace_restores():
    conn = _Conn(_ui(did="close"))
    conn.on('"MAKE_PEACE"', ["OK:PROPOSED|Thule"])
    conn.on("AT_PEACE", ["AT_WAR"])
    assert _run(_gs(conn).propose_peace(9)).startswith("REJECTED|")
    assert _after(conn, '"MAKE_PEACE"')


def test_a_diplomatic_action_restores_and_a_refused_one_does_not():
    conn = _Conn(_ui(did="close"))
    conn.on('RequestSession(me, target, "DECLARE_FRIEND")', ["OK:ACCEPTED|Thule accepted your friendship declaration"])
    _run(_gs(conn).send_diplomatic_action(9, "DECLARE_FRIENDSHIP"))
    assert _after(conn, 'RequestSession(me, target, "DECLARE_FRIEND")')

    conn = _Conn()
    conn.on('RequestSession(me, target, "DECLARE_FRIEND")', ["ERR:INVALID|unknown"])
    _run(_gs(conn).send_diplomatic_action(9, "DECLARE_FRIENDSHIP"))
    assert conn.restores == []


def test_leaving_a_session_restores():
    conn = _Conn()
    conn.on('print("SESSION_OPEN|"', ["SESSION_OPEN|1"])
    conn.on('if "EXIT" == "EXIT"', ["OK:SESSION_CLOSED"])
    assert _run(_gs(conn).diplomacy_respond(3, "EXIT")) == "OK:RESPONDED|EXIT|SESSION_CLOSED"
    assert _after(conn, 'if "EXIT" == "EXIT"')


def test_war_cleanup_closes_the_session_then_lets_the_screen_close_itself(monkeypatch):
    conn = _Conn(_ui(did="close"))
    gs = _gs(conn)

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("civ_mcp.game_state.asyncio.sleep", no_wait)
    _run(gs._cleanup_war_diplomacy(9))
    assert _after(conn, "OK:SESSION_CLOSED")
    assert not any("NaturalWonderPopup_Shown" in c for c in conn.sent if 'print("DIPLO_UI|"' not in c)


def test_dismiss_popup_first_closes_what_a_finished_session_left():
    conn = _Conn(_ui(did="close"))
    conn.on("DISMISSED|", [])
    assert _run(_gs(conn).dismiss_popup()) == "No popups to dismiss."
    assert 'print("DIPLO_UI|"' in conn.sent[0] and _forced(conn.sent[0])  # one look, so it may force
    assert len(conn.restores) == 1
