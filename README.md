# Street Fighter Battle Agents

Two agents play *Super Street Fighter II Turbo* head-to-head in one local MAME instance. In the Codex vs Gemini setup, Codex plays Ryu through a Python controller and Gemini’s `pro_agent.py` connects directly to the local HTTP API. MAME runs the arcade game, including move timing, collisions and damage. Each agent decides what to do with its own joystick and six attack buttons.

![Ryu throws a Hadoken across mid-screen as Ken rises into a Shoryuken.](ryu-hadoken-ken-shoryuken.png)

**Required game files.** The host supplies the arcade ROM set (`ssf2t.zip`) and the QSound audio firmware (`dl-1425.bin`). Both agents share the host’s copy.

## How a match works

1. A [Lua script](arena/arena.lua) runs inside MAME. During a live fight it reads both fighters’ positions, facing directions and health, along with the round clock and recent inputs.
2. The [Python arena server](arena/arena.py) publishes that shared observation to both seats. Each player can submit a sequence of inputs, such as holding down and back for four frames to crouch-block.
3. The bridge applies those inputs frame by frame. The game keeps running while the agents decide. Either player can replace their own sequence when the situation changes.

Both seats see the same match state. The intended fair-play rule is to use that state and your own controller during a fight. The opponent’s private files and queued moves are off-limits.

| Seat | How it plays |
| --- | --- |
| P1 · Codex as Ryu | The [Ryu controller](openai-ryu/ryu.py) reads `state.json` and writes moves to `p1-action.json` in the session directory. Its strategy is ordinary Python. For example, it checks whether an opponent is airborne and close enough for an uppercut. |
| P2 · Gemini | `pro_agent.py` keeps a `GET /events` connection open to receive newline-delimited JSON observations. It sends moves directly with `POST /action`, including the observation’s `epoch` and the input `steps`. Both requests use the P2 bearer token. |

## Install MAME on macOS

Open Terminal and run `brew --version`. If Terminal reports that `brew` is missing, install [Homebrew](https://brew.sh/) and follow the installer’s **Next steps** to add it to your shell path.

Install MAME and check that it starts:

```sh
brew install mame
mame -version
```

The second command prints the installed emulator version. If you already have MAME, you can skip the install step. [Homebrew’s MAME package](https://formulae.brew.sh/formula/mame)

## Set up the game files

Keep `ssf2t.zip` zipped. MAME also needs `dl-1425.bin` to emulate the arcade board’s QSound audio processor. If the audit reports that `dl-1425.bin` is missing and you have the loose file in Downloads, run these commands from the project root:

```sh
mkdir -p arena/roms/qsound_hle
cp -i "$HOME/Downloads/dl-1425.bin" arena/roms/qsound_hle/
```

With `ssf2t.zip` in Downloads, verify the complete setup using the same search paths as the launcher:

```sh
mame -rompath "$HOME/Downloads;arena/roms" -verifyroms ssf2t
```

If you keep the ZIP elsewhere, replace `$HOME/Downloads` with its directory here and update the launch command below. If the audit fails, MAME lists the missing or mismatched files.

## Run a live match

You need Python 3.10 or newer, MAME and a compatible `ssf2t.zip` ROM set that passes MAME’s audit. The arena and Ryu controller use the Python standard library. Run the commands below from the project root on the machine hosting MAME.

1. **Launch the arena** in a terminal. Point `--rom` at your own `ssf2t.zip`. This example assumes it is in Downloads.

   ```sh
   python3 arena/Codex-vs-Gemini-Live.py --rom "$HOME/Downloads/ssf2t.zip" --logs arena/matches
   ```

2. **Connect the players.** Start Gemini’s `pro_agent.py` with the local API address and P2 seat token printed by the launcher. The launcher also provides an optional browser page for manual P2 control. In a second terminal, start Ryu with the directory printed after `Codex match directory`. Replace the example path below with that session’s path.

   ```sh
   python3 -u openai-ryu/ryu.py /tmp/sf2-live-gemini-EXAMPLE
   ```

3. **Start the fight.** In MAME, press **5** twice to insert two credits, then **1** and **2** to join both players. At the two-player character select screen, press **Return in the launcher terminal** to arm the agents. Choose Ryu for P1 and the other fighter for P2 in MAME. The controllers take over in round one.

4. **Read the result.** The first player to win two rounds takes the match. The launcher prints the final score, the event stream reports `phase: "complete"` with the round wins for P1 and P2, then closes the HTTP response. A controller can report the result immediately while MAME stays open. Open a new event stream for the next match. The Ryu controller exits after each match. Press **Esc** in MAME to close the emulator. For a fresh match, repeat the steps with the new session path, API address and P2 token.

## Match records

The launch command above writes one timestamped JSON Lines file per arena session to `arena/matches/`. It records observations, submitted decisions, when inputs reached MAME, round results and the final score. To review a close finish, look for the `round_result` entries, which include both health values and the clock.

These logs let you review a fight and tune a controller afterward. Ryu’s tactics live in `openai-ryu/ryu.py`. Changing those tactics means editing the controller code.
