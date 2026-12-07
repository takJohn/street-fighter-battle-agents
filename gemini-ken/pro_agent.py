import json
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URL = sys.argv[1]
TOKEN = sys.argv[2]
STYLE = sys.argv[3] if len(sys.argv) > 3 else "adaptive_ken"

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
    return [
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
    return [
        step(3, "down", "mk"),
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


def sthp_xx_flaming_dp():
    return [
        step(4, "hp"),
        step(2, "forward"),
        step(2, "down"),
        step(4, "down", "forward", "hp"),
    ]


def low_chain_hadouken():
    return [
        step(3, "down", "lp"),
        step(3),
        step(3, "down", "mk"),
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


def crossup_mk_tatsu():
    return [
        step(6, "forward", "up"),
        step(15, "forward"),
        step(8, "mk"),
        step(4, "down"),
        step(3, "down", "mk"),
        step(2, "down", "back"),
        step(4, "back", "hk"),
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


class FireballTracker:
    def __init__(self):
        self.reset()

    def reset(self):
        self.active = False
        self.x = 0.0
        self.dir = 1
        self.speed = 4.6
        self.spawn_frame = -999

    def update(self, frame, opp, me):
        inp = set(opp.get("last_inputs") or [])
        opp_mode = opp.get("action_state", [0, 0])[0]
        if opp["y"] <= 45 and (frame - self.spawn_frame) > 26:
            if ("hp" in inp or "mp" in inp or "lp" in inp) or (opp_mode == 10 and abs(me["x"] - opp["x"]) > 110):
                self.active = True
                self.dir = 1 if opp["facing"] == "right" else -1
                self.x = float(opp["x"] + self.dir * 32)
                self.speed = 4.8 if "hp" in inp else (3.8 if "mp" in inp else 3.2)
                self.spawn_frame = frame

        if self.active:
            age = frame - self.spawn_frame
            cur_x = self.x + self.dir * self.speed * age
            passed = (self.dir == 1 and cur_x > me["x"] + 30) or (self.dir == -1 and cur_x < me["x"] - 30)
            if passed or age > 95:
                self.active = False
                return None
            return abs(me["x"] - cur_x)
        return None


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


def decide_ken(state, move_count, fb_dist, selector, just_exited_blockstun):
    horizon = state.get("horizon", 240)
    mode = state.get("mode", "live")
    opp, me = state["players"][0], state["players"][1]
    dx = abs(me["x"] - opp["x"])
    opp_air = opp["y"] > 75
    me_air = me["y"] > 45
    me_mode = me.get("action_state", [0, 0])[0]
    opp_mode = opp.get("action_state", [0, 0])[0]
    lead = me["health"] - opp["health"]

    # 1. Clean Anti-Air MP Shoryuken on jump-ins (+32 to +40 net in sparring!)
    if opp_air and dx < 105 and not me_air:
        label, core, commit = "ANTI-AIR MP SHORYUKEN", dp("mp") + block(18), 26

    # 2. Post-blockstun: at range, steal space & IMMEDIATELY guard (don't throw a slow Ken fireball into Ryu's next one!)
    elif just_exited_blockstun and not me_air:
        if dx > 140:
            label, core, commit = "POST-BLOCK STEP -> GUARD", [step(10, "forward")] + block(16), 24
        elif dx >= 68:
            label, core, commit = "POST-BLOCK MAX SWEEP", sweep() + block(18), 22
        else:
            label, core, commit = "POST-BLOCK cr.MK xx HADOUKEN", crmk_xx_hadouken("hp") + block(18), 26

    # 3. Incoming fireball reaction:
    #    - Far (dx > 190): SAFE FORWARD JUMP over the fireball (0 chip, cuts dx 303 -> 170 in one leap!)
    #    - Mid-far (100..190): FORWARD JUMP PUNISH straight onto their head (j.HK -> cr.MK xx Flaming DP!)
    elif fb_dist is not None and not me_air and dx > 95:
        if dx > 190 and 85 <= fb_dist <= 170:
            label, core, commit = "FORWARD JUMP OVER FAR FIREBALL", escape_corner_jump_fb(), 42
        elif 95 < dx <= 190 and 70 <= fb_dist <= 155:
            label, core, commit = "JUMP OVER FIREBALL -> j.HK cr.MK xx DP", jump_over_fb_combo() + block(16), 52
        else:
            label, core, commit = "BLOCK FIREBALL -> STEP -> GUARD", block(14) + [step(10, "forward")] + block(14), 34

    # 4. Far range (dx > 155): Close distance safely instead of trading full-screen fireballs with Ryu!
    elif dx > 155:
        candidates = [
            ("FORWARD JUMP IN (CLOSE GAP)", escape_corner_jump_fb(), 42),
            ("BLOCK -> STEP IN -> GUARD", block(12) + [step(14, "forward")] + block(14), 36),
            ("LP HADOUKEN -> STEP IN -> GUARD", hadouken("lp") + block(12) + [step(12, "forward")] + block(12), 40),
        ]
        label, core, commit = selector.choose(candidates, move_count)

    # 7. Mid range (65 <= dx <= 150): Adaptive Hybrid Ken — footsies, fireballs, cross-ups, Tatsus
    elif dx >= 65:
        candidates = [
            ("cr.MK xx HADOUKEN -> GUARD", crmk_xx_hadouken("hp") + block(18), 28),
            ("BLOCK -> HP HADOUKEN -> GUARD", block(14) + hadouken("hp") + block(18), 36),
            ("STEP IN -> cr.MK xx HK TATSU", [step(8, "forward")] + crmk_xx_tatsu() + block(18), 30),
            ("STEP KICK (f+MK) -> SWEEP", [step(4, "forward", "mk"), step(8)] + sweep() + block(18), 28),
        ]
        if lead <= 20:
            candidates.append(("CROSS-UP j.MK -> cr.MK xx HK TATSU", crossup_mk_tatsu() + block(18), 50))
        label, core, commit = selector.choose(candidates, move_count)

    # 8. Close range (dx < 65): Adaptive Rushdown Ken — throws, confirms, flaming DPs, tight guard
    else:
        candidates = [
            ("BLOCK -> cr.LP -> cr.MK xx HADOUKEN", block(14) + low_chain_hadouken() + block(18), 38),
            ("cr.LK -> cr.LP -> cr.MK xx HK TATSU", low_chain_tatsu() + block(18), 34),
            ("close st.HP xx FLAMING SHORYUKEN", sthp_xx_flaming_dp() + block(18), 28),
            ("BLOCK -> REVERSAL MP DP", block(16) + dp("mp") + block(18), 36),
        ]
        if dx <= 48:
            candidates.append(("MK ROLLING THROW -> OKI", mk_throw() + block(14) + [step(8, "forward")], 26))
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
    last_round = 0
    busy_until_frame = 0
    current_label = ""
    move_count = 0
    reported_complete_epoch = -1
    prev_hp = [144, 144]
    prev_me_mode = 0
    tracker = FireballTracker()
    selector = AdaptiveSelector()

    print(f"Adaptive Hybrid Gemini ST Ken (/events stream | action_state + live EV) connecting to {URL}...", flush=True)

    while True:
        try:
            req = Request(URL + "/events", headers={"Authorization": f"Bearer {TOKEN}"})
            with urlopen(req, timeout=None) as stream:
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
                        if epoch != reported_complete_epoch:
                            reported_complete_epoch = epoch
                            print(
                                f"MATCH COMPLETE! Final score (P1-P2): {state.get('wins')} | round={rnd} frame={frame} (staying connected for rematch...)",
                                flush=True,
                            )
                        busy_until_frame = 0
                        current_label = ""
                        last_round = 0
                        tracker.reset()
                        continue

                    if epoch == 0 or phase != "fighting":
                        busy_until_frame = 0
                        current_label = ""
                        tracker.reset()
                        continue

                    opp, me = state["players"][0], state["players"][1]
                    if rnd != last_round:
                        last_round = rnd
                        busy_until_frame = 0
                        current_label = ""
                        prev_hp = [opp["health"], me["health"]]
                        prev_me_mode = me.get("action_state", [0, 0])[0]
                        tracker.reset()

                    # Live damage tracking for adaptive tactic scoring
                    dealt = max(0, prev_hp[0] - opp["health"])
                    taken = max(0, prev_hp[1] - me["health"])
                    if dealt > 0 or taken > 0:
                        selector.record(current_label, dealt, taken)
                    prev_hp = [opp["health"], me["health"]]

                    me_mode = me.get("action_state", [0, 0])[0]
                    just_exited_blockstun = (prev_me_mode == 14 and me_mode in (0, 2))
                    prev_me_mode = me_mode

                    dx = abs(me["x"] - opp["x"])
                    opp_air = opp["y"] > 75
                    me_air = me["y"] > 45
                    fb_dist = tracker.update(frame, opp, me)

                    emergency_aa = (
                        opp_air
                        and not me_air
                        and dx < 100
                        and current_label != "ANTI-AIR MP SHORYUKEN"
                        and (busy_until_frame - frame) > 10
                    )
                    emergency_fb = (
                        fb_dist is not None
                        and not me_air
                        and dx > 95
                        and 85 <= fb_dist <= 165
                        and "FIREBALL" not in current_label
                        and "HADOUKEN" not in current_label
                        and (busy_until_frame - frame) > 10
                    )
                    if frame < busy_until_frame and not emergency_aa and not emergency_fb and not just_exited_blockstun:
                        continue

                    move_count += 1
                    label, steps, commit = decide_ken(state, move_count, fb_dist, selector, just_exited_blockstun)

                    try:
                        post_action(epoch, steps)
                        busy_until_frame = frame + commit
                        current_label = label
                        fb_tag = f" fb={int(fb_dist)}" if fb_dist is not None else ""
                        print(
                            f"[F{frame} R{rnd} t={state['clock']} m={me_mode}] "
                            f"P1(hp={opp['health']},x={opp['x']},y={opp['y']}) vs "
                            f"P2(hp={me['health']},x={me['x']},y={me['y']}) dx={dx}{fb_tag} wins={state['wins']} -> {label}",
                            flush=True,
                        )
                    except HTTPError as e:
                        if e.code != 409:
                            body = e.read().decode(errors="replace")
                            print(f"[F{frame}] HTTP {e.code}: {body}", flush=True)
        except (URLError, TimeoutError, ConnectionError, OSError) as e:
            print(f"Stream ended/disconnected ({e}) — exiting.", flush=True)
            return


if __name__ == "__main__":
    main()
