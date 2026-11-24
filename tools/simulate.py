#!/usr/bin/env python3
"""Play a scripted conversation into a running HEARTH app (real time).

  python3 tools/simulate.py ignored     # Ana & Ben volley, Cy never answered
  python3 tools/simulate.py monologue   # Ben talks 50 s -> wrap-up buzz
  python3 tools/simulate.py deadair     # long silence -> spark (energize)

Seats are driven through the dashboard API, exactly like holding a seat in the
UI, so this exercises the whole loop: engine -> policy -> prompt -> servo/LEDs.
"""
import json
import sys
import time
import urllib.request

BASE = "http://localhost:8000"


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST")
    urllib.request.urlopen(req, timeout=2).read()


def state():
    return json.loads(urllib.request.urlopen(BASE + "/api/state", timeout=2).read())


def say(seat, secs, gap=0.8):
    post("/api/pad", {"seat": seat, "on": True})
    time.sleep(secs)
    post("/api/pad", {"seat": seat, "on": False})
    time.sleep(gap)


SCENARIOS = {
    "ignored": [("goal", "connect")]
    + [("say", 0, 5), ("say", 1, 5), ("say", 3, 2.5)] * 2
    + [("say", 2, 3, 7), ("say", 0, 4), ("say", 1, 4), ("say", 2, 2.5, 7), ("wait", 12)],
    "monologue": [("goal", "decide"), ("say", 0, 3), ("say", 1, 50), ("wait", 3)],
    "deadair": [("goal", "energize"), ("say", 0, 4), ("say", 1, 3), ("say", 2, 3), ("wait", 35)],
}


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "ignored"
    seen = set()
    t0 = time.time()
    for step in SCENARIOS[name]:
        if step[0] == "goal":
            post("/api/goal", {"goal": step[1]})
        elif step[0] == "say":
            say(step[1], step[2], step[3] if len(step) > 3 else 0.8)
        elif step[0] == "wait":
            time.sleep(step[1])
        for e in state()["log"]:
            if (e["id"], e["text"]) not in seen and e["text"] != "…":
                seen.add((e["id"], e["text"]))
                print(f"{time.time() - t0:5.1f}s  {e['kind']:<9} -> {e['who']}: {e['text']}  [{e.get('src')}]")
    s = state()
    print("\nfinal:", {x["name"]: {"share": x["share"], "unheard": x["unheard"], "turns": x["turns"]} for x in s["seats"]})
    print("edges:", [(s["seats"][e["from"]]["name"], s["seats"][e["to"]]["name"], e["n"]) for e in s["edges"]])
    print("learn:", s["learn"])


if __name__ == "__main__":
    main()
