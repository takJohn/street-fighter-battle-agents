"""Two-seat local MAME arena. Python 3.10+, standard library only."""
import argparse
import json
import os
import select
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_ROM = Path.home() / "Downloads/Emulation/tiny-best-set-go/tiny-best-set-go-games/Roms/ARCADE/sf2.zip"
KEYS = "left right up down lp mp hp lk mk hk".split()
BITS = {key: 1 << i for i, key in enumerate(KEYS)}
CHARACTERS = {
    0: "ryu", 1: "ehonda", 2: "blanka", 3: "guile", 4: "ken", 5: "chunli",
    6: "zangief", 7: "dhalsim", 8: "mbison", 9: "sagat", 10: "balrog", 11: "vega",
    12: "cammy", 13: "thawk", 14: "feilong", 15: "deejay", 16: "akuma",
}


def inputs(mask):
    return [key for key, bit in BITS.items() if mask & bit]


def compile_steps(steps, width, facing):
    if not isinstance(steps, list) or len(steps) > width:
        raise ValueError("steps must be a list within the frame horizon")
    forward = facing
    back = "left" if forward == "right" else "right"
    aliases = {"forward": forward, "back": back, "block": back, "jump": "up"}
    masks = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError("each step must be an object")
        frames, keys = step.get("frames"), step.get("keys")
        if type(frames) is not int or not 1 <= frames <= width - len(masks):
            raise ValueError("invalid frame duration")
        if not isinstance(keys, list) or any(type(k) is not str for k in keys):
            raise ValueError("keys must be a list of names")
        keys = {aliases.get(k, k) for k in keys}
        if keys - BITS.keys() or {"left", "right"} <= keys or {"up", "down"} <= keys:
            raise ValueError("unknown key or contradictory directions")
        masks.extend([sum(BITS[k] for k in keys)] * frames)
    return masks + [0] * (width - len(masks))


def observation(line):
    values = line.split()
    frame, epoch, rnd = map(int, values[:3])
    hp_clock, w1, w2 = map(int, values[4:7])
    players = []
    for idx, start in enumerate((7, 14)):
        x, y, hp, face, mode, sub, mask = map(int, values[start:start + 7])
        prior = values[21+idx]
        history = [] if prior=="-" else [inputs(int(m)) for m in prior.split(",")]
        player_data = dict(input_history=history, x=x, y=y, health=hp, facing="right" if face else "left",
                           action_state=[mode, sub], last_inputs=inputs(mask))
        if len(values) >= 25:
            player_data["dizzy"] = values[23 + idx] == "1"
        if len(values) >= 27:
            cid, sup = map(int, values[25 + idx].split(","))
            player_data.update(
                character=CHARACTERS.get(cid, str(cid)) if cid >= 0 else "unknown",
                super_meter=sup,
                super_ready=(sup >= 48),
            )
        players.append(player_data)
    projectiles = []
    if len(values) >= 28 and values[27] != "-":
        for item in values[27].split(","):
            px, py, pdir = map(int, item.split(":"))
            projectiles.append(dict(x=px, y=py, direction="right" if pdir else "left"))
    return dict(frame=frame, epoch=epoch, round=rnd, phase=values[3],
                clock=hp_clock, wins=[w1, w2], players=players, projectiles=projectiles)


class Conflict(Exception):
    pass


class Arena:
    def __init__(self, folder, mode, width, seconds, log):
        self.folder, self.mode, self.width = folder, mode, width
        self.seconds, self.log = seconds, log
        self.tokens = [secrets.token_urlsafe(24) for _ in range(2)]
        self.lock = threading.RLock()
        self.state = {"epoch": 0, "phase": "setup"}
        self.pending = {}
        self.sealed = False
        self.used, self.rounds = 0, 0
        self.live_packets = ["0 0 0 0", "0 0 0 0"]
        self.live_ids = [0, 0]
        self.live_last_epoch = [0, 0]
        self.live_views = {}
        self.generation = 0

    def record(self, event, **data):
        self.log.write(json.dumps(dict(event=event, utc=time.time(), **data)) + "\n")
        self.log.flush()

    def packet(self):
        rows = [self.pending.get(p, [0] * self.width) for p in range(2)]
        target = self.folder / f"cmd-{self.state['epoch']}"
        tmp = target.with_suffix(".tmp")
        tmp.write_text("".join(" ".join(map(str, row)) + "\n" for row in rows))
        tmp.replace(target)

    def refresh(self):
        # Caller holds lock. Lua publishes each observation/receipt with rename.
        for kind, attr in (("used", "used"), ("round", "rounds")):
            while True:
                number = getattr(self, attr) + 1
                path = self.folder / f"{kind}-{number}"
                if not path.exists():
                    break
                raw = path.read_text()
                if kind == "used" and raw == "closed":
                    self.record("window_closed", epoch=number)
                elif kind == "used" and raw.startswith("live "):
                    player, seq, observed, applied = map(int, raw.split()[1:])
                    self.record("input_applied", player=player, command_id=seq,
                                observed_frame=observed, first_input_frame=applied,
                                response_frames=applied-observed)
                    path.unlink()
                elif kind == "used":
                    rows = [list(map(int, s.split())) for s in raw.splitlines()]
                    self.record("dispatch", epoch=number, masks=rows or [[0]*self.width]*2)
                else:
                    frame, rnd, winner, p1, p2, clock, w1, w2 = map(int, raw.split())
                    self.record("round_result", frame=frame, round=rnd, winner=winner,
                                health=[p1,p2], clock=clock, wins=[w1,w2])
                setattr(self, attr, number)
        while True:
            path = self.folder / f"obs-{self.state['epoch'] + 1}"
            if not path.exists():
                break
            previous_phase = self.state["phase"]
            self.state = observation(path.read_text())
            if self.mode == "live":
                path.unlink()
            self.pending.clear()
            self.sealed = False
            self.deadline = time.monotonic() + self.seconds
            frame = self.state["frame"]
            self.state.update(mode=self.mode, horizon=self.width,
                              apply_frame=frame + 1 + (self.width if self.mode=="realtime" else 0))
            if self.mode=="turn":
                self.state["deadline_unix"] = time.time() + self.seconds
            elif self.mode == "live":
                self.state.pop("apply_frame")
                epoch = self.state["epoch"]
                if self.state["phase"] != previous_phase:
                    self.live_views.clear()
                    self.generation = epoch
                if self.state["phase"] == "fighting":
                    self.live_views[epoch] = (frame, [p["facing"] for p in self.state["players"]])
            else:
                self.state["cutoff_frame"] = frame + self.width
            self.record("observation", **self.state)
            if self.state["phase"] == "complete":
                self.record("match_result", wins=self.state["wins"],
                            winner=self.state["wins"].index(max(self.state["wins"]))+1)
        if self.mode=="turn" and self.state["epoch"] and self.state["phase"]!="complete":
            if not self.sealed and (len(self.pending)==2 or time.monotonic()>=self.deadline):
                self.packet()
                (self.folder / f"ready-{self.state['epoch']}").touch()
                self.sealed = True

    def submit(self, player, payload):
        self.refresh()
        epoch = self.state["epoch"]
        if self.mode == "live":
            observed = payload.get("epoch")
            if observed not in self.live_views or observed < self.live_last_epoch[player]:
                raise Conflict("observation expired or superseded")
            frame, facing = self.live_views[observed]
            masks = compile_steps(payload.get("steps"), self.width, facing[player])
            seq = self.live_ids[player] + 1
            row = f"{seq} {self.generation} {frame} " + " ".join(map(str, masks))
            rows = self.live_packets.copy()
            rows[player] = row
            tmp = self.folder / "live-input.tmp"
            tmp.write_text("\n".join(rows))
            tmp.replace(self.folder / "live-input")
            self.live_packets, self.live_ids[player], self.live_last_epoch[player] = rows, seq, observed
            self.record("decision", player=player+1, epoch=observed, command_id=seq,
                        observed_frame=frame, accepted_frame=self.state["frame"], steps=payload["steps"])
            return seq
        if (not epoch or payload.get("epoch") != epoch or self.sealed or
                self.state["phase"]=="complete" or player in self.pending or self.used>=epoch):
            raise Conflict("window closed, stale, or already submitted")
        masks = compile_steps(payload.get("steps"), self.width, self.state["players"][player]["facing"])
        self.pending[player] = masks
        self.record("decision", epoch=epoch, player=player+1, steps=payload["steps"], masks=masks)
        if self.mode=="realtime":
            self.packet()
        self.refresh()


class API(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, value):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        arena = self.server.arena
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if not token or token not in arena.tokens:
            return self.reply(401, {"error":"seat token required"})
        player = arena.tokens.index(token)
        try:
            if self.command=="GET" and self.path=="/state":
                with arena.lock:
                    arena.refresh()
                    value = arena.state.copy()
            elif self.command=="POST" and self.path=="/action":
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 32768:
                    raise ValueError("invalid body length")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or type(data.get("epoch")) is not int:
                    raise ValueError("expected integer epoch and steps")
                with arena.lock:
                    seq = arena.submit(player, data)
                value = {"received":True}
                if seq is not None:
                    value["command_id"] = seq
            else:
                return self.reply(404, {"error":"unknown endpoint"})
        except Conflict as err:
            return self.reply(409, {"error":str(err)})
        except (ValueError, UnicodeError) as err:
            return self.reply(400, {"error":str(err)})
        self.reply(200, value)

    do_GET = do_POST = dispatch


def main(start_player=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rom", type=Path, default=DEFAULT_ROM)
    parser.add_argument("--mame", default=shutil.which("mame") or "/opt/homebrew/bin/mame")
    parser.add_argument("--mode", choices=["turn","realtime","live"], default="turn")
    parser.add_argument("--frames", type=int, default=24)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--external", action="store_true", help="leave both seats for external agents")
    parser.add_argument("--logs", type=Path, default=ROOT / "matches")
    args = parser.parse_args()
    if not 8 <= args.frames <= 240 or not 0 < args.seconds <= 600:
        parser.error("use 8–240 frames and a decision timeout up to 600 seconds")
    rom = args.rom.expanduser().resolve()
    driver = rom.stem
    supported = {"sf2", "ssf2t", "ssf2tu", "ssf2xj", "ssf2xjr1"}
    if driver not in supported or rom.suffix != ".zip" or not rom.is_file():
        parser.error("pass --rom /path/to/sf2.zip or ssf2t.zip")
    if not shutil.which(args.mame):
        parser.error("MAME unavailable. Install with brew install mame or pass --mame PATH")
    base = [args.mame, "-rompath", f"{rom.parent};{ROOT / 'roms'}"]
    if subprocess.run(base + ["-verifyroms", driver]).returncode:
        parser.exit(1, f"MAME could not verify {rom}. See the audit above.\n")
    args.logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-%fZ")
    logpath = args.logs / (stamp + ".jsonl")
    with tempfile.TemporaryDirectory(prefix="sf2-") as d, logpath.open("x") as log:
        folder = Path(d)
        arena = Arena(folder,args.mode,args.frames,args.seconds,log)
        with ThreadingHTTPServer(("127.0.0.1",args.port), API) as http:
            http.arena = arena
            url = f"http://127.0.0.1:{http.server_port}"
            threading.Thread(target=http.serve_forever,daemon=True).start()
            env = dict(os.environ,SF2_SESSION=d,SF2_MODE=args.mode,SF2_FRAMES=str(args.frames))
            arena.record("start", rom=rom.name, mode=args.mode, frames=args.frames, seconds=args.seconds)
            print("API",url,"\nMatch log",logpath,flush=True)
            proc = subprocess.Popen(base + [driver,"-window","-nomaximize","-skip_gameinfo",
                                    "-autoboot_script",str(ROOT/"arena.lua")], env=env,cwd=d)
            bots = []
            try:
                if start_player is not None:
                    bots.append(start_player(http))
                for p,token in enumerate(arena.tokens,1):
                    if args.external:
                        print(f"P{p} seat token: {token}",flush=True)
                    else:
                        bots.append(subprocess.Popen([sys.executable,str(ROOT/"bot.py"),str(p),url],
                                                     env=dict(os.environ,SF2_TOKEN=token)))
                start = time.monotonic()
                while not (folder/"lua-ready").exists():
                    if proc.poll() is not None or time.monotonic()-start>60:
                        raise RuntimeError("Lua did not initialise. Check MAME's console output.")
                    time.sleep(0.05)
                print("In MAME insert two credits (5 twice), start P1 and P2 (1 and 2).")
                input("At TWO-PLAYER character select, press Return HERE to arm both agents: ")
                (folder/"arm").touch()
                print("Choose both fighters in MAME. The agents take control at round one.",flush=True)
                reported_epoch = 0
                watch_input = sys.stdin.isatty()
                while proc.poll() is None:
                    with arena.lock:
                        arena.refresh()
                        finished = arena.state["phase"] == "complete"
                        epoch = arena.state["epoch"]
                        if finished and reported_epoch != epoch:
                            reported_epoch = epoch
                            print("Final score", arena.state["wins"], flush=True)
                            print("MAME is still running. For a rematch, join both players and press Return here at character select. Esc in MAME exits.", flush=True)
                    if finished and watch_input and select.select([sys.stdin], [], [], 0)[0]:
                        if sys.stdin.readline():
                            (folder / f"rearm-{epoch}").touch()
                        else:
                            watch_input = False
                    if any(bot.poll() not in (None,0) for bot in bots):
                        raise RuntimeError("A scripted bot exited unexpectedly")
                    time.sleep(0.05 if finished else 0.003)
                with arena.lock:
                    arena.refresh()
            finally:
                with arena.lock:
                    arena.refresh()
                    if arena.state["phase"]!="complete":
                        arena.record("interrupted",state=arena.state)
                for child in [*bots,proc]:
                    if child.poll() is None:
                        child.terminate()
                    try:
                        child.wait(3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                http.shutdown()

if __name__=="__main__":
    main()
