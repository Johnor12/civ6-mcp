# civ6-mcp — hotseat stand-in

An MCP server that lets Claude Code play one absent player's turn in a local
Civilization VI hotseat game, inside the live session, without seeing
anything that player could not see.

When the turn-change screen shows the absent player's name, you tell Claude
Code "take Poundmaker's turn — he said: finish the campus, no wars". The
agent takes the seat, plays the turn with the normal game tools, ends the
turn for real, hands the game to the next player's turn-change screen and
saves there. The whole stand-in leaves no trace except the save and the
player's diary.

This is a heavily trimmed fork of [lmwilki/civ6-mcp](https://github.com/lmwilki/civ6-mcp)
(MIT). The single-player, benchmark, dashboard and FireTuner machinery of
the original is gone; what remains is the hotseat stand-in and the game
tools it needs. Windows only.

## How it works

Civ 6 shuts its FireTuner debug port down inside any multiplayer session,
including local hotseat, so the server drives the game through a tiny UI
mod instead, **MCP Bridge** (`mods/MCPBridge`):

```
civ6-mcp server                         Civ 6 (MCP Bridge mod)
───────────────                         ──────────────────────
writes Mods/MCPBridge/UI/mcp_bridge_cmd.lua
   MCP_CMD = { seq = 17, context = "InGame", code = [[ ... ]] }
                                        every 0.2 s: include("mcp_bridge_cmd")
                                        new seq? -> loadstring(code)() with
                                        print() captured
tails Logs/Lua.log                      MCPBridge_InGame: MCPB|17|O|<line>
                                        MCPBridge_InGame: MCPB|17|X
```

`include()` re-reads the file from disk on every call, `Lua.log` is written
as the game prints, and that is the whole protocol: about 0.2 s per call.
The mod is pure UI (`AffectsSavedGames=0`); it changes no rules and no
saves. It runs in two contexts: `InGame` (any loaded game) and the front end
(main menu and staging room, where it rides on the base game's `Test.lua`
placeholder so the server can load a hotseat save from the menu).

## Setup (once)

Requirements: Windows, Civ 6 (Steam), [uv](https://docs.astral.sh/uv/), Claude Code.

```bash
git clone <this repo> && cd civ6-mcp
uv sync
uv run python scripts/install_bridge_mod.py   # copies mods/MCPBridge into Documents\My Games\...\Mods
```

Start Civ 6. It discovers the mod on launch and enables it; confirm under
Additional Content > Mods that **MCP Bridge** is enabled. In the game
options turn **Auto End Turn** off. `PlayIntroVideo 0` in `AppOptions.txt`
saves time on every restart.

The repo's `.mcp.json` registers the server for Claude Code; start Claude
Code in this directory and check `/mcp` shows `civ6` connected. After
changing the server code, restart it from `/mcp`.

## Playing an absent player's turn

The humans play as usual. When the turn-change screen shows the absent
player's name ("RAY — Save Game / Start Turn"), leave the game there and
tell Claude Code, in this repo:

> take Poundmaker's turn — he said: finish the campus in Mistawasis, no wars

Tool by tool:

1. `hotseat_status` — confirms a hotseat session on Poundmaker's turn with
   the turn-change screen up. Every other game tool is **locked** until a
   stand-in is armed.
2. `begin_standin_turn("Poundmaker", note="finish the campus …")` — checks
   the seat, presses Start Turn (dismisses the screen, unpauses), writes the
   marker `~/.civ6-mcp/standin.json` and shows the note. A hotseat password
   on that player is bypassed.
3. `get_diary` — the diary for this game and player persists across
   sessions, so the agent knows what it, or the human, did before.
4. The normal turn: `get_game_overview`, `get_units`, `get_cities`, … every
   tool acts for Poundmaker only; the guard refuses anything else.
5. `end_turn` — runs the checks a real end turn runs (open diplomacy,
   incoming deals, hard blockers, units that still need orders), then ends
   the turn. The engine hands the seat to the next living human (or, after
   the last one, runs the AI civs and city-states and starts the next turn);
   the call returns once that player's turn-change screen is up and the
   game has been saved there as `<LEADER> <turn> <year> MCP` in the hotseat
   save folder. The marker stays active with `finished_turn` set, so every
   game tool is locked again until the next `begin_standin_turn`.

The next human sits down, sees their own turn-change screen, and plays.

If the game is at the main menu instead (someone quit, or the PC was
restarted), `list_saves` shows the hotseat saves and
`load_hotseat_save("POUNDMAKER 63 150 AD")` goes through Multiplayer >
Hotseat > Load Game > Start Game by itself and ends on the turn-change
screen (about 30 s for a 10-civ save). It also works from inside another
game (that game is left without saving). Load a save made **during the
absent player's turn, before anything was done in it**: the game's
autosave at turn change, or a save from the turn-change screen's own Save
Game button. A save made by the previous player still has that player's
turn active and `begin_standin_turn` refuses it.

## Starting a turn from Slack

`scripts/slack_bot.py` lets the players get a turn played from Slack
instead of someone typing into Claude Code. It runs on the game PC and
connects over Socket Mode (an outbound websocket, no public URL). Only the
players hard-coded in `PLAYERS` in `scripts/players.py` (Slack user ID and
hotseat player name) may use it; anyone else gets a joke reply and nothing
runs. Each message is checked against whose turn the game is on. The bot
only decides who may do what; what a message means is up to Claude.

- **Your own turn: DM the bot.** Your message goes as-is to `claude -p` in
  the repo root, with whose turn it is and how long it has lasted. Claude
  plays the turn with your message as the note (`finish the campus, no
  wars`) or just answers it ("how long do I have?"), whichever you asked
  for. Everything you DM during one turn is one conversation: the first
  message starts a Claude Code session and the later ones resume it
  (`claude -p --resume`), so Claude remembers what you discussed and what
  it already read from the game. Your next turn starts a new one.
  Mentioning the bot in a channel on your own turn only gets "DM me",
  since the other players read the channel.
- **Someone else's turn: DM or mention the bot.** You get whose turn it is
  and how long it has lasted. Once that is 1 hour of workday time
  (9:00–17:00, Mon–Fri, Fridays until 16:00, not counting the 12:15–12:45
  grace period), the
  reply has a "Play Cameron's turn" button;
  clicking it (and confirming) has Claude play the turn from a fixed
  prompt. Nothing you wrote reaches Claude. The absent player gets the
  progress and Claude's report by DM; you only hear whose turn it is
  afterwards. A button left over from a turn that has since ended does
  nothing.
- **Screenshots.** On your own turn, DM the bot what you want to see
  ("a screenshot of my capital", "show me the border with Rome"). Claude
  takes your seat (presses Start Turn), closes any popups, moves the
  camera there, takes a picture of the game window and posts it in the
  DM. It gives no orders and leaves the turn unended, so you can follow
  up with a note to play by. The picture is the game's own rendering of
  your seat, fog of war included.
- **A turn being played can't be taken over.** Once Cameron has pressed
  Start Turn (the taken log has it), nobody gets the button, the admin
  included: the reply says Cameron is playing it. A button handed out
  before the press is refused and removed when clicked.
- **Admin.** The player marked `admin=True` in `PLAYERS` (John) gets that
  button on anyone else's turn without waiting for the hour, and is the
  only one whose click counts before then. Claude is told the admin asked
  for the turn; the admin's message still never reaches it.
- **Out of office.** The same reply has a "Cameron is out of office"
  button at any time. Clicking it posts a vote in
  #proj-diplomatic-relations that @'s Cameron. Ten minutes later
  `scripts/out_of_office.py` counts the reactions: with :+1: from 3
  players and no :-1: from Cameron, Cameron is out of office until
  midnight and the bot plays that turn and every later turn of Cameron's
  that day, once each, from a fixed prompt. Other players' :-1: don't
  block it; a vote on a turn that ended before it closed changes nothing.
  Cameron gets each run's progress by DM, with an "I'm back" button that
  ends the day out of office; the outcome of each turn goes in the vote's
  thread. Votes and who is out are in `scripts/data/out_of_office.json`.

```bash
cp .env.example .env      # bot token, app token
uv run scripts/start.py   # the turn logger, the announcer, the turn report, the out-of-office service and the bot
```

To have them start by themselves after a restart of the PC, run
`powershell -ExecutionPolicy Bypass -File scripts\install_startup.ps1`
once. It puts a "civ6 services" shortcut in the Startup folder
(`shell:startup`), which opens a Windows Terminal tab at sign-in, waits for
the network and runs `start.py` (`scripts/start_at_logon.ps1`). They start
when the user signs in, not before, and Civ 6 itself still has to be
opened and the save loaded by hand.

The Slack app needs Socket Mode on, an app-level token with
`connections:write`, the bot scopes `app_mentions:read`, `im:history`,
`im:write`, `chat:write`, `files:write` (screenshots) and `channels:history`, the bot events
`app_mention`, `message.im` and `app_home_opened`, Interactivity turned on
(for the buttons; Socket Mode needs no request URL), the Messages and Home
tabs enabled under App Home (DMs, and a status page with whose turn it is
and what the viewer can do about it), and an invite to
#proj-diplomatic-relations.

- **Turn timer.** `scripts/turn_logger.py` asks the game whose turn it is
  every minute (through `hotseat.whose_turn`; the MCP server itself
  records nothing) and appends a row to `scripts/data/turn_log.jsonl` when
  the turn or the player changed. The bot reads the log with
  `turn_logger.duration_of_current_turn()`, after having the logger ask the
  game once more, so a turn ended a minute ago counts. A turn's clock
  starts at its first row; when the game is not loaded the bot goes by the
  last row. The logger also stands in for the Save Game button: when the
  hotseat save folder has no save of the current turn (none newer than the
  turn's start, autosaves included, and none named after its turn-change
  screen, `<LEADER> <turn> <year>`), it saves the game as
  `<LEADER> <turn> <year> MCP`, or `... MCP MIDTURN` once the player is
  playing. The bot and the announcer never save. When a turn was actually
  taken goes into `scripts/data/taken_log.jsonl`: the first press of Start
  Turn (a line the bridge mod prints) and the moment Claude took the seat
  (a line `begin_standin_turn` prints before pressing Start Turn itself),
  so a turn Claude took is told apart from one its player took.
- **Turn pings and reminders.** `scripts/turn_announcer.py` runs the same
  check every minute and @'s the player whose turn it is in
  #proj-diplomatic-relations: "it's your turn" when the turn begins (unless
  someone already @'d them there since), with every turn finished since
  the bot's last post in the channel and its turn time, wait plus play
  (workday time from the turn's start to its end, plus play time outside
  the workday, as the daily report counts it), plus its play time (Start
  Turn to the end of the turn, marked when Claude took it) where the taken
  log has one; reminders after 15 and 30 minutes of workday time; and after 1 hour a last
  one saying any other player can now have the turn played through the
  bot. No reminder goes out once the player has pressed Start Turn
  (or Claude has taken the seat): the taken log says the turn is being
  played. Players can opt out of single messages (`OPTED_OUT` in the
  announcer): Hunter gets no 15-minute reminder. Each message gives today's turns (how many player-turns have ended
  today, as the daily report counts them against the record) so the
  channel can see how close the day is to a new one. The bot calls it
  right after each of its runs, so a turn the bot ended reaches the next
  player at once; a turn
  ended at the PC is noticed within a minute. The bot itself only answers
  messages.
- **Turn report.** At 9:00 every workday `scripts/turn_report.py`
  refreshes the turn times dashboard, an artifact on claude.ai
  (`ARTIFACT_URL` in the script), and posts one sentence about the
  previous workday with its link in #proj-diplomatic-relations. The page
  shows the previous workday (turns, average turn and play time, who had
  the turn hour by hour, every player's averages, the day's extremes),
  then every workday so far (turns taken, average times, each player day
  by day) and the whole game (most and fewest turns in a day, records,
  every player's averages), in workday time
  (9:00–17:00 Mon–Fri, Fridays until 16:00, less the 12:15–12:45 grace period). Play
  time runs from Start Turn to the turn's end; turns Claude took count for
  the player's turn time but are counted on their own for the play time.
  The script works out every number and writes them to
  `scripts/data/turn_report.json`; the page (`scripts/turn_report_page.html`
  is its source, stored on the artifact as `files/index.html`) is fixed and
  draws whatever that file holds. Only a Claude Code session can write to
  an artifact, and `claude -p` cannot, so the script starts a background
  session (`claude --bg`) that follows `scripts/turn_report_refresh.md`:
  upload the file, point the dashboard at it, delete the old one. The
  dashboard is private until its owner shares it from the page's Share
  menu. `--print` shows the Slack message, `--data` only writes the file,
  `--refresh` refreshes the page without posting, `--now` posts
  it at once. The figures come from `scripts/turn_times.py`, which
  rebuilds every player-turn since the log began from the seat order,
  fills in the players a poll skipped (every 5 minutes until 29 Oct 2026,
  every minute since; `POLL_CHANGES` there must be kept in step with the
  logger's interval) with the saves in the
  hotseat folder (`<LEADER> <turn> <year>` names the player and turn; the
  autosave at the start of a game turn pins the first seat exactly), and
  splits what remains evenly. Run it on its own for the table, `--turns`
  for every turn and what its timing rests on. Nothing is saved; the log
  is the history.
- **Holidays.** The dates in `HOLIDAYS` in `scripts/turn_logger.py` count
  like weekend days: no workday time (turn clocks stand still, so no
  reminder and no Play button comes due), no turn report that morning, and
  a turn that ends on one counts for the workday before. Add a date there
  and restart `start.py`; leave past ones in, since the turn times of
  their weeks are worked out from the list. For a workday that only ends
  early, add the date and the time it ends to `EARLY_CLOSES` beside it:
  the turn clocks stop then, and the day keeps its turn report.
- **Live progress.** The bot's first reply is edited every few seconds with
  the elapsed time, one line per game action ("Warrior: move → (37,40)",
  "Research: Pottery", the end-turn result), Claude's narration and failed
  actions. Game queries and doc lookups only change a "now" line under the
  list. The console logs the same lines; the final reply is a new message.
- **One run at a time.** The bot and the out-of-office service share a
  lock file (`scripts/claude_runs.py`), so only one Claude run drives the
  game. A message during a run gets a busy reply, and an out-of-office turn
  waits for the next minute's check; a run is killed after 90 minutes.
- **Tight permissions.** The headless run may use the civ6 tools and fetch
  the BBG docs (`curl`, WebFetch on civ6bbg.github.io, Read/Grep/Glob);
  everything else is denied, including reading `.env` and the diaries in
  `~/.civ6-mcp`. The Slack tokens are not passed to it.
- **Sharing the bridge.** The turn logger, each run's MCP server and any
  Claude Code window open in this repo all write the one bridge command
  file. A lock file next to it lets one command through at a time, and
  sequence numbers follow the clock, so none of them is shut out by another.

## Better Balanced Game

The games run the [Better Balanced Game](https://civ6bbg.github.io/en_US/leaders_7.5.html)
mod (BBG 7.5.1, Steam Workshop 2865001760) with Better Balanced Maps. BBG
changes most leader and civ abilities, unique units and improvements,
policies and beliefs, so the agent cannot rely on vanilla Civ 6 knowledge.
`CLAUDE.md` tells it to look up the seated civilization's BBG entry before
planning a turn, let that kit drive its choices, and write the kit into the
player's diary on the first stand-in. The game tools read units, districts
and buildings from the running game's own tables, so their numbers already
include the mod. When BBG updates, change the version in the links in
`CLAUDE.md` and here.

## Guarantees

- **One seat.** The marker names one leader; before every game tool the
  server checks that the game's local player is that leader and that their
  turn is active (one Lua round trip, cached 20 s). Without an armed
  stand-in every game tool is refused. After `end_turn` the local player is
  someone else, so everything is refused until the next `begin_standin_turn`.
- **Information isolation.** Everything the tools return is scoped to the
  current player the way the game scopes it for a human: tiles through
  `PlayersVisibility`, other civilizations through `HasMet`, enemy units
  only on visible tiles. The diary query reads and stores only the local
  player's own figures. There is no arbitrary-Lua tool.
- **No process management.** The server never launches, kills or restarts
  the game; a silent bridge just means the game is loading or at a screen
  without the mod.
- **Always saved, always on the turn-change screen.** `end_turn` returns
  only after the save confirmed. If the save fails the message says so and
  the game is still on the next player's screen for a manual Save Game.

## Diplomacy with human players

Other civilizations are humans. Proposals (`propose_trade`, delegations,
friendship, alliances, peace) are queued and resolved by the other player on
their own turn; `propose_trade(mode="test")` asks the game's AI evaluator
and says nothing about what a human will accept. Incoming deals from humans
show up through `get_pending_trades` and must be answered before `end_turn`
lets the turn go.

## Known limitations

- Windows only: the front-end half of the bridge rides on a `Test.lua`
  context that exists only in the Windows build, and the game folder
  lookup uses the Windows shell. `CIV_MCP_MODS_DIR` and `CIV_MCP_LUA_LOG`
  override the mod and log locations.
- Popups that must run their own close button (tech or civic completed,
  natural wonder, wonder built, era complete, era review) cannot be closed
  from the bridge's UI context, so `dismiss_popup` sends the game window
  an ESC key press for each (`civ_mcp/screen.py`). Verified on the
  Historic Moments screen and the pause menu; the others close on ESC in
  the game's Lua the same way but have not come up in a test yet. A popup
  that survives is reported, and then someone presses ESC at the PC.
- Screenshots are taken from outside the game (`PrintWindow` on its
  window), so the PC must be unlocked with the game window not minimized;
  other windows on top of it do not matter.
- A turn in which the stand-in is the last human of the round (the AI civs
  and city-states run before the next turn-change screen; `end_turn` waits
  up to four minutes) and a World Congress session have not been exercised
  live.
- A player's hotseat password is bypassed by `begin_standin_turn`.

## Development

```bash
uv run pytest -q          # unit tests; no game needed
```

Layout: `bridge.py` (transport), `hotseat.py` (load save, accept turn, end
turn, save), `standin.py` (marker and guard), `end_turn.py` (blocker
resolution and the end-turn sequence), `game_state.py` (typed game API),
`lua/` (Lua builders and parsers per domain), `narrate.py` (text for the
agent), `diary.py`, `server.py` (the MCP tools). `CLAUDE.md` is the agent's
playbook.

Engine facts the bridge depends on: `include()` re-reads files from disk on
every call; `Lua.log` cuts lines at about 2 KB (the mod splits long lines);
mod UI contexts start hidden and get no update ticks until shown; the front
end ignores a mod's `AddUserInterfaces`, hence the `Test.lua` shadow; the
game discovers new mods only at launch.

## License

MIT, see `LICENSE`.
