#!/usr/bin/env python3
"""Keep a rolling window of wormhole killmails from EVE Ref's daily killmail archives.

Source: https://data.everef.net/killmails/YYYY/killmails-YYYY-MM-DD.tar.bz2
        (verbatim ESI killmails; totals.json says how many each day holds)

For each day in the window that is new or has grown since the last run, the archive is
downloaded and every killmail in a wormhole system (31xxxxxx) is reduced to a compact record
in cache/km/YYYY-MM-DD.json. Days older than the window are deleted.

Compact record:
  i  killmail id          t  unix time        s  solar system id     m  moon id (POS)
  v  [ship/structure type, corp, alliance]    n  attacker count
  a  [[corp, alliance, damage], ...] player attacker groups with their total damage (NPCs dropped)
  it [[type, qty], ...]  every item on the mail (fitted, cargo, fuel), destroyed + dropped
  fuel  fuel units in an Upwell fuel bay (flag 172)
  core  1 if a quantum core is installed (flag 180)
  vc    1 if the victim had a pilot (character_id); absent for empty hulls
  svc   number of fitted service modules (flags 164-171)
"""
import calendar, io, json, os, sys, tarfile, time, urllib.request
from datetime import date, timedelta

BASE = "https://data.everef.net/killmails"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "cache", "km")
SEEN = os.path.join(OUT, "seen.v3.json")  # bump the name when the record format changes
WINDOW_DAYS = int(os.environ.get("KM_DAYS", "100"))  # 60 shown + 30 residency lookback + slack
UA = {"User-Agent": "evictions.fyi leaderboard (github.com/notsebtho/evictions-fyi)"}


def get(url):
    for i in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
                return r.read()
        except Exception:
            if i == 4:
                raise
            time.sleep(5 * (i + 1))


def player(corp):
    return bool(corp) and not (1_000_000 <= corp < 2_000_000)  # NPC corps live in 1.0M-2.0M


def compact(km):
    v = km["victim"]
    rec = {
        "i": km["killmail_id"],
        "t": calendar.timegm(time.strptime(km["killmail_time"], "%Y-%m-%dT%H:%M:%SZ")),
        "s": km["solar_system_id"],
        "v": [v.get("ship_type_id", 0), v.get("corporation_id", 0), v.get("alliance_id", 0)],
        "n": len(km.get("attackers", [])),
    }
    if v.get("character_id"):
        rec["vc"] = 1
    if km.get("moon_id"):
        rec["m"] = km["moon_id"]
    dmg = {}
    for a in km.get("attackers", []):
        g = (a.get("corporation_id", 0), a.get("alliance_id", 0))
        if player(g[0]):
            dmg[g] = dmg.get(g, 0) + a.get("damage_done", 0)
    rec["a"] = sorted([c, al, d] for (c, al), d in dmg.items())
    items, fuel, core, svc = {}, 0, 0, 0
    for it in v.get("items", []):
        q = it.get("quantity_destroyed", 0) + it.get("quantity_dropped", 0)
        items[it["item_type_id"]] = items.get(it["item_type_id"], 0) + q
        f = it.get("flag")
        if f == 172:
            fuel += q
        elif f == 180:
            core = 1
        elif 164 <= f <= 171:
            svc += 1
    if items:
        rec["it"] = sorted([t, q] for t, q in items.items())
    if fuel:
        rec["fuel"] = fuel
    if core:
        rec["core"] = 1
    if svc:
        rec["svc"] = svc
    return rec


def fetch_day(day):
    raw = get(f"{BASE}/{day[:4]}/killmails-{day}.tar.bz2")
    out = []
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:bz2") as tf:
        for m in tf:
            if not m.isfile() or not m.name.endswith(".json"):
                continue
            km = json.load(tf.extractfile(m))
            if 31_000_000 <= km.get("solar_system_id", 0) < 32_000_000:
                out.append(compact(km))
    out.sort(key=lambda r: (r["t"], r["i"]))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    seen = json.load(open(SEEN)) if os.path.exists(SEEN) else {}
    totals = json.loads(get(f"{BASE}/totals.json"))
    today = date.today()
    days = [(today - timedelta(d)).isoformat() for d in range(WINDOW_DAYS, -1, -1)]
    for day in days:
        n = totals.get(day.replace("-", ""), 0)
        path = os.path.join(OUT, day + ".json")
        if not n or (seen.get(day) == n and os.path.exists(path)):
            continue
        recs = fetch_day(day)
        tmp = path + ".tmp"
        json.dump(recs, open(tmp, "w"), separators=(",", ":"))
        os.replace(tmp, path)
        seen[day] = n
        json.dump(seen, open(SEEN, "w"))
        print(f"{day}: {n} killmails, {len(recs)} in wormholes", flush=True)
    keep = set(days)
    for fn in os.listdir(OUT):
        if fn.startswith("seen"):
            if os.path.join(OUT, fn) != SEEN:
                os.remove(os.path.join(OUT, fn))
            continue
        if fn.endswith(".json") and fn[:-5] not in keep:
            os.remove(os.path.join(OUT, fn))
            seen.pop(fn[:-5], None)
    json.dump(seen, open(SEEN, "w"))


if __name__ == "__main__":
    sys.exit(main())
