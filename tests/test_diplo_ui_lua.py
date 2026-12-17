"""The diplomacy-UI Lua, run for real (Lua 5.1) against a model of the game's own UI code.

Needs the ``lupa`` package, which is not a project dependency: without it
these tests are skipped. Run them with::

    uv run --no-sync --with lupa pytest tests/test_diplo_ui_lua.py

The model below is a transcription of the parts of the base game's Lua that
decide who hides what (build 1.0.12.68): LeaderScene.lua (InitializeView
turns the popup queue off, UninitializeView on DiploScene_SceneClosed turns
it on), DiplomacyActionView.lua (InitializeView / UninitializeView / Close /
OnShow / OnForceClose / OnDiplomacySessionClosed) and InGame.lua (BulkHide
and the input context pushed and popped with it). It is not the game: what
it proves is that our Lua compiles and does what we meant against that
reading of the source.
"""

from __future__ import annotations

import pytest

lupa = pytest.importorskip("lupa")
from lupa import lua51  # noqa: E402

from civ_mcp import hotseat  # noqa: E402
from civ_mcp import lua as lq  # noqa: E402
from civ_mcp.lua._helpers import _lua_close_diplo_session  # noqa: E402

ME, OTHER = 7, 9

MODEL = r"""
FAKE = {
    out = {},
    queueOff = false,          -- UIManager's popup queue
    bulk = 0, bulkUnderflow = 0, -- InGame.lua m_bulkHideTracker, and shows past zero
    input = 0, inputUnderflow = 0, -- contexts pushed on top of World, and pops past it
    sessions = {},             -- other player -> session id
    davObeys = true,           -- false: the screen ignores the request to close
    closes = 0,                -- times DiplomacyActionView ran its own Close()
    eventHeld = false,         -- m_eventID = UI.ReferenceCurrentEvent()
    sceneClosedFired = 0,
}
print = function(s) FAKE.out[#FAKE.out + 1] = tostring(s) end

local function control(hidden)
    local c = { hidden = hidden }
    function c:IsHidden() return self.hidden end
    function c:SetHide(v) self.hidden = v end
    return c
end
local DAV, DDV, SCENE, PC = control(true), control(true), control(true), control(true)
local PA = control(true)
DAV.init, SCENE.init = false, false
FAKE.dav, FAKE.ddv, FAKE.scene, FAKE.pc, FAKE.pa = DAV, DDV, SCENE, PC, PA
local controls = {
    ["/InGame/DiplomacyActionView"] = DAV, ["/InGame/DiplomacyDealView"] = DDV,
    ["/InGame/LeaderScene"] = SCENE, ["/InGame/PlayerChange"] = PC,
    ["/InGame/PlayerChange/PopupAlphaIn"] = PA,
}
ContextPtr = {}
function ContextPtr:LookUpControl(path) return controls[path] end

UIManager = {}
function UIManager:IsPopupQueueDisabled() return FAKE.queueOff end
function UIManager:DisablePopupQueue(v) FAKE.queueOff = v end

Game = { GetLocalPlayer = function() return 7 end, GetCurrentGameTurn = function() return 85 end }
GameConfiguration = {
    IsHotseat = function() return true end, IsAnyMultiplayer = function() return true end,
    IsPaused = function() return true end,
}
local pcfg = {}
function pcfg:GetPlayerName() return "Randy" end
function pcfg:GetLeaderTypeName() return "LEADER_GENGHIS_KHAN" end
function pcfg:GetHotseatPassword() return "" end
PlayerConfigurations = setmetatable({}, { __index = function() return pcfg end })
local pl = {}
function pl:IsTurnActive() return true end
Players = setmetatable({}, { __index = function() return pl end })

DiplomacyManager = {}
function DiplomacyManager.FindOpenSessionID(a, b) return FAKE.sessions[b] or -1 end
function DiplomacyManager.AddResponse(sid, who, what) end
function DiplomacyManager.CloseSession(sid)
    for k, v in pairs(FAKE.sessions) do if v == sid then FAKE.sessions[k] = nil end end
end
Events = { HideLeaderScreen = function() end }

-- InGame.lua
local function BulkHide(isHide)
    FAKE.bulk = FAKE.bulk + (isHide and 1 or -1)
    if FAKE.bulk < 0 then FAKE.bulkUnderflow = FAKE.bulkUnderflow + 1; FAKE.bulk = 0 end
end
local handlers = {}
function handlers.DiplomacyActionView_HideIngameUI() BulkHide(true); FAKE.input = FAKE.input + 1 end
function handlers.DiplomacyActionView_ShowIngameUI()
    BulkHide(false)
    FAKE.input = FAKE.input - 1
    if FAKE.input < 0 then FAKE.inputUnderflow = FAKE.inputUnderflow + 1; FAKE.input = 0 end
end

-- LeaderScene.lua
local function SceneOpened()
    if SCENE.hidden then
        SCENE.hidden = false
        if not SCENE.init then SCENE.init = true; FAKE.queueOff = true end
    end
end
function handlers.DiploScene_SceneClosed()
    FAKE.sceneClosedFired = FAKE.sceneClosedFired + 1
    if SCENE.init then SCENE.hidden = true; SCENE.init = false; FAKE.queueOff = false end
end

-- DiplomacyActionView.lua
local function DavClose()
    FAKE.closes = FAKE.closes + 1
    local clean = false
    if DAV.init then               -- UninitializeView
        DAV.hidden = true; DAV.init = false; FAKE.eventHeld = false; clean = true
    end
    handlers.DiploScene_SceneClosed()
    if clean then handlers.DiplomacyActionView_ShowIngameUI() end
end
function FAKE.openDiplomacy()      -- OnDiplomacyStatement: InitializeView, then the context shows
    if not DAV.init then
        DAV.init = true; FAKE.eventHeld = true
        handlers.DiplomacyActionView_HideIngameUI()
    end
    DAV.hidden = false
    SceneOpened()                  -- OnShow
end
function FAKE.sessionClosedEvent(otherInitiated)   -- OnDiplomacySessionClosed
    if not DAV.init then return end
    DDV.hidden = true              -- DiploPopup_HideDeal
    if otherInitiated then DavClose() end   -- else: back to the overview, still showing
end
function FAKE.localPlayerTurnEnd() -- OnLocalPlayerTurnEnd -> OnForceClose
    if not DAV.hidden then DavClose() end
end
function handlers.NaturalWonderPopup_Shown()
    BulkHide(true)                                           -- InGame.lua
    if not DAV.hidden and FAKE.davObeys then DavClose() end  -- OnBlockingPopupShown -> OnForceClose
end
function handlers.NaturalWonderPopup_Closed() BulkHide(false) end
function handlers.DiploPopup_HideDeal() DDV.hidden = true end

LuaEvents = setmetatable({}, { __index = function(_, k) return handlers[k] or function() end end })
"""


class Game:
    """A Lua 5.1 state holding the model, to run our Lua chunks in."""

    def __init__(self) -> None:
        self.rt = lua51.LuaRuntime()
        self.rt.execute(MODEL)
        self.fake = self.rt.globals().FAKE

    def lua(self, code: str) -> list[str]:
        """Run one bridge command; what it printed, up to the sentinel."""
        self.rt.execute("FAKE.out = {}")
        self.rt.execute(code)
        out = list(self.rt.globals().FAKE.out.values())
        assert out and out[-1] == lq.SENTINEL, out
        return out[:-1]

    def call(self, name: str, *args) -> None:
        self.fake[name](*args)

    def restore(self, force: bool = False) -> lq.DiploUi:
        ui = lq.parse_restore_diplo_ui(self.lua(lq.build_restore_diplo_ui(force=force)))
        assert ui is not None
        return ui

    def assert_as_the_game_leaves_it(self) -> None:
        f = self.fake
        assert f.dav.hidden and f.scene.hidden and not f.queueOff
        assert f.bulk == 0 and f.input == 0  # the HUD is back and the input context is World again
        assert not f.eventHeld  # the engine event the screen referenced was released


def _outgoing_session_then_close(g: Game) -> None:
    """propose_trade's first bridge call, then the game's delayed reaction to it.

    The session is requested and closed inside one Lua chunk; the diplomacy
    screen opens afterwards, and the close only sends it to its overview.
    """
    g.fake.sessions[OTHER] = 55
    g.lua(f'local me, target, sid = {ME}, {OTHER}\n{_lua_close_diplo_session()}\nprint("{lq.SENTINEL}")')
    assert g.fake.sessions[OTHER] is None
    g.call("openDiplomacy")
    g.call("sessionClosedEvent", False)


def test_the_close_helper_ends_the_session_and_leaves_the_ui_alone():
    g = Game()
    _outgoing_session_then_close(g)
    f = g.fake
    assert f.bulkUnderflow == 0 and f.inputUnderflow == 0  # no show (or input pop) without a hide
    # The state the game is in before the restore: screen up, queue off.
    assert not f.dav.hidden and not f.scene.hidden and f.queueOff and f.bulk == 1 and f.eventHeld


def test_restore_makes_the_screen_close_itself():
    g = Game()
    _outgoing_session_then_close(g)
    ui = g.restore()
    assert ui.did == ["close"] and ui.clean and ui.open_sessions == 0
    assert g.fake.closes == 1  # its own Close(), not a hide from outside
    g.assert_as_the_game_leaves_it()
    assert g.fake.bulkUnderflow == 0 and g.fake.inputUnderflow == 0


def test_restore_before_the_screen_opens_does_nothing_and_a_later_one_closes_it():
    g = Game()
    g.fake.sessions[OTHER] = 55
    g.lua(f'local me, target, sid = {ME}, {OTHER}\n{_lua_close_diplo_session()}\nprint("{lq.SENTINEL}")')
    early = g.restore()
    assert early.did == [] and early.clean
    assert g.fake.bulkUnderflow == 0 and g.fake.sceneClosedFired == 0
    g.call("openDiplomacy")
    g.call("sessionClosedEvent", False)
    assert g.restore().did == ["close"]
    g.assert_as_the_game_leaves_it()


def test_a_screen_with_a_session_still_open_is_left_alone():
    g = Game()
    g.fake.sessions[OTHER] = 55
    g.call("openDiplomacy")
    ui = g.restore(force=True)
    assert ui.open_sessions == 1 and ui.did == []
    assert ui.view_showing and ui.queue_disabled  # the queue is off on purpose
    assert g.fake.closes == 0 and not g.fake.dav.hidden


def test_a_deal_screen_left_up_is_hidden_with_the_games_own_event():
    g = Game()
    g.call("openDiplomacy")
    g.fake.ddv.hidden = False
    ui = g.restore()
    assert ui.did == ["deal", "close"] and ui.clean and g.fake.ddv.hidden
    g.assert_as_the_game_leaves_it()


def test_a_screen_that_will_not_close_is_hidden_only_when_forced():
    g = Game()
    _outgoing_session_then_close(g)
    g.fake.davObeys = False
    ui = g.restore()
    assert ui.did == ["close"] and ui.view_showing and ui.queue_disabled  # not clean: look again
    assert g.fake.bulk == 1  # the fake popup's bulk hide was taken back
    ui = g.restore(force=True)
    assert ui.did == ["close", "forced", "scene"] and ui.clean
    f = g.fake
    assert f.dav.hidden and f.scene.hidden and not f.queueOff and f.bulk == 0
    assert f.eventHeld  # what the forced way cannot do: the screen never ran its Close()


def test_the_2026_12_17_state_is_repaired():
    """What propose_trade used to leave: the screen hidden from outside, leader scene up, queue off."""
    g = Game()
    _outgoing_session_then_close(g)
    g.fake.dav.hidden = True  # the old SetHide(true)
    g.lua('LuaEvents.DiplomacyActionView_ShowIngameUI() print("' + lq.SENTINEL + '")')
    assert g.fake.queueOff and not g.fake.scene.hidden
    g.call("localPlayerTurnEnd")  # hidden, so the game's own close at the end of the turn is skipped
    assert g.fake.queueOff and g.fake.closes == 0
    ui = g.restore()
    assert ui.did == ["scene"] and ui.clean
    assert not g.fake.queueOff and g.fake.scene.hidden


def test_a_queue_left_off_with_the_scene_already_hidden_is_turned_on():
    g = Game()
    g.fake.queueOff = True
    ui = g.restore()
    assert ui.did == ["scene", "queue"] and ui.clean and not g.fake.queueOff


def test_restore_on_a_clean_ui_touches_nothing():
    g = Game()
    ui = g.restore(force=True)
    assert ui.did == [] and ui.clean
    f = g.fake
    assert f.sceneClosedFired == 0 and f.bulkUnderflow == 0 and f.inputUnderflow == 0


def test_an_incoming_session_closed_by_the_game_needs_nothing_from_us():
    """respond_to_deal: the other player opened it, so the screen closes itself when the session ends."""
    g = Game()
    g.fake.sessions[OTHER] = 55
    g.call("openDiplomacy")
    g.fake.ddv.hidden = False
    g.lua(f'local me, target, sid = {ME}, {OTHER}\n{_lua_close_diplo_session()}\nprint("{lq.SENTINEL}")')
    g.call("sessionClosedEvent", True)
    assert g.restore().did == []
    g.assert_as_the_game_leaves_it()
    assert g.fake.bulkUnderflow == 0 and g.fake.inputUnderflow == 0


# --- the turn-change screen -------------------------------------------------


def _status(g: Game) -> hotseat.HotseatStatus:
    line = next(l for l in g.lua(hotseat._INGAME_STATUS_LUA) if l.startswith("HS|"))

    class _Conn:
        async def execute_in_context(self, context, code, timeout=None):
            return [line]

    import asyncio

    return asyncio.new_event_loop().run_until_complete(hotseat.ingame_status(_Conn()))


def _reopen(g: Game) -> list[str]:
    return next(l for l in g.lua(hotseat._REOPEN_POPUP_QUEUE_LUA) if l.startswith("PQ|")).split("|")


def test_status_tells_an_undrawn_turn_change_screen_from_a_drawn_one():
    g = Game()
    g.fake.pc.hidden, g.fake.pa.hidden = False, False
    st = _status(g)
    assert st.turn_controls_visible and not st.popup_queue_disabled and not st.turn_screen_undrawn
    g.fake.queueOff, g.fake.scene.hidden, g.fake.scene.init = True, False, True
    st = _status(g)
    assert st.turn_controls_visible and st.popup_queue_disabled and st.turn_screen_undrawn
    assert "NOT DRAWN" in st.describe()


def test_the_turn_change_repair_turns_the_queue_on():
    g = Game()
    g.fake.pc.hidden, g.fake.pa.hidden = False, False
    g.fake.queueOff, g.fake.scene.hidden, g.fake.scene.init = True, False, True
    assert _reopen(g) == ["PQ", "true", "false", "scene"]
    assert not _status(g).turn_screen_undrawn
    assert _reopen(g) == ["PQ", "false", "false", ""]  # nothing to do the second time


def test_the_turn_change_repair_leaves_an_open_diplomacy_screen_alone():
    g = Game()
    g.call("openDiplomacy")
    assert _reopen(g) == ["PQ", "true", "true", ""]
    st = _status(g)
    assert st.popup_queue_disabled and st.diplomacy_visible and not st.turn_screen_undrawn
    assert g.fake.sceneClosedFired == 0


# --- every Lua chunk this change touched compiles ---------------------------


_TOUCHED = {
    "restore": lq.build_restore_diplo_ui(),
    "restore_forced": lq.build_restore_diplo_ui(force=True),
    "respond_exit": lq.build_diplomacy_respond(3, "EXIT"),
    "respond_positive": lq.build_diplomacy_respond(3, "POSITIVE"),
    "session_state": lq.build_check_diplomacy_session_state(3),
    "friendship": lq.build_send_diplo_action(3, "DECLARE_FRIENDSHIP"),
    "war": lq.build_send_diplo_action(3, "DECLARE_SURPRISE_WAR"),
    "respond_to_deal": lq.build_respond_to_deal(3, True),
    "propose_trade": lq.build_propose_trade(3, [{"type": "GOLD", "amount": 5}], [{"type": "GOLD", "amount": 400}]),
    "form_alliance": lq.build_form_alliance(3, "RESEARCH"),
    "propose_peace": lq.build_propose_peace(3),
    "war_close_session": lq.build_war_close_session(3),
    "hotseat_status": hotseat._INGAME_STATUS_LUA,
    "reopen_popup_queue": hotseat._REOPEN_POPUP_QUEUE_LUA,
}


@pytest.mark.parametrize("name", sorted(_TOUCHED))
def test_the_lua_compiles(name):
    rt = lua51.LuaRuntime()
    compiles = rt.eval("function(code) local f, err = loadstring(code) return f ~= nil, tostring(err) end")
    ok, err = compiles(_TOUCHED[name])
    assert ok, err
