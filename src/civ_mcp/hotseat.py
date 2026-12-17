"""Drive a local hotseat session through the MCP Bridge mod.

The flow mirrors what a person does at the keyboard:

    main menu ─► Multiplayer > Hotseat > Load Game ─► staging room ─► Start
    ─► PlayerChange screen ("<name>: Save Game / Start Turn") ─► play ─►
    End Turn ─► PlayerChange screen for the next human ─► Save Game

The Lua below was verified live on 2026-10-21 (build 1.0.12.68, 10-player
Better Balanced Game hotseat save).
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from civ_mcp.bridge import (
    CONTEXT_FRONTEND,
    CONTEXT_INGAME,
    BridgeConnection,
    hotseat_saves_dir,
)
from civ_mcp.lua._helpers import _LUA_DIPLO_UI_STATE, _LUA_REOPEN_POPUP_QUEUE, SENTINEL

log = logging.getLogger(__name__)


def _lua_str(s: str) -> str:
    """Quote a Python string as a Lua string literal."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def normalize_leader(leader: str) -> str:
    """'Poundmaker' / 'poundmaker' / 'LEADER_POUNDMAKER' -> 'LEADER_POUNDMAKER'."""
    s = leader.strip().upper().replace(" ", "_").replace("-", "_")
    if not s.startswith("LEADER_"):
        s = "LEADER_" + s
    return s


def hotseat_save_files(base: Path | None = None) -> list[tuple[Path, str]]:
    """Every save in the game's hotseat folder and its auto/ and quick/ subfolders, with a listing tag."""
    base = base or hotseat_saves_dir()
    found: list[tuple[Path, str]] = []
    for sub, tag in (("", ""), ("auto", " [autosave]"), ("quick", " [quicksave]")):
        folder = base / sub if sub else base
        if folder.is_dir():
            found.extend((f, tag) for f in folder.glob("*.Civ6Save"))
    return found


def list_hotseat_saves(limit: int = 30) -> str:
    """Saves in the game's hotseat folder (plus its auto/ and quick/ subfolders), newest first."""
    base = hotseat_saves_dir()
    found = sorted(((f.stat().st_mtime, f.stem + tag) for f, tag in hotseat_save_files(base)), reverse=True)
    if not found:
        return f"No hotseat saves found in {base}."
    lines = [f"Hotseat saves in {base} (newest first; load with load_hotseat_save):"]
    lines.extend(f"  {name}" for _, name in found[:limit])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


@dataclass
class HotseatStatus:
    screen: str  # "frontend" | "ingame" | "none"
    in_session: bool = False  # front end: a (staging-room) session is open
    is_hotseat: bool = False
    any_multiplayer: bool = False
    turn: int = 0
    local_player: int = -1
    leader: str = ""
    player_name: str = ""
    turn_active: bool = False
    player_change_visible: bool = False  # the PlayerChange context is shown
    turn_controls_visible: bool = False  # ... with its Save/Start Turn buttons
    paused: bool = False
    has_password: bool = False
    popup_queue_disabled: bool = False  # UIManager:IsPopupQueueDisabled(): queued popups are not drawn
    diplomacy_visible: bool = False  # a diplomacy screen is up, the one legitimate reason for that

    @property
    def leader_display(self) -> str:
        return self.leader.replace("LEADER_", "").replace("_", " ").title()

    @property
    def turn_screen_undrawn(self) -> bool:
        """The turn-change screen is up as far as Lua can tell, but the game is not drawing it.

        PlayerChange is a queued popup. The leader scene of a diplomacy
        screen turns the popup queue off, and a screen closed from outside
        its own Close() leaves it off (2026-12-17): the context and its
        Save Game / Start Turn box report "not hidden" while the monitor
        shows the map with PLEASE WAIT on the end-turn button, and nobody
        can press Start Turn. reopen_popup_queue repairs it.
        """
        return self.player_change_visible and self.popup_queue_disabled and not self.diplomacy_visible

    def describe(self) -> str:
        if self.screen == "frontend":
            where = "staging room" if self.in_session else "main menu"
            return f"Game is at the {where} (hotseat={self.is_hotseat})."
        if self.screen != "ingame":
            return "The game did not answer (loading, or the MCP Bridge mod is not active)."
        kind = (
            "hotseat"
            if self.is_hotseat
            else ("multiplayer" if self.any_multiplayer else "single-player")
        )
        parts = [
            f"In a {kind} game, turn {self.turn}: local player is {self.leader_display}"
            f" (slot {self.local_player}, player name '{self.player_name}'),"
            f" turn active={self.turn_active}."
        ]
        if self.turn_screen_undrawn:
            parts.append(
                "The PlayerChange screen (Save Game / Start Turn) is up but NOT DRAWN: the "
                "popup queue is disabled with no diplomacy screen open, so the monitor shows "
                "the map with PLEASE WAIT and nobody can press Start Turn. Do not let anyone "
                "press Enter there (it ends the turn). begin_standin_turn and end_turn repair "
                "this; for a player who plays their own turn, run "
                "civ_mcp.hotseat.reopen_popup_queue."
            )
        elif self.turn_controls_visible:
            parts.append("The PlayerChange screen (Save Game / Start Turn) is showing.")
        elif self.player_change_visible:
            parts.append("The PlayerChange screen is in its 'please wait' state.")
        if self.popup_queue_disabled and not self.diplomacy_visible and not self.turn_screen_undrawn:
            parts.append(
                "The popup queue is disabled with no diplomacy screen open: queued popups, "
                "the next turn-change screen included, will not be drawn (dismiss_popup "
                "repairs it)."
            )
        if self.paused:
            parts.append("The game is paused.")
        if self.has_password:
            parts.append("This player has a hotseat password (bypassed by the stand-in).")
        return " ".join(parts)


_FRONTEND_STATUS_LUA = (
    'print("FE|" .. tostring(Network.IsInSession()) .. "|" .. tostring(GameConfiguration.IsHotseat())) '
    f'print("{SENTINEL}")'
)

_INGAME_STATUS_LUA = (
    "local me = Game.GetLocalPlayer() "
    "local pc = PlayerConfigurations[me] "
    "local pl = Players[me] "
    'local pcx = ContextPtr:LookUpControl("/InGame/PlayerChange") '
    'local pa = ContextPtr:LookUpControl("/InGame/PlayerChange/PopupAlphaIn") '
    "local name = pc and tostring(pc:GetPlayerName()) or '' "
    "name = string.gsub(name, '|', '/') "
    "local pw = pc and pc:GetHotseatPassword() or '' "
    # Appended 2026-12-17 (fields 12 and 13); older readers take the first eleven.
    "local okq, qoff = pcall(function() return UIManager:IsPopupQueueDisabled() end) "
    'local dav = ContextPtr:LookUpControl("/InGame/DiplomacyActionView") '
    'local ddv = ContextPtr:LookUpControl("/InGame/DiplomacyDealView") '
    'print("HS|" .. table.concat({ '
    "tostring(Game.GetCurrentGameTurn()), tostring(me), "
    "tostring(pc and pc:GetLeaderTypeName()), name, "
    "tostring(pl ~= nil and pl:IsTurnActive()), "
    "tostring(GameConfiguration.IsHotseat()), tostring(GameConfiguration.IsAnyMultiplayer()), "
    "tostring(pcx ~= nil and not pcx:IsHidden()), "
    "tostring(pcx ~= nil and not pcx:IsHidden() and pa ~= nil and not pa:IsHidden()), "
    "tostring(GameConfiguration.IsPaused()), "
    "tostring(pw ~= nil and pw ~= ''), "
    "tostring(okq and qoff == true), "
    "tostring((dav ~= nil and not dav:IsHidden()) or (ddv ~= nil and not ddv:IsHidden())) "
    '}, "|")) '
    f'print("{SENTINEL}")'
)


def _b(s: str) -> bool:
    return s == "true"


async def ingame_status(conn: BridgeConnection, timeout: float = 6.0) -> HotseatStatus:
    lines = await conn.execute_in_context(CONTEXT_INGAME, _INGAME_STATUS_LUA, timeout)
    for line in lines:
        if line.startswith("HS|"):
            p = line.split("|")
            if len(p) < 12:
                break
            return HotseatStatus(
                screen="ingame",
                turn=int(p[1]) if p[1].lstrip("-").isdigit() else 0,
                local_player=int(p[2]) if p[2].lstrip("-").isdigit() else -1,
                leader=p[3],
                player_name=p[4],
                turn_active=_b(p[5]),
                is_hotseat=_b(p[6]),
                any_multiplayer=_b(p[7]),
                player_change_visible=_b(p[8]),
                turn_controls_visible=_b(p[9]),
                paused=_b(p[10]),
                has_password=_b(p[11]),
                popup_queue_disabled=len(p) > 12 and _b(p[12]),
                diplomacy_visible=len(p) > 13 and _b(p[13]),
            )
    return HotseatStatus(screen="none")


async def frontend_status(conn: BridgeConnection, timeout: float = 6.0) -> HotseatStatus:
    lines = await conn.execute_in_context(CONTEXT_FRONTEND, _FRONTEND_STATUS_LUA, timeout)
    for line in lines:
        if line.startswith("FE|"):
            p = line.split("|")
            return HotseatStatus(screen="frontend", in_session=_b(p[1]), is_hotseat=_b(p[2]))
    return HotseatStatus(screen="none")


async def status(conn: BridgeConnection) -> HotseatStatus:
    """Where is the game right now? Never raises for a silent game."""
    try:
        where = await conn.where(timeout=3.0)
    except Exception:
        where = None
    try:
        if where == "ingame":
            return await ingame_status(conn)
        if where == "frontend":
            return await frontend_status(conn)
    except Exception as e:  # noqa: BLE001 — a status probe must not throw
        log.debug("hotseat status probe failed: %s", e)
    return HotseatStatus(screen="none")


async def open_connection() -> BridgeConnection | None:
    """A bridge connection of one's own, or None when the game is not up. Never raises.

    For scripts outside the MCP server (scripts/turn_logger.py): None while
    Civ 6 is closed, still loading, or without the bridge mod.
    """
    conn = BridgeConnection()
    try:
        await conn.connect()
    except Exception as e:  # noqa: BLE001 — game not running, bridge mod missing
        log.debug("no game: %s", e)
        return None
    return conn


async def whose_turn(conn: BridgeConnection | None = None) -> HotseatStatus | None:
    """The status of the hotseat player whose turn it is, or None when no turn is up.

    None while Civ 6 is closed, at the main menu, loading, or between two
    players. Without a connection it opens its own (open_connection).
    Never raises.
    """
    if conn is None:
        conn = await open_connection()
        if conn is None:
            return None
    st = await status(conn)
    if st.screen != "ingame" or not st.is_hotseat or not (st.turn_active or st.turn_controls_visible):
        return None
    return st


async def wait_for(conn: BridgeConnection, where: str, timeout: float) -> bool:
    """Wait until the given context ("ingame"/"frontend") answers a ping."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if await conn.where(timeout=1.5) == where:
                return True
        except Exception:
            pass
        await asyncio.sleep(1.0)
    return False


# ---------------------------------------------------------------------------
# Loading a hotseat save: main menu -> staging room -> launch -> PlayerChange
# ---------------------------------------------------------------------------


def _load_lua(save_name: str) -> str:
    name = _lua_str(save_name)
    name_ext = _lua_str(save_name + ".Civ6Save")
    return (
        # The host-game screen does this before showing its Load button;
        # without it the staging room shows every other slot as "Computer".
        "GameConfiguration.SetToDefaults(GameModeTypes.HOTSEAT) "
        "MCP_HS = { done = false, result = '' } "
        "local function OnResults(fileList, qid) "
        "  UI.CloseFileListQuery(qid) "
        "  LuaEvents.FileListQueryResults.Remove(OnResults) "
        "  local names = {} "
        "  for i, s in ipairs(fileList) do "
        "    names[#names+1] = tostring(s.Name) "
        f"    if s.Name == {name} or s.Name == {name_ext} then "
        "      MCP_HS.result = 'FOUND' MCP_HS.done = true "
        "      Network.LeaveGame() "
        "      Network.LoadGame(s, ServerType.SERVER_TYPE_HOTSEAT) "
        "      return "
        "    end "
        "  end "
        "  MCP_HS.result = 'NOT_FOUND|' .. table.concat(names, '; ') MCP_HS.done = true "
        "end "
        "LuaEvents.FileListQueryResults.Add(OnResults) "
        "local opts = SaveLocationOptions.NORMAL + SaveLocationOptions.AUTOSAVE "
        "  + SaveLocationOptions.QUICKSAVE + SaveLocationOptions.LOAD_METADATA "
        "UI.QuerySaveGameList(SaveLocations.LOCAL_STORAGE, SaveTypes.HOTSEAT, opts) "
        'print("QUERY_SENT") '
        f'print("{SENTINEL}")'
    )


_LOAD_POLL_LUA = (
    'print("LOAD|" .. tostring(MCP_HS and MCP_HS.done) .. "|" .. tostring(MCP_HS and MCP_HS.result)) '
    f'print("{SENTINEL}")'
)

_LAUNCH_LUA = (
    "if not GameConfiguration.IsHotseat() then "
    f'  print("ERR:NOT_HOTSEAT") print("{SENTINEL}") return '
    "end "
    "Network.LaunchGame() "
    'print("LAUNCHED") '
    f'print("{SENTINEL}")'
)


async def load_hotseat_save(
    conn: BridgeConnection, save_name: str, timeout: float = 240.0
) -> str:
    """Load a hotseat save from wherever the game is and start it.

    Returns a human-readable report; raises ConnectionError/RuntimeError on
    failure. On success the game sits on the PlayerChange screen of the
    player whose turn it is.
    """
    t0 = time.monotonic()
    where = await conn.where(timeout=3.0)
    if where is None:
        raise ConnectionError(
            "The game did not answer. Is Civ 6 running with the MCP Bridge mod enabled?"
        )
    if where == "ingame":
        log.info("load_hotseat_save: leaving the current game for the main menu")
        await conn.execute_in_context(
            CONTEXT_INGAME, f'print("EXIT") print("{SENTINEL}") Events.ExitToMainMenu()', 6.0
        )
        if not await wait_for(conn, "frontend", 90.0):
            raise RuntimeError("Timed out waiting for the main menu after leaving the game.")
        await asyncio.sleep(2.0)
    fe = await frontend_status(conn)
    if fe.in_session:
        # A staging room is already open: leave it so the load below does
        # not join the wrong session.
        await conn.execute_in_context(
            CONTEXT_FRONTEND, f'Network.LeaveGame() print("LEFT") print("{SENTINEL}")', 6.0
        )
        await asyncio.sleep(2.0)

    await conn.execute_in_context(CONTEXT_FRONTEND, _load_lua(save_name), 8.0)
    result = ""
    for _ in range(40):
        await asyncio.sleep(0.5)
        lines = await conn.execute_in_context(CONTEXT_FRONTEND, _LOAD_POLL_LUA, 6.0)
        for line in lines:
            if line.startswith("LOAD|true|"):
                result = line.split("|", 2)[2]
        if result:
            break
    if not result:
        raise RuntimeError("The save list query did not complete.")
    if result.startswith("NOT_FOUND"):
        names = result.split("|", 1)[1] if "|" in result else ""
        raise RuntimeError(f"Hotseat save '{save_name}' not found. Saves the game lists: {names}")

    # Staging room: the session exists once the save is parsed and the
    # players are configured; then "Start Game".
    deadline = time.monotonic() + 90.0
    while True:
        await asyncio.sleep(1.0)
        try:
            fe = await frontend_status(conn)
        except Exception:
            fe = HotseatStatus(screen="none")
        if fe.in_session and fe.is_hotseat:
            break
        if time.monotonic() > deadline:
            raise RuntimeError("Timed out waiting for the hotseat staging room.")
    await asyncio.sleep(1.5)
    lines = await conn.execute_in_context(CONTEXT_FRONTEND, _LAUNCH_LUA, 8.0)
    if not any(l == "LAUNCHED" for l in lines):
        raise RuntimeError(f"Could not start the game from the staging room: {lines}")

    # The in-game context appears early in the load; the PlayerChange screen
    # appears when the load screen closes.
    remaining = max(30.0, timeout - (time.monotonic() - t0))
    if not await wait_for(conn, "ingame", remaining):
        raise RuntimeError("Timed out waiting for the game to load.")
    deadline = time.monotonic() + 120.0
    st = HotseatStatus(screen="none")
    while time.monotonic() < deadline:
        try:
            st = await ingame_status(conn)
        except Exception:
            st = HotseatStatus(screen="none")
        if st.screen == "ingame" and (st.turn_controls_visible or st.turn_active):
            break
        await asyncio.sleep(1.0)
    took = int(time.monotonic() - t0)
    return f"Loaded hotseat save '{save_name}' in {took}s. {st.describe()}"


# ---------------------------------------------------------------------------
# PlayerChange screen, end turn, save
# ---------------------------------------------------------------------------

# What PlayerChange.lua's OnOk does, from another context (its OK button
# cannot be clicked from Lua). The password check is skipped on purpose: the
# operator running the stand-in is the authority here.
_ACCEPT_TURN_LUA = (
    "local me = Game.GetLocalPlayer() "
    "local pc = PlayerConfigurations[me] "
    "if pc and pc:GetWantsPause() then pc:SetWantsPause(false) Network.BroadcastPlayerInfo() end "
    "pcall(function() EffectsManager:ResumeAllEffects() end) "
    "pcall(function() LuaEvents.PlayerChange_Close(me) end) "
    'local pcx = ContextPtr:LookUpControl("/InGame/PlayerChange") '
    "if pcx and not pcx:IsHidden() then UIManager:DequeuePopup(pcx) end "
    'local pa = ContextPtr:LookUpControl("/InGame/PlayerChange/PopupAlphaIn") '
    "if pa then pa:SetHide(true) end "
    'print("ACCEPTED") '
    f'print("{SENTINEL}")'
)


# The repair for HotseatStatus.turn_screen_undrawn, verified live on
# 2026-12-17 (LuaEvents.DiploScene_SceneClosed in the InGame context: the
# leader scene hid, the queue came back on and the Start Turn screen was
# drawn at once). It does nothing while a diplomacy screen is showing.
_REOPEN_POPUP_QUEUE_LUA = (
    f"{_LUA_DIPLO_UI_STATE}\n{_LUA_REOPEN_POPUP_QUEUE}\n"
    "local did = {} "
    "local was = mcpQueueOff() "
    "mcpReopenQueue(did) "
    'print("PQ|" .. tostring(was) .. "|" .. tostring(mcpQueueOff()) .. "|" .. table.concat(did, ",")) '
    f'print("{SENTINEL}")'
)


async def reopen_popup_queue(conn: BridgeConnection) -> bool | None:
    """Turn a popup queue that a diplomacy screen left off back on. UI only; safe to repeat.

    True when the queue is on afterwards (it was, or it was repaired), False
    when it is still off (a diplomacy screen is showing, which is left
    alone, or the repair did not take), None when the game gave no answer.
    Never raises.
    """
    try:
        lines = await conn.execute_in_context(CONTEXT_INGAME, _REOPEN_POPUP_QUEUE_LUA, 8.0)
    except Exception as e:  # noqa: BLE001 - a repair attempt must not fail its caller
        log.warning("could not check the popup queue: %s", e)
        return None
    for line in lines:
        if line.startswith("PQ|"):
            p = line.split("|")
            if len(p) < 4:
                return None
            if p[3]:
                log.warning("popup queue repaired (%s): was off=%s, off now=%s", p[3], p[1], p[2])
            return p[2] != "true"
    return None


async def accept_turn(conn: BridgeConnection) -> HotseatStatus:
    """Dismiss the PlayerChange screen and unpause, like pressing Start Turn."""
    await conn.execute_in_context(CONTEXT_INGAME, _ACCEPT_TURN_LUA, 8.0)
    await asyncio.sleep(0.5)
    return await ingame_status(conn)


# A turn line (civ_mcp.turn_watch) saying the MCP tooling took the local
# player's seat, so the turn logger can tell a turn Claude took from one the
# player took: "MCPB|0|T|<unix time>|<turn>|<slot>|<leader>|<name>|standin".
# Printed inside a bridge command, it reaches Lua.log wrapped in that
# command's output line, which the watch reads all the same.
_STANDIN_LINE_LUA = (
    "local me = Game.GetLocalPlayer() "
    "local pc = PlayerConfigurations[me] "
    'local name = string.gsub(tostring(pc:GetPlayerName()), "|", "/") '
    'print("MCPB|0|T|" .. table.concat({ tostring(os.time()), tostring(Game.GetCurrentGameTurn()), '
    'tostring(me), tostring(pc:GetLeaderTypeName()), name, "standin" }, "|")) '
    f'print("{SENTINEL}")'
)


async def mark_standin(conn: BridgeConnection) -> None:
    """Print the stand-in line for the turn logger: Claude is taking this player's turn from now on."""
    await conn.execute_in_context(CONTEXT_INGAME, _STANDIN_LINE_LUA, 6.0)


_END_TURN_LUA = (
    "local me = Game.GetLocalPlayer() "
    "UI.RequestAction(ActionTypes.ACTION_ENDTURN) "
    'print("SENT|" .. tostring(me)) '
    f'print("{SENTINEL}")'
)

_BLOCKER_LUA = (
    "local me = Game.GetLocalPlayer() "
    "local b = NotificationManager.GetFirstEndTurnBlocking(me) "
    "local name = 'NONE' "
    "for k, v in pairs(EndTurnBlockingTypes) do if v == b then name = k end end "
    'print("BLOCK|" .. name) '
    f'print("{SENTINEL}")'
)

# The engine's "nothing is blocking" values. The enum key for the none
# value is NO_ENDTURN_BLOCKING in this build; keep the older spellings too.
_NO_BLOCKER = {"NONE", "?", "NO_ENDTURN_BLOCKING", "ENDTURN_BLOCKING_TYPE_NONE"}

# Seconds after End Turn before the engine is asked for a blocker (and End
# Turn pressed once more), and before giving up when it reports none.
BLOCKER_CHECK_AFTER = 12.0
GIVE_UP_AFTER = 45.0


async def first_blocker(conn: BridgeConnection) -> str | None:
    """Name of the engine's first end-turn blocker, or None when nothing blocks."""
    try:
        lines = await conn.execute_in_context(CONTEXT_INGAME, _BLOCKER_LUA, 6.0)
    except Exception:
        return None
    name = next((l.split("|", 1)[1] for l in lines if l.startswith("BLOCK|")), "?")
    if name in _NO_BLOCKER or name.endswith("_NONE"):
        return None
    return name


class TurnInterrupted(RuntimeError):
    """The engine ended the turn and handed it straight back to the same player.

    Happens when something that needs the player's attention occurs while
    the end of turn is processed (an automated scout walks into a tribal
    village, reveals a natural wonder or meets another civilization, a unit
    is attacked): in hotseat the turn-change screen comes up again for the
    same player, like a fresh turn.
    """

    def __init__(self, status: HotseatStatus):
        super().__init__("the end of turn was interrupted")
        self.status = status


async def end_turn_and_wait(
    conn: BridgeConnection, prev_player: int, prev_turn: int, timeout: float = 240.0
) -> HotseatStatus:
    """Send ACTION_ENDTURN and wait for the next human's PlayerChange screen.

    In hotseat the engine hands the local seat to the next living human (or,
    after the last one, runs the AI civilizations and city-states and starts
    the next turn with the first human). Either way the PlayerChange screen
    comes up for that player.

    Raises TurnInterrupted when the same player's PlayerChange screen comes
    back instead (see there), and RuntimeError with the engine's blocker
    name, or a timeout, when the seat does not move at all.
    """
    # ACTION_ENDTURN only counts while the game is unpaused with the
    # turn-change screen down; make sure of it before pressing End Turn.
    try:
        pre = await ingame_status(conn)
    except Exception:
        pre = HotseatStatus(screen="none")
    if pre.screen == "ingame" and pre.player_change_visible:
        await accept_turn(conn)
    await conn.execute_in_context(CONTEXT_INGAME, _END_TURN_LUA, 8.0)
    start = time.monotonic()
    deadline = start + timeout
    checked_blocker = False
    st = HotseatStatus(screen="none")
    while time.monotonic() < deadline:
        await asyncio.sleep(0.75)
        try:
            st = await ingame_status(conn)
        except Exception:
            continue  # the game may be busy processing the turn
        if st.screen != "ingame":
            continue
        changed = st.local_player != prev_player or st.turn != prev_turn
        if changed and st.turn_controls_visible:
            return st
        if changed or not st.turn_active:
            continue  # hand-off or end-of-turn processing in progress
        # Still this player's turn, and it is active.
        if st.turn_controls_visible:
            raise TurnInterrupted(st)
        elapsed = time.monotonic() - start
        if not checked_blocker and elapsed > BLOCKER_CHECK_AFTER:
            checked_blocker = True
            blocker = await first_blocker(conn)
            if blocker is not None:
                raise RuntimeError(
                    f"The game refused to end the turn: blocker {blocker}. "
                    "Resolve it (units, production, research, ...) and call end_turn again."
                )
            # Nothing blocks and the seat did not move: the request was
            # probably swallowed by a popup. Press End Turn once more.
            await conn.execute_in_context(CONTEXT_INGAME, _END_TURN_LUA, 8.0)
        elif checked_blocker and elapsed > GIVE_UP_AFTER:
            raise RuntimeError(
                "The game did not end the turn and reports no blocker. "
                f"Last seen: {st.describe()} A popup with its own close button "
                "may be waiting: press ESC in the game, then call end_turn again."
            )
    raise RuntimeError(
        "Timed out waiting for the next player's turn-change screen after End Turn. "
        f"Last seen: {st.describe()}"
    )


_SAVE_NAME_LUA = (
    "local me = Game.GetLocalPlayer() "
    "local pc = PlayerConfigurations[me] "
    "local leader = Locale.ToUpper(Locale.Lookup(pc:GetLeaderName())) "
    "local turn = Game.GetCurrentGameTurn() "
    "local year = Calendar.MakeYearStr(turn) "
    "local name = leader .. ' ' .. turn .. ' ' .. year "
    "name = string.gsub(name, '[\\\\/:*?\"<>|]', '') "
    'print("NAME|" .. name) '
    f'print("{SENTINEL}")'
)


SAVE_TAG = "MCP"  # ends the name of every save this tooling writes, after the game's own name


async def default_save_name(conn: BridgeConnection) -> str:
    """'<LEADER> <turn> <year>' for the local player: the name the game offers on its Save Game screen.

    Players keep that name as a rule, so it also says which saves are of
    which turn-change screen. Empty when the game does not answer.
    """
    lines = await conn.execute_in_context(CONTEXT_INGAME, _SAVE_NAME_LUA, 6.0)
    for line in lines:
        if line.startswith("NAME|"):
            return line.split("|", 1)[1].strip()
    return ""


def tagged_save_name(default_name: str, tag: str = SAVE_TAG) -> str:
    """The game's default name plus a tag, or a timestamp when the game gave no name."""
    return f"{default_name} {tag}" if default_name else f"HOTSEAT {tag} {int(time.time())}"


async def suggest_save_name(conn: BridgeConnection) -> str:
    """'<NEXT PLAYER'S LEADER> <turn> <year> MCP', the players' own convention plus a tag."""
    return tagged_save_name(await default_save_name(conn))


def _save_lua(name: str) -> str:
    return (
        "local gf = {} "
        f"gf.Name = {_lua_str(name)} "
        "gf.Location = SaveLocations.LOCAL_STORAGE "
        "gf.Type = Network.GetGameConfigurationSaveType() "  # hotseat saves go to Saves/Hotseat
        "gf.IsAutosave = false "
        "gf.IsQuicksave = false "
        "Network.SaveGame(gf) "
        'print("SAVED|" .. tostring(gf.Type)) '
        f'print("{SENTINEL}")'
    )


async def save_hotseat(conn: BridgeConnection, name: str) -> str:
    """Save the session under ``name`` in the hotseat save folder."""
    lines = await conn.execute_in_context(CONTEXT_INGAME, _save_lua(name), 8.0)
    if not any(l.startswith("SAVED|") for l in lines):
        raise RuntimeError(f"Network.SaveGame did not confirm: {lines}")
    return name
