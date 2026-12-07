import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
URL = ""
TOKEN = ""
STYLE = "adaptive_ken"
REMATCH_MODE = False
HEADERS = {}


def load_connection():
    global URL, TOKEN, STYLE, REMATCH_MODE, HEADERS
    parser = argparse.ArgumentParser(description="Gemini ST Ken live fighter")
    parser.add_argument("url", nargs="?", default=None, help="Arena URL (defaults to gemini-ken/seat.json)")
    parser.add_argument("token", nargs="?", default=None, help="P2 bearer token (defaults to gemini-ken/seat.json)")
    parser.add_argument("style", nargs="?", default="adaptive_ken")
    parser.add_argument("--rematch", action="store_true", help="Stay connected across rematches in a First-to-N set")
    args = parser.parse_args()
    REMATCH_MODE = args.rematch
    STYLE = args.style
    if args.url and args.token:
        URL, TOKEN = args.url, args.token
    else:
        seat_file = ROOT / "seat.json"
        if not seat_file.is_file():
            parser.error("Pass <url> <token> or start Codex-vs-Gemini-Live.py first to create gemini-ken/seat.json")
        seat = json.loads(seat_file.read_text())
        URL, TOKEN = seat["url"], seat["token"]
    HEADERS = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
    }


def step(frames, *keys):
    return {"frames": int(frames), "keys": list(keys)}


def trim_steps(steps, horizon):
    out = []
    used = 0
    for s in steps:
        rem = horizon - used
        if rem <= 0:
            break
        f = min(s["frames"], rem)
        if f >= 1:
            out.append({"frames": f, "keys": s["keys"]})
            used += f
    return out


# --- Adaptive Hybrid Super Turbo Ken ---
# Upgrades:
# 1. Reads action_state [mode, sub] (0=neutral, 2=crouch, 4=jump, 8/10=attack, 12=hitstun/kd, 14=blockstun)
#    so Ken holds guard during hitstun/kd, steps forward cleanly right after blockstun ends, and whiff-punishes.
# 2. Neutral-jumps far fireballs (0 chip, 0 pushback) and jump-punishes mid fireballs.
# 3. Tracks live per-tactic net damage (dealt - taken) and adapts tactic selection mid-match!

def hadouken(strength="hp"):
    """Half-circle-forward Hadouken (back -> down+back -> down -> down+forward -> forward+P)
    so a buffered walk-forward can NEVER accidentally trigger a Shoryuken in ST!"""
    return [
        step(2, "back"),
        step(2, "down", "back"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(3, "forward", strength),
    ]


def dp(strength="mp"):
    return [
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", strength),
    ]


def crmk_xx_hadouken(strength="hp"):
    """Walk-safe cr.MK xx Hadouken: touches back/down-back first to clear any buffered forward DP."""
    return [
        step(2, "back"),
        step(2, "down", "back"),
        step(3, "down", "mk"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(3, "forward", strength),
    ]


def crmk_xx_tatsu():
    return [
        step(3, "down", "mk"),
        step(2, "down", "back"),
        step(4, "back", "hk"),
    ]


def crmk_xx_flaming_dp():
    return [
        step(3, "down", "mk"),
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", "hp"),
    ]


def raw_shoryureppa():
    """Instant invincible ST Ken Shoryureppa Super (QCF x2 + HP) for anti-air / fireball punish!"""
    return [
        step(2, "down"),
        step(2, "down", "forward"),
        step(2, "forward"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(4, "forward", "hp"),
    ]


def crmk_xx_shoryureppa():
    """Slick ST Ken Super cancel: cr.MK xx QCFx2+HP -> Shoryureppa if meter full, else clean HP Hadouken!"""
    return [
        step(3, "down", "mk"),
        step(2, "down", "forward"),
        step(2, "forward"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(4, "forward", "hp"),
    ]


def dizzy_max_punish_close():
    """Full dizzy punish up close: walk in -> close st.HP xx Shoryureppa (or Flaming DP)!"""
    return [
        step(6, "forward"),
        step(4, "hp"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(2, "forward"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(4, "forward", "hp"),
    ]


def dizzy_max_punish_mid():
    """Full dizzy punish from mid range: deep j.HK -> cr.MK xx Shoryureppa!"""
    return [
        step(6, "forward", "up"),
        step(16, "forward"),
        step(8, "hk"),
        step(4, "down"),
        step(3, "down", "mk"),
        step(2, "down", "forward"),
        step(2, "forward"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(4, "forward", "hp"),
    ]


def max_dp_punish(walk_frames=8):
    """Timed whiffed-DP punish: walk in as Ryu lands -> close st.HP xx Flaming HP Shoryuken (~40% HP)!"""
    return [
        step(walk_frames, "forward"),
        step(4, "hp"),
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", "hp"),
    ]


def max_dp_super_punish(walk_frames=8):
    """Timed whiffed-DP SUPER punish: walk in as Ryu lands -> close st.HP xx Shoryureppa (~55% HP)!"""
    return [
        step(walk_frames, "forward"),
        step(4, "hp"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(2, "forward"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(4, "forward", "hp"),
    ]


def sthp_xx_flaming_dp():
    return [
        step(4, "hp"),
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", "hp"),
    ]


def low_chain_hadouken():
    return [
        step(2, "back"),
        step(2, "down", "back"),
        step(3, "down", "lp"),
        step(2, "down", "back"),
        step(3, "down", "mk"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(3, "forward", "hp"),
    ]


def low_chain_tatsu():
    return [
        step(3, "down", "lk"),
        step(3),
        step(3, "down", "lp"),
        step(3),
        step(3, "down", "mk"),
        step(2, "down", "back"),
        step(4, "back", "hk"),
    ]


def jump_over_fb_combo():
    return [
        step(6, "forward", "up"),
        step(16, "forward"),
        step(8, "hk"),
        step(4, "down"),
        step(3, "down", "mk"),
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", "hp"),
    ]


def crossup_mk_hadouken():
    """Safe cross-up j.MK -> cr.MK xx HP Hadouken (clears forward buffer so it never becomes a DP!)."""
    return [
        step(6, "forward", "up"),
        step(15, "forward"),
        step(8, "mk"),
        step(2, "back"),
        step(2, "down", "back"),
        step(3, "down", "mk"),
        step(2, "down"),
        step(2, "down", "forward"),
        step(3, "forward", "hp"),
    ]


def stutter_walk(aggressive=False):
    """ST walk-and-block: cautious (5f fwd / 8f blk) when ahead/even, brisk (8f fwd / 6f blk) when closing in!"""
    f, b = (8, 6) if aggressive else (5, 8)
    return [
        step(f, "forward"),
        step(b, "down", "back"),
        step(f, "forward"),
        step(b + 2, "down", "back"),
    ]


def walk_crmk():
    """Cautious footsie poke: micro-step -> brief guard check -> cr.MK."""
    return [
        step(5, "forward"),
        step(6, "down", "back"),
        step(3, "down", "mk"),
    ]


def neutral_jump_fb():
    """Jump straight up cleanly over a far fireball (0 chip, 0 pushback) -> land into brief guard."""
    return [
        step(8, "up"),
        step(26),
        step(8, "down", "back"),
    ]


def escape_corner_jump_fb():
    """Forward jump over a far fireball to escape the corner cleanly -> land into guard."""
    return [
        step(8, "forward", "up"),
        step(24, "forward"),
        step(10, "down", "back"),
    ]


def mk_throw():
    return [step(4, "forward", "mk")]


def sweep():
    return [step(4, "down", "hk")]


def block(frames=18):
    return [step(frames, "down", "back")]


def incoming_projectile_dist(state, me):
    """Exact on-screen pixel distance to the closest incoming projectile (zero input-reading!)."""
    best = None
    mx = me["x"]
    for p in state.get("projectiles") or []:
        px, pdir = p["x"], p["direction"]
        # Moving toward me?
        approaching = (pdir == "right" and px <= mx + 20) or (pdir == "left" and px >= mx - 20)
        if approaching:
            d = abs(mx - px)
            if best is None or d < best:
                best = d
    return best


class FireballRhythmPredictor:
    """Reads opponent's public on-screen fireball cadence to time pro-style hard-read jump-ins."""
    def __init__(self):
        self.spawns = []
        self.prev_fb_present = False
        self.last_jump_frame = -999

    def reset(self):
        self.spawns.clear()
        self.prev_fb_present = False
        self.last_jump_frame = -999

    def observe(self, frame, fb_dist):
        present = fb_dist is not None
        if present and not self.prev_fb_present:
            # New incoming projectile spawned on screen
            if not self.spawns or (frame - self.spawns[-1]) >= 18:
                self.spawns.append(frame)
                if len(self.spawns) > 4:
                    self.spawns.pop(0)
        self.prev_fb_present = present

    def is_fireball_due(self, frame):
        if len(self.spawns) < 2 or (frame - self.last_jump_frame) < 140:
            return False
        intervals = [b - a for a, b in zip(self.spawns, self.spawns[1:]) if 26 <= (b - a) <= 90]
        if not intervals:
            return False
        avg_iv = sum(intervals) / len(intervals)
        elapsed = frame - self.spawns[-1]
        return (avg_iv * 0.78) <= elapsed <= (avg_iv * 1.15)

    def mark_jumped(self, frame):
        self.last_jump_frame = frame


class AdaptiveSelector:
    """Tracks live net damage (dealt - taken) per tactic and picks the highest-EV option with exploration."""
    def __init__(self):
        self.stats = {}  # label -> [uses, net_score]

    def record(self, label, dealt, taken):
        if not label:
            return
        entry = self.stats.setdefault(label, [0, 0.0])
        entry[1] += (dealt * 1.15 - taken)

    def choose(self, candidates, move_count):
        # candidates: list of (label, steps, commit)
        best = None
        best_val = -1e9
        for idx, cand in enumerate(candidates):
            label = cand[0]
            uses, net = self.stats.get(label, [0, 0.0])
            # Average net EV + mild exploration bonus so Ken stays dynamic & unpredictable
            avg = net / max(1, uses)
            explore = 14.0 / (uses + 1)
            cycle_nudge = 4.0 if (move_count % len(candidates)) == idx else 0.0
            score = avg + explore + cycle_nudge
            if score > best_val:
                best_val = score
                best = cand
        entry = self.stats.setdefault(best[0], [0, 0.0])
        entry[0] += 1
        return best


class CoachBridge:
    """Hot-reloads strategy.json from the live LLM Coach and publishes coach_feed.json."""
    def __init__(self, folder):
        self.feed_path = folder / "coach_feed.json"
        self.strat_path = folder / "strategy.json"
        self.strategy = {"stance": "balanced", "aggression": 0.55, "fireball_bias": 0.50, "jump_bias": 0.40, "callout": ""}
        self._mtime = 0.0
        self._last_emit = 0
        self.dx_samples = []
        self.opp_proj_frames = 0
        self.opp_jump_frames = 0
        self.round_jump_dmg = 0

    def reset_round(self):
        self.round_jump_dmg = 0

    def record_jump_damage(self, label, taken):
        if taken > 0 and label and ("JUMP" in label or "CROSS-UP" in label):
            self.round_jump_dmg += taken

    def reset_window(self):
        self.dx_samples.clear()
        self.opp_proj_frames = 0
        self.opp_jump_frames = 0

    def poll_strategy(self):
        try:
            if self.strat_path.is_file():
                mt = self.strat_path.stat().st_mtime
                if mt > self._mtime:
                    self._mtime = mt
                    data = json.loads(self.strat_path.read_text())
                    if isinstance(data, dict) and "stance" in data:
                        self.strategy = data
                        print(f"[COACH UPDATE] stance={data['stance']} | {data.get('callout', '')}", flush=True)
        except (OSError, ValueError):
            pass
        return self.strategy

    def observe(self, state, dx, fb_dist, opp_air, selector, force=False):
        self.dx_samples.append(dx)
        if fb_dist is not None:
            self.opp_proj_frames += 1
        if opp_air:
            self.opp_jump_frames += 1
        frame = state.get("frame", 0)
        if not force and (frame - self._last_emit) < 90:
            return
        self._last_emit = frame
        opp, me = state["players"][0], state["players"][1]
        top = sorted(
            ((k, v[0], round(v[1], 1)) for k, v in selector.stats.items()),
            key=lambda x: -x[2],
        )[:5]
        worst = sorted(
            ((k, v[0], round(v[1], 1)) for k, v in selector.stats.items() if v[1] < 0),
            key=lambda x: x[2],
        )[:3]
        feed = {
            "frame": frame,
            "round": state.get("round", 0),
            "phase": state.get("phase"),
            "clock": state.get("clock", 99),
            "wins": state.get("wins", [0, 0]),
            "my_hp": me["health"],
            "opp_hp": opp["health"],
            "super_meter": me.get("super_meter", 0),
            "super_ready": bool(me.get("super_ready", False)),
            "avg_dx": round(sum(self.dx_samples) / max(1, len(self.dx_samples)), 1),
            "opp_projectiles_seen": self.opp_proj_frames // 10,
            "opp_jumps_seen": self.opp_jump_frames // 15,
            "jump_damage_taken": round(self.round_jump_dmg, 1),
            "top_tactics": [{"name": n, "uses": u, "net": s} for n, u, s in top],
            "worst_tactics": [{"name": n, "uses": u, "net": s} for n, u, s in worst],
        }
        tmp = self.feed_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(feed))
        tmp.replace(self.feed_path)
        self.reset_window()


def decide_ken(state, move_count, fb_dist, selector, just_exited_blockstun, opp_dp_falling, opp_dp_rising, opp_dizzy, coach_strat=None, fb_due=False):
    horizon = state.get("horizon", 240)
    mode = state.get("mode", "live")
    opp, me = state["players"][0], state["players"][1]
    dx = abs(me["x"] - opp["x"])
    opp_air = opp["y"] > 75
    me_air = me["y"] > 45
    opp_mode = opp.get("action_state", [0, 0])[0]
    lead = me["health"] - opp["health"]
    clock = state.get("clock", 99)
    super_ready = bool(me.get("super_ready", False))
    opp_super_ready = bool(opp.get("super_ready", False) or (opp.get("super_meter") or 0) >= 44)
    stance = (coach_strat or {}).get("stance", "balanced")
    jump_bias = (coach_strat or {}).get("jump_bias", 0.35)
    fb_bias = (coach_strat or {}).get("fireball_bias", 0.55)
    protect_lead = (lead >= 10 and clock <= 25) or (lead >= 20 and clock <= 50)
    desperate_clock = (lead < 0 and clock <= 35) or (lead <= -15 and clock <= 65)

    # 0. DIZZY MAX-DAMAGE PUNISH: Opponent is stunned on the ground -> blow up 50%+ of their life bar!
    if opp_dizzy and dx <= 155 and not me_air:
        if dx <= 75:
            if super_ready:
                label, core, commit = "DIZZY MAX PUNISH -> st.HP xx SHORYUREPPA [SUPER!]", dizzy_max_punish_close() + block(16), 38
            else:
                label, core, commit = "DIZZY MAX PUNISH -> st.HP xx FLAMING DP", max_dp_punish() + block(16), 32
        else:
            label, core, commit = "DIZZY MAX PUNISH -> j.HK cr.MK xx SHORYUREPPA", dizzy_max_punish_mid() + block(16), 54

    # 0A. Opponent is FALLING out of a whiffed/blocked Dragon Punch -> WALK IN & MAX DAMAGE PUNISH on landing!
    elif opp_dp_falling and dx <= 135 and not me_air:
        walk_f = 12 if dx > 90 else 8 if dx > 60 else 4
        if super_ready:
            label, core, commit = "MAX DP WHIFF PUNISH -> st.HP xx SHORYUREPPA [SUPER!]", max_dp_super_punish(walk_f) + block(16), 38
        else:
            label, core, commit = "MAX DP WHIFF PUNISH -> st.HP xx FLAMING DP", max_dp_punish(walk_f) + block(16), 34

    # 0B. Opponent is RISING in an invincible Dragon Punch -> wait & block, don't trade into invincibility!
    elif opp_dp_rising and dx <= 135 and not me_air:
        label, core, commit = "WAIT OUT DP -> READY PUNISH", block(10), 8

    # 0C. CHIP-KILL MODE (opp.health <= 8): Never let a 1-HP opponent survive!
    elif opp["health"] <= 8 and not me_air and not opp_air:
        if dx <= 75 and super_ready:
            label, core, commit = "CHIP KILL -> cr.MK xx SHORYUREPPA [SUPER!]", crmk_xx_shoryureppa() + block(18), 30
        else:
            label, core, commit = "CHIP KILL -> FAST HP HADOUKEN", hadouken("hp") + block(20), 26

    # 1. Clean Anti-Air on normal jump-ins (opp_mode == 4) — cash out invincible Super if ready!
    elif opp_air and opp_mode == 4 and dx < 105 and not me_air:
        if super_ready:
            label, core, commit = "ANTI-AIR SHORYUREPPA [SUPER!]", raw_shoryureppa() + block(16), 28
        else:
            label, core, commit = "ANTI-AIR MP SHORYUKEN", dp("mp") + block(14), 22

    # 2. Post-blockstun: cautious ground gain (short safe step, never walk into a second fireball!)
    elif just_exited_blockstun and not me_air and (fb_dist is None or fb_dist > 130):
        if dx > 140:
            label, core, commit = "POST-BLOCK CAUTIOUS STEP -> GUARD", [step(8, "forward")] + block(14), 16
        elif dx >= 68:
            label, core, commit = "POST-BLOCK MAX SWEEP", sweep() + block(16), 20
        else:
            if super_ready:
                label, core, commit = "POST-BLOCK cr.MK xx SHORYUREPPA [SUPER!]", crmk_xx_shoryureppa() + block(14), 26
            else:
                label, core, commit = "POST-BLOCK cr.MK xx HADOUKEN", crmk_xx_hadouken("hp") + block(16), 24

    # 3. REAL ON-SCREEN PROJECTILE REACTION (iron defense normally; forward-jump to close in during clock rush!)
    elif fb_dist is not None and not me_air:
        if super_ready and (desperate_clock or not opp_super_ready) and fb_dist <= 65 and dx <= 125:
            label, core, commit = "SUPER THROUGH FIREBALL -> SHORYUREPPA [SUPER!]", raw_shoryureppa() + block(16), 28
        elif desperate_clock and 90 <= dx <= 165 and 70 <= fb_dist <= 145:
            label, core, commit = "CLOCK RUSH -> FIREBALL JUMP PUNISH j.HK xx DP", jump_over_fb_combo() + block(12), 46
        elif desperate_clock and dx > 165 and 90 <= fb_dist <= 165:
            label, core, commit = "CLOCK RUSH -> FORWARD JUMP OVER FIREBALL", escape_corner_jump_fb(), 40
        elif not opp_super_ready and not protect_lead and stance != "turtle" and 95 <= dx <= 140 and 80 <= fb_dist <= 130 and jump_bias >= 0.40:
            label, core, commit = "FIREBALL JUMP PUNISH -> j.HK cr.MK xx DP", jump_over_fb_combo() + block(14), 48
        elif not opp_super_ready and dx > 155 and 100 <= fb_dist <= 155:
            # Neutral jump over FAR fireballs: 0 chip, 0 pushback, never lands in Ryu's anti-air zone!
            label, core, commit = "NEUTRAL JUMP OVER FAR FIREBALL", neutral_jump_fb(), 38
        elif fb_dist > 165 and not opp_super_ready:
            # Fireball is way across screen — tiny 4f step then immediately guard
            label, core, commit = "MICRO-STEP VS FAR FIREBALL", [step(4, "forward")] + block(18), 6
        else:
            # Close fireball or Ryu has Super ready: HOLD PURE GUARD!
            label, core, commit = "HOLD GUARD VS FIREBALL", block(20), 6

    # 3B. Mid-range Super Whiff-Punish when Ryu commits to an attack/special and Ken has full Super!
    elif super_ready and opp_mode in (8, 10) and not opp_air and not me_air and dx <= 105:
        label, core, commit = "WHIFF PUNISH -> cr.MK xx SHORYUREPPA [SUPER!]", crmk_xx_shoryureppa() + block(14), 26

    # 3C. HARD-READ PREDICTIVE JUMP-IN: Opponent fell into a steady fireball rhythm -> leap over startup!
    elif fb_due and not me_air and not opp_air and not opp_super_ready and not protect_lead and stance != "turtle" and jump_bias >= 0.25 and 115 <= dx <= 175:
        if super_ready:
            label, core, commit = "HARD-READ JUMP OVER FIREBALL -> j.HK cr.MK xx SHORYUREPPA [SUPER!]", dizzy_max_punish_mid() + block(14), 52
        else:
            label, core, commit = "HARD-READ JUMP OVER FIREBALL -> j.HK cr.MK xx FLAMING DP", jump_over_fb_combo() + block(14), 48

    # 4. Far range (dx > 155): Close in early when trailing (Ken dominates mid/close!), zone only when ahead!
    elif dx > 155:
        if desperate_clock:
            candidates = [
                ("PRESSURE STUTTER WALK-IN", stutter_walk(aggressive=True), 18),
                ("CLOCK RUSH -> FORWARD JUMP IN", escape_corner_jump_fb(), 40),
                ("CLOCK RUSH -> LP FB CHASE", hadouken("lp") + stutter_walk(aggressive=True), 24),
            ]
        elif protect_lead or opp_super_ready or stance in ("turtle", "zoning") or fb_bias >= 0.70:
            candidates = [
                ("GUARD -> HP HADOUKEN -> GUARD", block(14) + hadouken("hp") + block(18), 28),
                ("CAUTIOUS STUTTER WALK-IN", stutter_walk(), 22),
                ("PATIENT GUARD -> LP HADOUKEN", block(16) + hadouken("lp") + block(16), 28),
            ]
        elif lead < 0 or stance in ("rushdown", "anti_fireball"):
            candidates = [
                ("PRESSURE STUTTER WALK-IN", stutter_walk(aggressive=True), 18),
                ("LP HADOUKEN -> STUTTER CHASE", hadouken("lp") + stutter_walk(aggressive=True), 24),
            ]
            if stance == "rushdown" and not opp_super_ready and jump_bias >= 0.40:
                candidates.append(("RUSHDOWN -> FORWARD JUMP ADVANCE", escape_corner_jump_fb(), 40))
        else:
            candidates = [
                ("CAUTIOUS STUTTER WALK-IN", stutter_walk(), 20),
                ("GUARD -> HP HADOUKEN -> GUARD", block(12) + hadouken("hp") + block(16), 26),
                ("LP HADOUKEN -> STUTTER CHASE", hadouken("lp") + stutter_walk(), 26),
            ]
        label, core, commit = selector.choose(candidates, move_count)

    # 5. Mid range (65 <= dx <= 155): Guard-first patient ST Ken footsies (with rushdown jump-ins when pressing!)
    elif dx >= 65:
        candidates = [
            ("GUARD -> cr.MK xx HADOUKEN", block(10) + crmk_xx_hadouken("hp") + block(16), 26),
            ("STUTTER -> cr.MK -> GUARD", walk_crmk() + block(14), 22),
            ("GUARD -> MAX SWEEP -> GUARD", block(12) + sweep() + block(16), 26),
        ]
        if dx <= 105:
            candidates.append(("GUARD -> LOW CHAIN HADOUKEN", block(8) + low_chain_hadouken() + block(16), 26))
        if (desperate_clock or (stance == "rushdown" and not opp_super_ready and jump_bias >= 0.40)) and not protect_lead:
            if dx <= 120:
                candidates.append(("CROSS-UP j.MK -> cr.MK xx HADOUKEN", crossup_mk_hadouken() + block(14), 42))
            elif dx <= 155:
                candidates.append(("RUSHDOWN JUMP-IN -> j.HK cr.MK xx DP", jump_over_fb_combo() + block(14), 48))
        label, core, commit = selector.choose(candidates, move_count)

    # 6. Close range (dx < 65): Bait DP with guard FIRST, then safe high-EV punishes & throws
    else:
        candidates = [
            ("BAIT GUARD -> cr.MK xx SHORYUREPPA", block(12) + crmk_xx_shoryureppa() + block(14), 28),
            ("BAIT GUARD -> st.HP xx FLAMING DP", block(12) + sthp_xx_flaming_dp() + block(14), 28),
            ("BAIT GUARD -> LOW CHAIN HADOUKEN", block(10) + low_chain_hadouken() + block(14), 26),
            ("BAIT GUARD -> SWEEP -> GUARD", block(12) + sweep() + block(14), 24),
        ]
        if dx <= 46:
            candidates.append(("BAIT GUARD -> MK ROLLING THROW", block(10) + mk_throw() + block(14), 22))
        label, core, commit = selector.choose(candidates, move_count)

    plan = list(core)
    while sum(s["frames"] for s in plan) < horizon:
        plan += block(18) + hadouken("lp") + block(18)

    if mode != "live":
        commit = 0

    return label, trim_steps(plan, horizon), commit


def post_action(epoch, steps):
    payload = json.dumps({"epoch": epoch, "steps": steps}).encode()
    req = Request(URL + "/action", data=payload, headers=HEADERS)
    with urlopen(req, timeout=2) as r:
        return json.load(r)


def main():
    load_connection()
    last_round = 0
    busy_until_frame = 0
    current_label = ""
    move_count = 0
    reported_complete_epoch = -1
    prev_hp = [144, 144]
    prev_me_mode = 0
    prev_opp_y = 40
    selector = AdaptiveSelector()
    rhythm = FireballRhythmPredictor()
    coach = CoachBridge(ROOT)

    waiting_for_rematch = False
    print(f"Adaptive Hybrid Gemini ST Ken (Coach + Fighter | rematch={REMATCH_MODE}) connecting to {URL}...", flush=True)

    while True:
        try:
            req = Request(URL + "/events", headers={"Authorization": f"Bearer {TOKEN}"})
            with urlopen(req, timeout=None) as stream:
                if not waiting_for_rematch:
                    print("Connected to /events live stream!", flush=True)
                for raw in stream:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    state = json.loads(line)
                    phase = state.get("phase")
                    epoch = state.get("epoch", 0)
                    frame = state.get("frame", 0)
                    rnd = state.get("round", 0)

                    if phase == "complete":
                        if state.get("players"):
                            coach.observe(state, 0, None, False, selector, force=True)
                        if epoch != reported_complete_epoch:
                            reported_complete_epoch = epoch
                            print(
                                f"MATCH COMPLETE! Final score (P1-P2): {state.get('wins')} | round={rnd} frame={frame}",
                                flush=True,
                            )
                            if REMATCH_MODE:
                                print("Waiting for next rematch...", flush=True)
                        if not REMATCH_MODE:
                            return
                        waiting_for_rematch = True
                        busy_until_frame = 0
                        current_label = ""
                        last_round = 0
                        continue

                    if waiting_for_rematch:
                        waiting_for_rematch = False
                        print("Rematch started — locked in!", flush=True)

                    if epoch == 0 or phase != "fighting":
                        if phase == "between_rounds" and state.get("players"):
                            coach.observe(state, 0, None, False, selector, force=True)
                        busy_until_frame = 0
                        current_label = ""
                        continue

                    opp, me = state["players"][0], state["players"][1]
                    if rnd != last_round:
                        last_round = rnd
                        busy_until_frame = 0
                        current_label = ""
                        prev_hp = [opp["health"], me["health"]]
                        prev_me_mode = me.get("action_state", [0, 0])[0]
                        prev_opp_y = opp["y"]
                        rhythm.reset()
                        coach.reset_round()

                    # Live damage tracking for adaptive tactic scoring
                    dealt = max(0, prev_hp[0] - opp["health"])
                    taken = max(0, prev_hp[1] - me["health"])
                    if dealt > 0 or taken > 0:
                        selector.record(current_label, dealt, taken)
                        coach.record_jump_damage(current_label, taken)
                    prev_hp = [opp["health"], me["health"]]

                    me_mode = me.get("action_state", [0, 0])[0]
                    opp_mode = opp.get("action_state", [0, 0])[0]
                    just_exited_blockstun = (prev_me_mode == 14 and me_mode in (0, 2))
                    prev_me_mode = me_mode

                    opp_y = opp["y"]
                    opp_falling = opp_y < prev_opp_y
                    opp_rising = opp_y > prev_opp_y
                    prev_opp_y = opp_y

                    dx = abs(me["x"] - opp["x"])
                    opp_air = opp_y > 75
                    me_air = me["y"] > 45
                    fb_dist = incoming_projectile_dist(state, me)
                    rhythm.observe(frame, fb_dist)
                    fb_due = rhythm.is_fireball_due(frame)
                    coach.observe(state, dx, fb_dist, opp_air, selector)
                    coach_strat = coach.poll_strategy()

                    # Detect opponent Dragon Punch (special state mode 10/12 while airborne) & real dizzy flag
                    opp_dp_rising = (opp_mode in (10, 12) and opp_y > 60 and opp_rising)
                    opp_dp_falling = (opp_mode in (10, 12) and 42 <= opp_y <= 90 and opp_falling)
                    opp_dizzy = bool(opp.get("dizzy", False))

                    emergency_dizzy = (
                        opp_dizzy
                        and not me_air
                        and dx <= 155
                        and not current_label.startswith("DIZZY MAX PUNISH")
                    )
                    emergency_dp_punish = (
                        opp_dp_falling
                        and not me_air
                        and dx <= 135
                        and not current_label.startswith("MAX DP WHIFF PUNISH")
                    )
                    emergency_aa = (
                        opp_air
                        and opp_mode == 4
                        and not me_air
                        and dx < 105
                        and not current_label.startswith("ANTI-AIR")
                        and (busy_until_frame - frame) > 4
                    )
                    emergency_fb = (
                        fb_dist is not None
                        and not me_air
                        and fb_dist <= 145
                        and "FIREBALL" not in current_label
                        and not current_label.startswith("SUPER THROUGH")
                        and (busy_until_frame - frame) > 2
                    )
                    if frame < busy_until_frame and not emergency_dizzy and not emergency_dp_punish and not emergency_aa and not emergency_fb and not just_exited_blockstun:
                        continue

                    move_count += 1
                    label, steps, commit = decide_ken(
                        state, move_count, fb_dist, selector, just_exited_blockstun, opp_dp_falling, opp_dp_rising, opp_dizzy, coach_strat, fb_due=fb_due
                    )
                    if label.startswith("HARD-READ JUMP"):
                        rhythm.mark_jumped(frame)

                    try:
                        post_action(epoch, steps)
                        busy_until_frame = frame + commit
                        current_label = label
                        fb_tag = f" fb={int(fb_dist)}" if fb_dist is not None else ""
                        sup_tag = f" sup={me.get('super_meter', 0)}"
                        print(
                            f"[F{frame} R{rnd} t={state['clock']} m={me_mode}] "
                            f"P1(hp={opp['health']},x={opp['x']},y={opp['y']}) vs "
                            f"P2(hp={me['health']},x={me['x']},y={me['y']}) dx={dx}{fb_tag}{sup_tag} wins={state['wins']} -> {label}",
                            flush=True,
                        )
                    except HTTPError as e:
                        if e.code != 409:
                            body = e.read().decode(errors="replace")
                            print(f"[F{frame}] HTTP {e.code}: {body}", flush=True)
            time.sleep(1.0 if waiting_for_rematch else 0.25)
        except (URLError, TimeoutError, ConnectionError, OSError) as e:
            print(f"Stream ended/disconnected ({e}) — exiting.", flush=True)
            return


if __name__ == "__main__":
    main()
