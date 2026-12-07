"""Tiny cached ESI client for the leaderboard pipeline.

Everything ESI tells us that doesn't change often (type groups, names, system classes,
corp member counts) is kept in cache/esi.json so daily runs make only a handful of calls.
"""
import json, os, time, urllib.error, urllib.request

ESI = "https://esi.evetech.net/latest"
UA = "evictions.fyi leaderboard (github.com/notsebtho/evictions-fyi)"
CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache", "esi.json")


def _req(path, body=None, tries=5):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(ESI + path, data=data, headers={"User-Agent": UA, "Content-Type": "application/json"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if i == tries - 1:
                raise
        time.sleep(2 * (i + 1))


class Esi:
    def __init__(self):
        self.c = {"group": {}, "gcat": {}, "name": {}, "sysreg": {}, "conreg": {}, "members": {}}
        if os.path.exists(CACHE):
            saved = json.load(open(CACHE))
            for k in self.c:
                self.c[k].update(saved.get(k, {}))

    def save(self):
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        tmp = CACHE + ".tmp"
        json.dump(self.c, open(tmp, "w"))
        os.replace(tmp, CACHE)

    def group(self, type_id):
        """(group_id, category_id) for a type."""
        k = str(type_id)
        if k not in self.c["group"]:
            t = _req(f"/universe/types/{type_id}/") or {}
            self.c["group"][k] = t.get("group_id", 0)
            if t.get("name"):
                self.c["name"][k] = t["name"]
        g = str(self.c["group"][k])
        if g not in self.c["gcat"]:
            self.c["gcat"][g] = (_req(f"/universe/groups/{g}/") or {}).get("category_id", 0) if g != "0" else 0
        return int(g), self.c["gcat"][g]

    def names(self, ids):
        """Fill names for any ids (types, corps, alliances, systems) not cached yet."""
        missing = sorted({int(i) for i in ids if i and str(i) not in self.c["name"]})
        for i in range(0, len(missing), 900):
            chunk = missing[i:i + 900]
            got = _req("/universe/names/", chunk)
            if got is None:  # one bad id fails the whole batch: fall back to halves
                for half in (chunk[: len(chunk) // 2], chunk[len(chunk) // 2:]):
                    if len(half) == 1:
                        self.c["name"][str(half[0])] = f"#{half[0]}"
                    elif half:
                        self.names(half)
                continue
            for n in got:
                self.c["name"][str(n["id"])] = n["name"]
        return self.c["name"]

    def name(self, i):
        return self.c["name"].get(str(i), f"#{i}")

    def region(self, system_id):
        k = str(system_id)
        if k not in self.c["sysreg"]:
            s = _req(f"/universe/systems/{system_id}/") or {}
            con = str(s.get("constellation_id", 0))
            if s.get("name"):
                self.c["name"][k] = s["name"]
            if con not in self.c["conreg"]:
                self.c["conreg"][con] = (_req(f"/universe/constellations/{con}/") or {}).get("region_id", 0)
            self.c["sysreg"][k] = self.c["conreg"][con]
        return self.c["sysreg"][k]

    def members(self, corp_id, max_age_days=7):
        """Member count of a player corp, refreshed weekly."""
        k = str(corp_id)
        hit = self.c["members"].get(k)
        if not hit or time.time() - hit[1] > max_age_days * 86400:
            c = _req(f"/corporations/{corp_id}/") or {}
            hit = self.c["members"][k] = [c.get("member_count", 0), int(time.time())]
            if c.get("name"):
                self.c["name"][k] = c["name"]
        return hit[0]

    def prices(self):
        """type_id -> ISK, from ESI's market price list (average, else adjusted)."""
        out = {}
        for p in _req("/markets/prices/") or []:
            v = p.get("average_price") or p.get("adjusted_price")
            if v:
                out[p["type_id"]] = v
        return out


# Wormhole regions are 11000001..11000033; their first letter gives the class.
REGION_CLASS = {"A": "C1", "B": "C2", "C": "C3", "D": "C4", "E": "C5", "F": "C6",
                "G": "Thera", "H": "C13", "K": "Drifter"}


def wh_class(esi, system_id):
    reg = esi.region(system_id)
    esi.names([reg])
    return REGION_CLASS.get(esi.name(reg)[:1], "?")
