"""Play Super Turbo Ryu on P1 through the live launcher's session directory."""
import argparse
import json
import random
import time
from pathlib import Path


def grounded_combo(normal):
    # After walking forward, the buffered forward can turn this cancel into an uppercut.
    return [(2, f"down {normal}"), (2, "down"), (2, "down forward"), (3, "forward hp"), (12, "down back")]


class RyuStrategy:
    def __init__(self):
        self.round = None
        self.last_fireball = None
        self.guard_frames = 0

    def choose_move(self, state):
        if state["round"] != self.round:
            self.round = state["round"]
            self.last_fireball = None

        ryu, opponent = state["players"]
        gap = abs(ryu["x"] - opponent["x"])
        if opponent.get("dizzy"):
            if ryu["action_state"][0] not in (0, 2, 6):
                return [(2, "")]
            if 145 <= gap <= 170:
                # Deep jumping roundhouse, standing fierce, fierce Hadoken.
                return [(3, "up forward"), (28, ""), (3, "hk"), (18, ""),
                        (2, "hp"), (2, "down"), (2, "down forward"),
                        (3, "forward hp"), (12, "down back")]
            if gap <= 42:
                return grounded_combo("hp")
            return [(4, "forward")]
        if opponent["y"] > ryu["y"] + 12 and gap < 85:
            return [(2, "forward"), (2, "down"), (4, "down forward hp"), (8, "back")]
        if gap <= 35:
            return grounded_combo("mp")
        if gap <= 65:
            return grounded_combo("mk")

        ahead = ryu["health"] > opponent["health"]
        # Recheck frequently during guard so a jump-in can take priority.
        if self.last_fireball is not None:
            elapsed = state["frame"] - self.last_fireball
            if elapsed < self.guard_frames + (12 if ahead else 0):
                return [(4, "down back")]

        if gap < 125:
            if ahead:
                return [(4, "down back")]
            return [(4, "forward"), (4, "down back")]

        self.last_fireball = state["frame"]
        self.guard_frames = random.randint(40, 52)
        return [(2, "down"), (2, "down forward"), (3, "forward hp"), (4, "down back")]


def play(session):
    observation = session / "state.json"
    mailbox = session / "p1-action.json"
    strategy = RyuStrategy()
    next_frame = 0
    while True:
        time.sleep(0.016)
        if not observation.exists():
            continue
        state = json.loads(observation.read_text())
        if state["phase"] == "complete":
            print("Final score", *state["wins"], flush=True)
            return
        if state["phase"] != "fighting" or state["frame"] < next_frame or mailbox.exists():
            continue
        move = strategy.choose_move(state)
        steps = [dict(frames=count, keys=keys.split()) for count, keys in move]
        packet = session / "ryu.tmp"
        packet.write_text(json.dumps(dict(epoch=state["epoch"], steps=steps)))
        packet.replace(mailbox)
        next_frame = state["frame"] + sum(count for count, _ in move)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path)
    play(parser.parse_args().session)
