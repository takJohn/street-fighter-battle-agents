"""Play Super Turbo Ryu on P1 through the arena HTTP API."""
import argparse
import json
import random
import signal
import subprocess
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent


def grounded_combo(normal):
    # After walking forward, the buffered forward can turn this cancel into an uppercut.
    return [(2, f"down {normal}"), (2, "down"), (2, "down forward"), (3, "forward hp"), (12, "down back")]


def super_hadouken():
    return [(2, "down"), (2, "down forward"), (2, "forward"), (2, "down"), (2, "down forward"), (3, "forward hp"), (12, "down back")]


def incoming_projectile_dist(state, me):
    best = None
    mx = me["x"]
    for p in state.get("projectiles") or []:
        px, pdir = p["x"], p["direction"]
        if pdir == me.get("facing"):
            continue
        if (pdir == "right" and px <= mx + 20) or (pdir == "left" and px >= mx - 20):
            d = abs(mx - px)
            if best is None or d < best:
                best = d
    return best


class CoachBridge:
    """Hot-reloads openai-ryu/strategy.json from the live LLM Coach and publishes coach_feed.json."""
    def __init__(self, folder):
        self.feed_path = folder / "coach_feed.json"
        self.strat_path = folder / "strategy.json"
        self.strategy = {"stance": "balanced", "aggression": 0.55, "fireball_bias": 0.55, "jump_bias": 0.30, "callout": ""}
        self._mtime = 0.0
        self._last_emit = 0
        self.last_observation = None
        self.close_damage = 0
        self.tactic_stats = {}
        self.active_tactic = None
        self.last_health = None
        self.dx_samples = []
        self.opp_proj_frames = 0
        self.opp_jump_frames = 0

    def record_tactic(self, name):
        self.active_tactic = name
        stats = self.tactic_stats.setdefault(name, dict(name=name, uses=0, net=0))
        stats["uses"] += 1

    def poll_strategy(self):
        try:
            if self.strat_path.is_file():
                mt = self.strat_path.stat().st_mtime
                if mt > self._mtime:
                    self._mtime = mt
                    data = json.loads(self.strat_path.read_text())
                    if isinstance(data, dict) and "stance" in data:
                        self.strategy = data
                        print(f"[RYU COACH UPDATE] stance={data['stance']} | {data.get('callout', '')}", flush=True)
        except (OSError, ValueError):
            pass
        return self.strategy

    def observe(self, state, force=False, close_damage=0):
        observation = (state["round"], state["phase"], state["frame"] if not force else None)
        if observation == self.last_observation:
            return
        if self.last_observation is None or self.last_observation[0] != state["round"] or (
                self.last_observation[1] != "fighting" and state["phase"] == "fighting"):
            self.tactic_stats.clear()
            self.active_tactic = None
            self.last_health = None
            self._last_emit = state["frame"] - 90
        self.last_observation = observation
        self.close_damage += close_damage
        players = state.get("players") or []
        if len(players) < 2:
            return
        ryu, opp = players[0], players[1]
        health = (ryu["health"], opp["health"])
        if self.active_tactic and self.last_health:
            damage_dealt = max(0, self.last_health[1] - health[1])
            damage_taken = max(0, self.last_health[0] - health[0])
            self.tactic_stats[self.active_tactic]["net"] += damage_dealt - damage_taken
        self.last_health = health
        dx = abs(ryu["x"] - opp["x"])
        self.dx_samples.append(dx)
        if incoming_projectile_dist(state, ryu) is not None:
            self.opp_proj_frames += 1
        if opp["y"] > ryu["y"] + 25:
            self.opp_jump_frames += 1
        frame = state.get("frame", 0)
        if not force and (frame - self._last_emit) < 90:
            return
        self._last_emit = frame
        ranked = sorted(self.tactic_stats.values(), key=lambda t: t["net"], reverse=True)
        feed = {
            "active_tactic": self.active_tactic,
            "top_tactics": ranked[:3],
            "worst_tactics": [t for t in reversed(ranked) if t["net"] < 0][:2],
            "frame": frame,
            "round": state.get("round", 0),
            "phase": state.get("phase"),
            "clock": state.get("clock", 99),
            "wins": state.get("wins", [0, 0]),
            "my_hp": ryu["health"],
            "opp_hp": opp["health"],
            "super_meter": ryu.get("super_meter", 0),
            "avg_dx": round(sum(self.dx_samples) / max(1, len(self.dx_samples)), 1),
            "close_damage_taken": self.close_damage,
            "opp_projectiles_seen": self.opp_proj_frames // 10,
            "opp_jumps_seen": self.opp_jump_frames // 15,
        }
        tmp = self.feed_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(feed))
        tmp.replace(self.feed_path)
        self.dx_samples.clear()
        self.close_damage = 0
        self.opp_proj_frames = 0
        self.opp_jump_frames = 0


class RyuStrategy:
    def __init__(self):
        self.round = None
        self.attempted_anti_air = False
        self.last_fireball = None
        self.guard_frames = 0
        self.previous_hp = None
        self.previous_gap = None
        self.block_until = 0

    def observe_hit(self, state):
        ryu, opponent = state["players"]
        gap = abs(ryu["x"] - opponent["x"])
        if self.round != state["round"] or opponent["y"] <= 40:
            self.attempted_anti_air = False
        if self.round != state["round"]:
            self.round = state["round"]
            self.last_fireball = None
            self.block_until = 0
            self.previous_hp = None
        took_close_hit = (self.previous_hp is not None and ryu["health"] < self.previous_hp
                          and min(gap, self.previous_gap) <= 65)
        damage = self.previous_hp - ryu["health"] if took_close_hit else 0
        if damage:
            self.block_until = state["frame"] + 12
        self.previous_hp = ryu["health"]
        self.previous_gap = gap
        return damage

    def choose_move(self, state, coach_strat=None):
        return self.choose_tactic(state, coach_strat)[1]

    def choose_tactic(self, state, coach_strat=None):
        self.observe_hit(state)

        ryu, opponent = state["players"]
        gap = abs(ryu["x"] - opponent["x"])
        stance = (coach_strat or {}).get("stance", "balanced")
        jump_bias = (coach_strat or {}).get("jump_bias", 0.30)
        fb_bias = (coach_strat or {}).get("fireball_bias", 0.55)
        fb_dist = incoming_projectile_dist(state, ryu)

        if opponent.get("dizzy"):
            if ryu["action_state"][0] not in (0, 2, 6):
                return "Wait for dizzy punish", [(2, "")]
            if 145 <= gap <= 170:
                # Deep jumping roundhouse, standing fierce, fierce Hadoken.
                return "Dizzy jump-in combo", [(3, "up forward"), (28, ""), (3, "hk"), (18, ""),
                        (2, "hp"), (2, "down"), (2, "down forward"),
                        (3, "forward hp"), (12, "down back")]
            if gap <= 42:
                return "Dizzy fierce combo", grounded_combo("hp")
            return "Approach dizzy opponent", [(4, "forward")]
        if opponent["y"] > ryu["y"] + 12 and gap < 85:
            if self.attempted_anti_air or ryu["y"] != 40:
                return "Guard jump-in", [(4, "back")]
            self.attempted_anti_air = True
            return "Anti-air uppercut", [(2, "forward"), (2, "down"), (4, "down forward hp"), (8, "back")]
        if state["frame"] < self.block_until and gap <= 85:
            return "Guard close pressure", [(min(4, self.block_until - state["frame"]), "down back")]
        # Leave room to finish both quarter-circles before the projectile arrives.
        if (ryu.get("super_ready") and fb_dist is not None and fb_dist >= 90
                and ryu["y"] == 40 and ryu["action_state"][0] in (0, 2, 6)
                and ryu["health"] < opponent["health"]):
            return "Counter fireball with super", super_hadouken()
        # At long range, check again after a short guard. Even rushdown
        # should respect an approaching fireball once it is too close to jump.
        if gap >= 90 and fb_dist is not None and fb_dist <= 95:
            return "Block projectile", [(3, "down back")]
        if ryu.get("super_ready") and gap >= 90 and opponent["health"] <= 40:
            return "Super Hadoken", super_hadouken()
        if fb_dist is not None and stance == "anti_fireball" and 70 <= fb_dist <= 145 and jump_bias >= 0.45:
            return "Jump over projectile", [(6, "up forward"), (16, "forward"), (8, "hk"), (12, "down back")]
        if gap <= 35:
            return "Close punch combo", grounded_combo("mp")
        if gap <= 65:
            return "Low kick combo", grounded_combo("mk")

        if ryu["health"] < opponent["health"] and fb_dist is None:
            near, far = sorted((ryu["x"], opponent["x"]))
            covered = any(shot["direction"] == ryu["facing"] and near < shot["x"] < far
                          for shot in state.get("projectiles", []))
            if covered:
                return "Advance behind fireball", [(4, "forward")]
            opponent_back = "left" if opponent["facing"] == "right" else "right"
            if gap < 150 and opponent_back in opponent.get("last_inputs", []):
                return "Follow retreat into kick range", [(4, "forward")]

        # A timeout awards the round to the health leader. Use the remaining
        # time to close the gap, even if the coach has called for a turtle.
        if ryu["health"] < opponent["health"] and state.get("clock", 99) <= 30:
            if (state["clock"] > 10 and gap >= 150 and
                    (self.last_fireball is None or state["frame"] - self.last_fireball >= 60)):
                self.last_fireball = state["frame"]
                self.guard_frames = 30
                return "Pressure Hadoken", [(2, "down"), (2, "down forward"), (3, "forward hp")]
            return "Close gap before timeout", [(4, "forward")]

        ahead = ryu["health"] > opponent["health"]
        # Recheck frequently during guard so a jump-in can take priority.
        if self.last_fireball is not None:
            elapsed = state["frame"] - self.last_fireball
            guard_bonus = 12 if ahead else 0
            if stance in ("turtle", "bait_dp"):
                guard_bonus += 14
            elif stance == "rushdown":
                guard_bonus -= 14
            if elapsed < max(18, self.guard_frames + guard_bonus):
                if stance == "rushdown" and gap > 140 and fb_dist is None:
                    return "Advance behind fireball", [(4, "forward")]
                return "Guard after fireball", [(4, "down back")]

        if gap < 125:
            if (ahead and stance != "rushdown") or stance in ("turtle", "bait_dp"):
                return "Hold ground", [(4, "down back")]
            return "Walk and block", [(4, "forward"), (4, "down back")]

        self.last_fireball = state["frame"]
        lo, hi = (30, 42) if (stance == "zoning" or fb_bias >= 0.70) else (40, 52)
        self.guard_frames = random.randint(lo, hi)
        return "Hadoken", [(2, "down"), (2, "down forward"), (3, "forward hp"), (4, "down back")]


def events(url, headers):
    previous = None
    while True:
        try:
            with urlopen(Request(url + "/events", headers=headers), timeout=10) as stream:
                for line in stream:
                    state = json.loads(line)
                    if state["epoch"] != previous:
                        previous = state["epoch"]
                        yield state
        except HTTPError:
            raise
        except (URLError, TimeoutError, ConnectionError, HTTPException):
            pass
        time.sleep(0.25)


def play(seat, coach_folder=ROOT, rematch=False):
    url = seat["url"]
    headers = {"X-Arena-Seat": "p1", "Content-Type": "application/json"}
    strategy = RyuStrategy()
    coach = CoachBridge(coach_folder)
    next_frame = 0
    for state in events(url, headers):
        if state["phase"] == "complete":
            coach.observe(state, force=True)
            print("Final score", *state["wins"], flush=True)
            if not rematch:
                return
            next_frame = 0
            continue
        if state["phase"] == "between_rounds":
            coach.observe(state, force=True)
            continue
        if state["phase"] != "fighting":
            next_frame = 0
            continue
        damage = strategy.observe_hit(state)
        coach.observe(state, close_damage=damage)
        coach_strat = coach.poll_strategy()
        if damage:
            next_frame = state["frame"]
        if state["frame"] < next_frame:
            continue
        name, move = strategy.choose_tactic(state, coach_strat)
        steps = [dict(frames=count, keys=keys.split()) for count, keys in move]
        payload = json.dumps({"epoch": state["epoch"], "steps": steps}).encode()
        try:
            with urlopen(Request(url + "/action", data=payload, headers=headers), timeout=3):
                pass
        except HTTPError as err:
            if err.code != 409:
                raise
            continue
        except (URLError, TimeoutError, ConnectionError, HTTPException):
            # Delivery is uncertain. Never replay an old move.
            next_frame = state["frame"] + sum(count for count, _ in move)
            continue
        coach.record_tactic(name)
        next_frame = state["frame"] + sum(count for count, _ in move)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", nargs="?", type=Path, default=None, help="Session directory (defaults to openai-ryu/seat.json)")
    parser.add_argument("--live-coach", action="store_true", help="Run a local tactical coach for this match")
    parser.add_argument("--rematch", action="store_true", help="Stay running across rematches in a First-to-N set")
    args = parser.parse_args()
    try:
        seat = json.loads((ROOT / "seat.json").read_text())
        sess = Path(seat["session"])
        if not seat.get("url"):
            parser.error("Restart the arena launcher to generate the P1 seat file")
    except (OSError, ValueError, KeyError) as err:
        parser.error(f"Start the arena launcher to generate the P1 seat file ({err})")
    if args.session is not None and args.session.resolve() != sess.resolve():
        parser.error("The session directory does not match the current P1 seat")
    if args.live_coach:
        folder = sess / "ryu-coach"
        folder.mkdir(exist_ok=True)
        cmd = [sys.executable, str(ROOT.parent / "arena" / "coach.py"),
               "--dir", str(folder), "--fighter", "ryu", "--provider", "heuristic"]
        if args.rematch:
            cmd.append("--rematch")
        # Let launcher shutdown run the coach cleanup below.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        with subprocess.Popen(cmd) as coach:
            try:
                play(seat, folder, rematch=args.rematch)
            finally:
                coach.terminate()
    else:
        play(seat, rematch=args.rematch)
