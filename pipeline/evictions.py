#!/usr/bin/env python3
"""Find wormhole evictions in cache/km/*.json and write ../leaderboard/data.json.

Definitions (agreed in design, see leaderboard/index.html "How it's counted"):

  Structures   Upwell structures (category 65) and POS control towers (group 365).
               Tower modules, customs offices and deployables are related losses, not structures.
  Groups       A pilot group is its alliance, or its corp if it has none. Holding alliances and
               holding corps listed in parents.json count as their parent group.
  Friendly     A structure kill with no player attacker outside the victim's own group is dropped.
  Siege        Structure kills in one system, split wherever 4+ days pass with no structure kill.
  Residents    Groups seen on killmails in that system (as victim or attacker, Sleeper losses
               included) on 3+ separate days in the 30 days before the siege. The siege's
               attackers are never residents.
  Victim       The structure owner's group. If the owner isn't resident, is a corp with no
               alliance and has 5 or fewer members (a holding corp), the victim is the resident
               group seen on the most days instead, skipping groups that flew with the attackers.
  Event        One victim within one siege. ID: <system id>_<first structure killmail id>.
  Residency only counts killmails of ships: shooting or losing structures doesn't count.
  Losses       The victim's piloted ship losses during the event are 'defended'. Its empty hulls
               (no pilot on the mail) were parked in the structures or a POS forcefield ('hangar').
               Attackers often board dropped hulls and blow them up for insurance: an attacking-side
               loss within an hour after a structure died, shot only by the attacking side, is a
               boarded hull and also counts as 'hangar'.
  Fuel         Counts only on a structure with at least one service module fitted.
  Pods         Capsule losses are listed but never count as defending or as ships inside.
  Eviction     With a citadel, engineering complex or refinery among its structures: any of them had
               fuel, or the victim was resident, or it lost ships (defending or hulls from storage).
               POS towers only (maybe with Metenox drills): only lost ships count, not residency.
               Metenox drills only: never an eviction. Metenox fuel never counts.
               Anything that isn't an eviction is a cleanup.
  Credit       On each structure kill, the group with the most damage. The event goes once to each
               such group (usually one). Other groups on the mails are third parties.
"""
import bisect, glob, json, os, sys, time
from collections import Counter, defaultdict

from esi import Esi, wh_class

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "leaderboard", "data.json")
DAY = 86400
GAP = 4 * DAY
LOOKBACK = 30 * DAY
RESIDENT_DAYS = 3
HOLDING_MAX_MEMBERS = 5
PUBLISH_DAYS = 60
WINDOW_BEFORE, WINDOW_AFTER = 12 * 3600, 6 * 3600  # related losses around the structure kills
HANGAR_WINDOW = 3600  # attacker losses this soon after a structure died, shot by their own side, were boarded hulls

UPWELL_CATEGORY, TOWER_GROUP, METENOX = 65, 365, 81826
CAPSULES = {670, 33328}  # a pod can't defend anything
RELATED_CATEGORIES = {22, 23, 46}  # deployables, starbase modules, orbitals (customs offices)


def player(corp):
    return bool(corp) and not (1_000_000 <= corp < 2_000_000)


def load_parents():
    p = json.load(open(os.path.join(HERE, "parents.json")))
    return ({int(k): v["parent"] for k, v in p.get("alliances", {}).items()},
            {int(k): v["parent"] for k, v in p.get("corporations", {}).items()})


PARENT_ALLY, PARENT_CORP = load_parents()


def gkey(corp, ally):
    """Leaderboard group for a corp/alliance pair, after holding-group roll-up."""
    if ally:
        return PARENT_ALLY.get(ally, f"a{ally}")
    return PARENT_CORP.get(corp, f"c{corp}")


def load_kms():
    recs = []
    for fn in sorted(glob.glob(os.path.join(HERE, "cache", "km", "????-??-??.json"))):
        recs.extend(json.load(open(fn)))
    recs.sort(key=lambda r: (r["t"], r["i"]))
    return recs


def main():
    esi = Esi()
    kms = load_kms()
    if not kms:
        sys.exit("no killmails in cache/km - run killmails.py first")
    now = max(r["t"] for r in kms)

    # Classify every victim type once.
    kind = {}
    for t in {r["v"][0] for r in kms}:
        g, c = esi.group(t)
        kind[t] = "upwell" if c == UPWELL_CATEGORY else "tower" if g == TOWER_GROUP else \
                  "module" if c in RELATED_CATEGORIES else "ship"

    by_sys = defaultdict(list)
    for r in kms:
        by_sys[r["s"]].append(r)
    times = {s: [r["t"] for r in lst] for s, lst in by_sys.items()}

    def window(s, a, b):
        lst = by_sys[s]
        return lst[bisect.bisect_left(times[s], a):bisect.bisect_left(times[s], b)]

    # Structure kills, minus friendly bashes.
    sk = []
    for r in kms:
        if kind[r["v"][0]] not in ("upwell", "tower"):
            continue
        own = gkey(r["v"][1], r["v"][2])
        if not any(gkey(c, a) != own for c, a, _ in r["a"]):
            continue
        sk.append(r)

    # Sieges: per system, split on gaps.
    sieges = []
    for s in sorted({r["s"] for r in sk}):
        cur = []
        for r in (x for x in sk if x["s"] == s):
            if cur and r["t"] - cur[-1]["t"] > GAP:
                sieges.append(cur)
                cur = []
            cur.append(r)
        sieges.append(cur)

    sids = {r["i"] for r in sk}
    events, suggest, co_attack = [], Counter(), Counter()
    for siege in sieges:
        s, start, end = siege[0]["s"], siege[0]["t"], siege[-1]["t"]
        if end < now - (PUBLISH_DAYS + 1) * DAY:
            continue
        atk_keys = {gkey(c, a) for r in siege for c, a, _ in r["a"]}

        days, allies = defaultdict(set), set()
        for r in window(s, start - LOOKBACK, start):
            shooters = {gkey(c, a) for c, a, _ in r["a"]}
            if shooters & atk_keys:
                allies |= shooters  # flew alongside this siege's attackers: not who got evicted
            # Only ship kills and losses show someone living there. Shooting structures doesn't
            # (that's what bashers do), and neither does losing one.
            if kind[r["v"][0]] != "ship":
                continue
            d = r["t"] // DAY
            if player(r["v"][1]):
                days[gkey(r["v"][1], r["v"][2])].add(d)
            for k in shooters:
                days[k].add(d)
        residents = {k: len(v) for k, v in days.items() if len(v) >= RESIDENT_DAYS and k not in atk_keys}
        # A holding corp's structures are pinned on the top resident, but never on a group that
        # flew with the attackers (that's a friend helping, not the one being evicted).
        hosts = {k: n for k, n in residents.items() if k not in allies}
        top_resident = max(hosts, key=hosts.get) if hosts else None

        groups = defaultdict(list)
        for r in siege:
            own = gkey(r["v"][1], r["v"][2])
            victim = own
            if own not in residents and top_resident:
                if own.startswith("c") and esi.members(r["v"][1]) <= HOLDING_MAX_MEMBERS:
                    victim = top_resident
                else:
                    suggest[(own, top_resident)] += 1
            groups[victim].append((r, own))

        for victim, kills in groups.items():
            structs = [r for r, _ in kills]
            owners = sorted({o for _, o in kills})
            a0, a1 = structs[0]["t"], structs[-1]["t"]
            side = set(owners) | {victim}
            # Credit: on each structure, the group that did the most damage. Every other group on
            # the mails is a third party until parents.json ties it to a credited group.
            credited, everyone, atk_corps = set(), set(), set()
            for r in structs:
                dmg = Counter()
                for c, a, d in r["a"]:
                    if gkey(c, a) not in side:
                        dmg[gkey(c, a)] += d
                        everyone.add(gkey(c, a))
                if dmg:
                    credited.add(dmg.most_common(1)[0][0])
            for r in structs:
                for c, a, _ in r["a"]:
                    if gkey(c, a) in credited:
                        atk_corps.add(c)
            third = everyone - credited
            for t in third:
                for g in credited:
                    co_attack[(t, g)] += 1
            rel = Counter()
            rel_kms = []
            for r in window(s, a0 - WINDOW_BEFORE, a1 + WINDOW_AFTER + 1):
                if r["i"] in sids:
                    continue
                k = kind[r["v"][0]]
                vk = gkey(r["v"][1], r["v"][2]) if player(r["v"][1]) else None
                if k == "module":
                    cat = "mod"
                elif r["v"][0] in CAPSULES:
                    cat = "pod"
                elif vk in side:
                    cat = "def" if r.get("vc") else "hng"  # no pilot: an empty hull from storage
                elif vk in everyone:
                    shooters = {gkey(c, a) for c, a, _ in r["a"]}
                    boarded = shooters <= everyone and any(
                        0 <= r["t"] - x["t"] <= HANGAR_WINDOW for x in structs)
                    cat = "brd" if boarded else "att" if vk in credited else "tp"
                else:
                    cat = "oth"
                rel[cat] += 1
                rel_kms.append([r["i"], cat])
            # Citadels, engineering complexes and refineries can be someone's home. A POS or a
            # Metenox on its own can't carry an eviction on fuel or residency.
            homes = [r for r in structs if kind[r["v"][0]] == "upwell" and r["v"][0] != METENOX]
            # Fuel only matters if a service module was fitted to burn it: fuel with no services
            # is a structure that sits in low power and goes abandoned.
            fueled = any(r.get("fuel") and r.get("svc") for r in homes)
            why = [w for w, ok in (("fuel", fueled), ("resident", victim in residents),
                                   ("defended", rel["def"] > 0), ("hangar", rel["hng"] + rel["brd"] > 0)) if ok]
            if homes:
                is_ev = bool(why)
            elif any(kind[r["v"][0]] == "tower" for r in structs):
                is_ev = "defended" in why or "hangar" in why  # POS: someone fought or kept ships there
            else:
                is_ev = False  # only Metenox drills
            events.append({
                "id": f"{s}_{structs[0]['i']}", "sys": s, "t0": a0, "t1": a1,
                "ev": is_ev, "why": why, "victim": victim, "owners": owners,
                "res": sorted(residents, key=residents.get, reverse=True)[:5],
                "st": [[r["i"], r["v"][0], r["t"], r.get("fuel", 0), r.get("core", 0), r.get("svc", 0)]
                       for r in structs],
                "rel": dict(rel), "relk": rel_kms,
                "ac": sorted(atk_corps), "ag": sorted(credited), "tp": sorted(third),
                "_vals": [r["i"] for r in structs], "_rvals": [i for i, _ in rel_kms],
            })

    # ISK values: hull + items at ESI average prices.
    prices = esi.prices()
    byid = {r["i"]: r for r in kms}

    def value(i):
        r = byid[i]
        return prices.get(r["v"][0], 0) + sum(prices.get(t, 0) * q for t, q in r.get("it", []))

    ids, types = set(), set()
    for e in events:
        e["vs"] = round(sum(value(i) for i in e.pop("_vals")))
        e["vr"] = round(sum(value(i) for i in e.pop("_rvals")))
        e["cls"] = wh_class(esi, e["sys"])
        ids.update([e["sys"]] + e["ac"])
        for k in [e["victim"], *e["owners"], *e["res"], *e["ag"], *e["tp"]]:
            ids.add(int(k[1:]))
        types.update(x[1] for x in e["st"])
    esi.names(ids | types)

    events.sort(key=lambda e: e["t1"], reverse=True)
    out = {
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "through": now,
        "events": events,
        "names": {str(i): esi.name(i) for i in sorted(ids | types)},
        "kinds": {str(t): kind[t] for t in types},
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(out, open(OUT, "w"), separators=(",", ":"))
    esi.save()

    ev = sum(e["ev"] for e in events)
    print(f"{len(events)} events ({ev} evictions, {len(events) - ev} cleanups) -> {OUT}")
    lines = [f"- {esi.name(int(o[1:]))} ({o}) -> {esi.name(int(p[1:]))} ({p}): {n} structures"
             for (o, p), n in suggest.most_common() if n >= 2]
    lines += [f"- {esi.name(int(t[1:]))} ({t}) -> {esi.name(int(g[1:]))} ({g}): third party on {n} of their events"
              for (t, g), n in co_attack.most_common() if n >= 2]
    if lines:
        text = "### Possible holding groups\n" + "\n".join(lines) + "\n"
        print(text)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            open(os.environ["GITHUB_STEP_SUMMARY"], "a").write(text)


if __name__ == "__main__":
    main()
