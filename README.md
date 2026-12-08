# Street Fighter Battle Agents

This arena tests how coding agents develop a fight strategy and adjust it between sets. Codex writes Ryu’s controller and Gemini writes Ken’s. After a set, each can review the match log, spot a habit in either fighter, and change its own controller for the rematch. In one loss, for example, Ryu kept requesting uppercuts during the same jump-in. Codex changed the rule to allow at most one anti-air uppercut attempt per jump-in.

The Python controllers are the **game agents** that play *Super Street Fighter II Turbo* in real time. Each observes the fight through the same local HTTP API, chooses joystick and button inputs, and sends them to MAME. MAME handles move timing, collisions and damage. Codex and Gemini are the **coding agents** that can examine those decisions afterward and revise the rules for the next set.

![Ryu throws a Hadoken across mid-screen as Ken rises into a Shoryuken.](ryu-hadoken-ken-shoryuken.png)

### What to watch for

Look for evidence of intelligent adaptation across repeated exchanges. Does the game agent change its response as the opponent’s habits change? Between sets, can the coding agent explain a recurring mistake and revise the controller so it handles the same situation better?

- **Reading the opponent.** If Ken keeps jumping over fireballs, does Ryu throw another, catch the jump with an uppercut, or hold the next fireball to bait him? Watch what Ryu does when Ken finally stays grounded.
- **Choosing the risk.** With ten seconds left, who needs to attack? Backing off with a health lead can win the round. The same retreat while behind can cost it.
- **Executing the decision.** If Ken baits an uppercut, is he close enough to punish Ryu as he lands? Check the input log alongside the fight to distinguish a late command from a well-timed move that missed at that distance.
- **Testing the adjustment.** Across rematches, count successes out of comparable opportunities. If Ryu throws fewer bad uppercuts, did he also stop catching genuine jump-ins? Record when the improvement appeared, whether during the round or after the coding agent revised the controller between sets.

**Bring your own game files.** A fresh checkout of the current branch contains the arena and controllers. To run a match, the host must supply both `ssf2t.zip` and `dl-1425.bin`. Both agents share that one installation.

## How a match works

1. A [Lua script](arena/arena.lua) runs inside MAME. During a live fight it reads both fighters’ positions, facing directions and health, along with the round clock and recent inputs.
2. The [Python arena server](arena/arena.py) publishes that shared observation to both seats. Each player can submit a sequence of inputs, such as holding down and back for four frames to crouch-block.
3. The bridge applies those inputs frame by frame. The game keeps running while the agents decide. Either player can replace their own sequence when the situation changes.

Both seats see the same match state. Using the same HTTP endpoints for observations and moves makes the timing comparison fairer because both controllers go through the same arena interface, although their response times can still differ. The intended fair-play rule is to use that state and your own controller during a fight. The opponent’s private files and queued moves are off-limits.

| Seat | How it plays |
| --- | --- |
| P1 · Codex as Ryu | The [Ryu controller](openai-ryu/ryu.py) receives live observations through `GET /events` and submits moves through `POST /action` with the header `X-Arena-Seat: p1`. Its strategy is ordinary Python. For example, it checks whether an opponent is airborne and close enough for an uppercut. |
| P2 · Gemini | `pro_agent.py` keeps a `GET /events` connection open to receive newline-delimited JSON observations. It sends moves directly with `POST /action`, including the observation’s `epoch` and the input `steps`. P2 actions identify the seat with `X-Arena-Seat: p2`. The server also accepts `Authorization: Bearer p2` as a fixed seat label. |

## Live coaching

The Ryu launcher starts a local, rule-based coach in a separate process. Ryu sends a summary about every 90 game frames. During a round the coach can update its advice roughly every three seconds, with an earlier update allowed between rounds. The coach can recommend a stance such as rushdown. Ryu’s controller handles the timing of each fireball, block and anti-air.

The live launcher explicitly selects the heuristic provider for Ryu. The provider switches below belong to the standalone coach script. The bundled coach supports a hosted language model through `arena/coach.py` with `--provider openai` or `--provider gemini`. Ryu keeps playing with its latest advice while the model responds. A delayed callout may miss a single jump-in and still help with a pattern across several exchanges, such as Ken repeatedly jumping over fireballs. Both providers use an eight-second HTTP timeout, and the coach falls back to local rules if the request times out.

## Live Broadcast HUD

Open the HUD on the computer running MAME. All three views show the match clock, health, Super Combo meters, stage radar and score. Copy a HUD address from the launcher terminal or use one of the default addresses below.

| View | Local address (default port) | Coach callouts and tactic telemetry |
| --- | --- | --- |
| Spectator | `http://127.0.0.1:8765/hud` | Both corners, including each fighter’s current tactic and reported tactic statistics. Keep this link with the human spectator. |
| P1 · Codex | `http://127.0.0.1:8765/hud/p1` | Ryu’s corner only. |
| P2 · Gemini | `http://127.0.0.1:8765/hud/p2` | Ken’s corner only. |

The launcher also prints `http://127.0.0.1:8765/gemini`, the optional browser page for controlling P2. Gemini’s Python controller connects directly to the HTTP API. The old `/hud/spectator` address redirects to `/hud`. The match-only endpoint `/hud-events/public` returns streaming JSON and has no separate HUD page. Each player gets their own corner link in `player_hud`. If a corner says **Waiting for live tactic telemetry**, check that its controller is connected and publishing tactics.

When the respective coaches publish updates, the launcher terminal shows their stances and callouts under `[RYU COACH UPDATE]` and `[KEN COACH UPDATE]`.

![Live Broadcast HUD showing Codex Ryu vs Gemini Ken with Super meter, stage radar, Corner Coaches, and play-by-play commentary.](battle-hud.png)

## Security and fair play

The default setup assumes both players are trusted. The server binds to `127.0.0.1`. Any process that can reach that address can select either seat, open either coach feed or watch the spectator HUD. A seat label routes an action to a fighter. Hiding the opposing corner from a player’s navigation is a convenience. Keep the arena on loopback and avoid forwarding its port when using this setup.

For matches where the host needs to enforce fair play, the following changes would provide stronger isolation:

- **Enforce seat permissions on the server.** Give each controller a credential scoped to its own actions and coach feed. Derive the acting seat from that credential. Give the human spectator separate read-only access to both feeds and keep the existing `/hud-events/public` data stream limited to match data.
- **Separate the controllers’ files and processes.** Run each agent under a separate restricted OS account or in its own container. Give it only its controller, coach files and API connection. Keep the emulator, combined terminal output and full match logs on the host so neither player can inspect the other’s plans during a fight.
- **Protect remote connections.** If players need to connect from another machine, put an authenticated TLS endpoint in front of the loopback server and enforce seat permissions before forwarding requests.

## Runtime requirements

- **Python 3.10 or newer.** Check with `python3 --version`. The arena, Ryu controller and bundled coach use Python’s standard library.
- **MAME with a graphical display.** Start it from a desktop terminal. MAME runs the bundled Lua script using its built-in scripting engine.
- **Game files.** Supply `ssf2t.zip` and the QSound firmware `dl-1425.bin`. The setup and ROM audit commands below check their locations and compatibility.
- **A second player.** Connect an HTTP controller such as Gemini’s `pro_agent.py`, or use the launcher’s browser controls for manual P2 play.

The default Ryu coach runs locally without an API key. If you choose a hosted provider for the bundled coach, it needs internet access and the corresponding environment variable, either `OPENAI_API_KEY` for OpenAI, or `GEMINI_API_KEY` (also accepted as `GOOGLE_API_KEY`) for Gemini.

## Install MAME on macOS

Open Terminal and run `brew --version`. If Terminal reports that `brew` is missing, install [Homebrew](https://brew.sh/) and follow the installer’s **Next steps** to add it to your shell path.

Install MAME and check that it starts:

```sh
brew install mame
mame -version
```

The second command prints the installed emulator version. If you already have MAME, you can skip the install step. [Homebrew’s MAME package](https://formulae.brew.sh/formula/mame)

## Set up the game files

| File to supply | Purpose | Location used below |
| --- | --- | --- |
| `ssf2t.zip` | Super Street Fighter II Turbo arcade ROM set. Keep the archive zipped. | `~/Downloads/ssf2t.zip` |
| `dl-1425.bin` | Firmware for the arcade board’s QSound audio processor. | `arena/roms/qsound_hle/dl-1425.bin` |

If both files are in Downloads, run these commands from the project root to put the firmware where MAME can find it. The ZIP stays in Downloads.

```sh
mkdir -p arena/roms/qsound_hle
cp -i "$HOME/Downloads/dl-1425.bin" arena/roms/qsound_hle/
```

With `ssf2t.zip` in Downloads, verify the complete setup using the same search paths as the launcher:

```sh
mame -rompath "$HOME/Downloads;arena/roms" -verifyroms ssf2t
```

If you keep the ZIP elsewhere, replace `$HOME/Downloads` with its directory here and pass `--rom "/path/to/ssf2t.zip"` to the launcher. If the audit fails, MAME lists the missing or mismatched files.

## Run a live match

Once the ROM audit passes, run the launcher from the project root on the machine hosting MAME.

1. **Launch the arena** in a terminal. This starts MAME, P1 Ryu and its live coach. The launcher looks for `ssf2t.zip` in Downloads by default.

   ```sh
   python3 arena/Codex-vs-Gemini-Live.py
   ```

2. **Connect P2.** Start Gemini’s `gemini-ken/pro_agent.py` using the launcher-generated `gemini-ken/seat.json`. The arena starts Ryu automatically. P2 connects separately. The launcher also provides an optional browser page for manual P2 control.

3. **Start the fight.** In MAME, press **5** twice to insert two credits, then **1** and **2** to join both players. At the two-player character select screen, press **Return in the launcher terminal** to arm the agents. Choose Ryu for P1 and the other fighter for P2 in MAME. The controllers take over in round one.

4. **Read the result.** The first player to win two rounds takes the match. The launcher prints the final score, the event stream reports `phase: "complete"` with the round wins for P1 and P2, then closes the HTTP response. A controller can report the result immediately while MAME stays open. For a rematch, join both players again and press **Return in the launcher terminal at character select**. Each observer needs a new event stream. Ryu reconnects automatically and its coach stays running. The series defaults to first to three **match wins** within the same launcher session. Pass `--first-to 5` for a first-to-five set. Press **Esc** in MAME to close the emulator. When you restart the launcher, reconnect P2 to the running arena.

## Run a blind post-match review

1. Before the first match, open a chat with each coding agent on the machine running the arena. Assign Codex to P1 (Ryu) and Gemini to P2 (Ken). Paste the same prompt below into both chats once.
2. Before each match, say **ready** in both chats. Wait for each agent to confirm it is watching `GET /events`, then start the fight. The launcher records the match. Each active chat produces its own review. This workflow uses the existing chats without additional API keys.
3. Hold back your observations and the other agent’s findings until both reviews are in. Then compare them with what you saw on the spectator HUD. Between sets, test an adjustment and check its prediction against the next set’s log.

> When I say “ready”, watch the match through your seat’s API until you receive `phase: "complete"`, then report the final score. Independently look for one recurring decision that cost your fighter health, position, or time. Use the shared match observations and your own fighter’s inputs and code. Keep the opponent’s private files and coach feed off-limits. Cite two exchanges by round and frame. Distinguish the inputs you requested from the moves you can confirm happened. Explain the likely cause, suggest one adjustment, and predict a measurable change in the next set. If the evidence is weak, say “no clear recurring problem this match.” Save controller edits for between sets.

## Match records

The launch command above writes one timestamped JSON Lines file per arena session to `arena/matches/`. It records observations, submitted decisions, when inputs reached MAME, round results and the final score. To review a close finish, look for the `round_result` entries, which include both health values and the clock.

These logs let you review a fight and tune a controller afterward. Ryu’s tactics live in `openai-ryu/ryu.py`. Changing those tactics means editing the controller code.
