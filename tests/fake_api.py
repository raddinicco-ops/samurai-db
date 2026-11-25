"""Finta API-Football per i test: genera payload con la stessa struttura della v3.
I risultati sono simulati con un processo di Poisson a forze note (solo per verificare
che pipeline e modelli funzionino; non sono dati reali e non vanno mai nel DB vero)."""
from __future__ import annotations

import datetime as dt
import itertools
import json
from urllib.parse import parse_qs, urlparse

import numpy as np

LEAGUES = {98: ("J1 League", "J1"), 99: ("J2 League", "J2"), 102: ("Emperor Cup", "EC")}
YEARS = (2022, 2023, 2024)


class FakeResponse:
    def __init__(self, data, remaining=99):
        self.status_code = 200
        self._data = data
        self.headers = {"x-ratelimit-requests-remaining": str(remaining)}
        self.text = json.dumps(data)

    def json(self):
        return self._data


class FakeWorld:
    def __init__(self, teams_per_league=10, seed=7, now=dt.datetime(2024, 12, 20, tzinfo=dt.timezone.utc)):
        rng = np.random.default_rng(seed)
        self.rng = rng
        self.now = now
        self.teams = {}
        tid = 1000
        for lid in (98, 99):
            for k in range(teams_per_league):
                tid += 1
                base = 0.25 if lid == 98 else -0.15
                self.teams[tid] = {"id": tid, "name": f"{LEAGUES[lid][1]} Club {k + 1}", "league": lid,
                                   "att": base + rng.normal(0, 0.25), "def": -base + rng.normal(0, 0.2)}
        self.home_adv = 0.25
        self.fixtures = {}  # id -> full item
        self.by_season = {}
        fid = 500000
        for year in YEARS:
            for lid in (98, 99):
                ids = [t for t, v in self.teams.items() if v["league"] == lid]
                pairs = list(itertools.permutations(ids, 2))
                rng.shuffle(pairs)
                start = dt.datetime(year, 2, 20, 5, 0, tzinfo=dt.timezone.utc)
                per_round = len(ids) // 2
                lst = []
                for i, (h, a) in enumerate(pairs):
                    fid += 1
                    ko = start + dt.timedelta(days=7 * (i // per_round), hours=int(rng.integers(0, 3)))
                    lst.append(self._fixture(fid, lid, year, h, a, ko, f"Regular Season - {i // per_round + 1}"))
                self.by_season[(lid, year)] = lst
            # coppa: 8 partite tra squadre miste + una a eliminazione diretta con rigori
            lst = []
            all_ids = list(self.teams)
            rng.shuffle(all_ids)
            for i in range(8):
                fid += 1
                ko = dt.datetime(year, 9, 1, 6, tzinfo=dt.timezone.utc) + dt.timedelta(days=i)
                lst.append(self._fixture(fid, 102, year, all_ids[2 * i], all_ids[2 * i + 1], ko, "Round of 16", cup=True))
            self.by_season[(102, year)] = lst

    def _fixture(self, fid, lid, year, h, a, ko, rnd, cup=False):
        th, ta = self.teams[h], self.teams[a]
        played = ko < self.now - dt.timedelta(hours=3)
        item = {
            "fixture": {"id": fid, "referee": "Taro Yamada, Japan", "timezone": "UTC", "date": ko.isoformat(),
                        "venue": {"id": 9000 + h, "name": f"Stadium {h}", "city": "Tokyo"},
                        "status": {"long": "", "short": "NS", "elapsed": None, "extra": None}},
            "league": {"id": lid, "name": LEAGUES[lid][0], "country": "Japan", "season": year, "round": rnd},
            "teams": {"home": {"id": h, "name": th["name"], "logo": None, "winner": None},
                      "away": {"id": a, "name": ta["name"], "logo": None, "winner": None}},
            "goals": {"home": None, "away": None},
            "score": {k: {"home": None, "away": None} for k in ("halftime", "fulltime", "extratime", "penalty")},
        }
        if played:
            lh = np.exp(0.15 + (0 if cup else self.home_adv) + th["att"] + ta["def"])
            la = np.exp(0.15 + ta["att"] + th["def"])
            gh, ga = int(self.rng.poisson(lh)), int(self.rng.poisson(la))
            hh, ha = int(self.rng.binomial(gh, 0.44)), int(self.rng.binomial(ga, 0.44))
            item["goals"] = {"home": gh, "away": ga}
            item["score"]["halftime"] = {"home": hh, "away": ha}
            item["score"]["fulltime"] = {"home": gh, "away": ga}
            item["fixture"]["status"] = {"long": "Match Finished", "short": "FT", "elapsed": 90, "extra": 4}
            if cup and gh == ga:
                ph, pa = (5, 4) if self.rng.random() < 0.5 else (3, 4)
                item["score"]["extratime"] = {"home": 0, "away": 0}
                item["score"]["penalty"] = {"home": ph, "away": pa}
                item["fixture"]["status"]["short"] = "PEN"
                item["teams"]["home"]["winner"] = ph > pa
                item["teams"]["away"]["winner"] = pa > ph
            elif gh != ga:
                item["teams"]["home"]["winner"] = gh > ga
                item["teams"]["away"]["winner"] = ga > gh
            item["_details"] = self._details(item, lh, la)
        self.fixtures[fid] = item
        return item

    def _details(self, item, lh, la):
        rng = self.rng
        h, a = item["teams"]["home"], item["teams"]["away"]
        gh, ga = item["goals"]["home"], item["goals"]["away"]

        def squad(t):
            return [{"id": t["id"] * 100 + n, "name": f"Player {t['id']}-{n}", "number": n,
                     "pos": "G" if n == 1 else "D" if n <= 5 else "M" if n <= 8 else "F",
                     "grid": f"{1 if n == 1 else 2 if n <= 5 else 3 if n <= 8 else 4}:1"} for n in range(1, 17)]
        sh, sa = squad(h), squad(a)
        events = []
        for t, g, sq in ((h, gh, sh), (a, ga, sa)):
            for _ in range(g):
                events.append({"time": {"elapsed": int(rng.integers(1, 90)), "extra": None},
                               "team": {"id": t["id"]}, "player": {"id": sq[9]["id"], "name": sq[9]["name"]},
                               "assist": {"id": sq[7]["id"], "name": sq[7]["name"]}, "type": "Goal",
                               "detail": "Normal Goal", "comments": None})
            events.append({"time": {"elapsed": 60, "extra": None}, "team": {"id": t["id"]},
                           "player": {"id": sq[10]["id"], "name": sq[10]["name"]},
                           "assist": {"id": sq[11]["id"], "name": sq[11]["name"]}, "type": "subst",
                           "detail": "Substitution 1", "comments": None})
        events.sort(key=lambda e: e["time"]["elapsed"])

        def stats(lam_for, lam_against):
            shots = int(rng.poisson(6 + 4 * lam_for))
            sot = min(shots, int(rng.poisson(1.5 + 2 * lam_for)))
            return [{"type": "Shots on Goal", "value": sot}, {"type": "Shots off Goal", "value": shots - sot},
                    {"type": "Total Shots", "value": shots}, {"type": "Corner Kicks", "value": int(rng.poisson(4 + lam_for))},
                    {"type": "Fouls", "value": int(rng.poisson(12))}, {"type": "Yellow Cards", "value": int(rng.poisson(1.6)) or None},
                    {"type": "Red Cards", "value": None}, {"type": "Ball Possession", "value": f"{int(50 + 10 * (lam_for - lam_against))}%"},
                    {"type": "expected_goals", "value": f"{lam_for:.2f}"}, {"type": "Unknown Stat", "value": 3}]
        lineups = [{"team": {"id": t["id"]}, "coach": {"id": t["id"] + 7, "name": f"Coach {t['id']}"},
                    "formation": "4-3-3", "startXI": [{"player": p} for p in sq[:11]],
                    "substitutes": [{"player": p} for p in sq[11:]]} for t, sq in ((h, sh), (a, sa))]
        players = [{"team": {"id": t["id"]}, "players": [
            {"player": {"id": p["id"], "name": p["name"]},
             "statistics": [{"games": {"minutes": 90 if p["number"] <= 11 else 30, "number": p["number"], "position": p["pos"],
                                       "rating": "7.1", "captain": p["number"] == 4, "substitute": p["number"] > 11},
                             "goals": {"total": None, "conceded": 0, "assists": None, "saves": None},
                             "shots": {"total": 1, "on": 0}, "passes": {"total": 30, "key": 1, "accuracy": "80"},
                             "cards": {"yellow": 0, "red": 0}, "penalty": {"won": None, "commited": None}}]}
            for p in sq]} for t, sq in ((h, sh), (a, sa))]
        return {"events": events, "lineups": lineups,
                "statistics": [{"team": {"id": h["id"]}, "statistics": stats(lh, la)},
                               {"team": {"id": a["id"]}, "statistics": stats(la, lh)}],
                "players": players}

    # -- API ---------------------------------------------------------------
    def handle(self, endpoint, params):
        def wrap(resp, paging=(1, 1)):
            return {"get": endpoint, "parameters": params, "errors": [], "results": len(resp),
                    "paging": {"current": paging[0], "total": paging[1]}, "response": resp}
        if endpoint == "leagues":
            out = []
            for lid, (name, _) in LEAGUES.items():
                out.append({"league": {"id": lid, "name": name, "type": "League"}, "country": {"name": "Japan"},
                            "seasons": [{"year": y, "start": f"{y}-02-20", "end": f"{y}-12-10", "current": y == YEARS[-1],
                                         "coverage": {"fixtures": {"events": True, "lineups": True,
                                                                   "statistics_fixtures": True, "statistics_players": True},
                                                      "standings": lid != 102, "odds": True}} for y in YEARS]})
            out.append({"league": {"id": 101, "name": "J-League Cup"}, "seasons": [{"year": 2024}]})
            return wrap(out)
        if endpoint == "fixtures" and "ids" in params:
            out = []
            for fid in str(params["ids"]).split("-"):
                it = dict(self.fixtures[int(fid)])
                det = it.pop("_details", None)
                if det:
                    it.update(det)
                else:
                    it.update({"events": [], "lineups": [], "statistics": [], "players": []})
                out.append(it)
            return wrap(out)
        if endpoint == "fixtures":
            lst = self.by_season[(int(params["league"]), int(params["season"]))]
            return wrap([{k: v for k, v in it.items() if k != "_details"} for it in lst])
        if endpoint == "standings":
            return wrap([{"league": {"standings": [[{"rank": i + 1, "team": {"id": t, "name": self.teams[t]["name"]},
                                                     "points": 30 - i, "group": "J1", "form": "WWDLW",
                                                     "all": {"played": 18, "win": 9, "draw": 3, "lose": 6,
                                                             "goals": {"for": 25, "against": 20}}}
                                                    for i, t in enumerate(t for t, v in self.teams.items()
                                                                          if v["league"] == int(params["league"]))]]}}])
        if endpoint in ("odds", "injuries", "transfers"):
            return wrap([])
        raise AssertionError(f"endpoint non previsto {endpoint}")


class FakeSession:
    def __init__(self, world: FakeWorld):
        self.world = world
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        endpoint = urlparse(url).path.strip("/").split("/")[-1]
        self.calls.append((endpoint, dict(params or {})))
        return FakeResponse(self.world.handle(endpoint, dict(params or {})))
