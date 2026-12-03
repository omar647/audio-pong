import argparse
import random
import threading
import time
from collections import deque

from pythonosc import dispatcher, osc_server, udp_client

SKILLS = {
    "easy": dict(speed=2.5, delay=0.30, error=24),
    "medium": dict(speed=4.0, delay=0.18, error=16),
    "hard": dict(speed=7.0, delay=0.08, error=8),
}

parser = argparse.ArgumentParser(description="Pong opponent AI")
parser.add_argument("mode", nargs="?", default="p2", choices=["p1", "p2"])
parser.add_argument("--skill", default="medium", choices=sorted(SKILLS))
parser.add_argument("--host_ip", type=str, default="127.0.0.1")
parser.add_argument("--player_ip", type=str, default="127.0.0.1")
args = parser.parse_args()

ME = 1 if args.mode == "p1" else 2
skill = SKILLS[args.skill]
client = udp_client.SimpleUDPClient(args.host_ip, 5005 if ME == 1 else 5006)

history = deque(maxlen=120)
state = {"game": 0, "error": 0.0, "powerup": 0}


def reroll():
    state["error"] = random.uniform(-skill["error"], skill["error"])


def on_ball(address, x, y):
    history.append((time.time(), x, y))


def on_game(address, g):
    state["game"] = g
    print("> game " + ("on" if g == 1 else "paused"))


def on_hi(address, *a):
    print("> opponent says hi, answering")
    threading.Timer(1.0, lambda: client.send_message("/hi", 0)).start()


def on_powerup(address, n):
    state["powerup"] = n
    if n == ME + 2:
        threading.Timer(random.uniform(1.0, 3.0), lambda: client.send_message("/setbigpaddle", 0)).start()


d = dispatcher.Dispatcher()
d.map("/ball", on_ball)
d.map("/game", on_game)
d.map("/hi", on_hi)
d.map("/powerup", on_powerup)
d.map("/hitpaddle", lambda *a: reroll())
d.map("/ballout", lambda *a: reroll())
d.set_default_handler(lambda *a: None)

server = osc_server.ThreadingOSCUDPServer((args.player_ip, 5007 if ME == 1 else 5008), d)
threading.Thread(target=server.serve_forever, daemon=True).start()
client.send_message("/connect", args.player_ip)
print(f"> AI ({args.skill}) playing as p{ME}")

y = 225.0
while True:
    time.sleep(1 / 60)
    if state["game"] != 1 or len(history) < 2:
        continue
    seen = [h for h in history if h[0] <= time.time() - skill["delay"]]
    if len(seen) < 2:
        continue
    (_, x0, _), (_, x1, y1) = seen[-2], seen[-1]
    coming = (x1 - x0) < 0 if ME == 1 else (x1 - x0) > 0
    target = y1 + state["error"] if coming else 225.0
    step = max(-skill["speed"], min(skill["speed"], target - y))
    y = max(1.0, min(449.0, y + step))
    client.send_message("/setpaddle", int(round(y)))
