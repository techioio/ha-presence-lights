#!/usr/bin/env python3
"""Presence Lights - Home Assistant add-on.

Records light activity into a local SQLite database and replays a recent real
day (for the current weekday, with per-event time jitter) to simulate that
someone is home while you are away.
"""
import asyncio
import json
import os
import random
import signal
import time
from datetime import datetime, timedelta
from pathlib import Path

import aiohttp
from aiohttp import web

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

DATA_DIR = Path("/data")
DB_PATH = DATA_DIR / "presence.db"
STATE_PATH = DATA_DIR / "state.json"
OPTIONS_PATH = DATA_DIR / "options.json"
STATIC_DIR = Path(__file__).parent / "static"

SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
WS_URL = "ws://supervisor/core/websocket"
API_BASE = "http://supervisor/core/api"

AWAY_ON = {"on", "away", "not_home", "true", "1"}
HOME_ON = {"off", "home", "false", "0"}


def log(*a):
    print(f"[{datetime.now().strftime('%H:%M:%S')}]", *a, flush=True)


# ---------------------------------------------------------------------------
# SQLite (accessed off the event loop via run_in_executor)
# ---------------------------------------------------------------------------
import sqlite3


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._init()

    def _conn(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    def _init(self):
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY,
                    ts REAL, cal_date TEXT, dow INTEGER, tod INTEGER,
                    entity_id TEXT, on_state INTEGER, brightness INTEGER,
                    color_temp INTEGER, rgb TEXT, domain TEXT)"""
            )
            c.execute("CREATE INDEX IF NOT EXISTS ix_dow ON events(dow, cal_date)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_ent ON events(entity_id)")

    def insert(self, row):
        with self._conn() as c:
            c.execute(
                """INSERT INTO events(ts,cal_date,dow,tod,entity_id,on_state,
                   brightness,color_temp,rgb,domain)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                row,
            )

    def prune(self, keep_days):
        cutoff = time.time() - keep_days * 86400
        with self._conn() as c:
            c.execute("DELETE FROM events WHERE ts < ?", (cutoff,))

    def stats(self):
        with self._conn() as c:
            total = c.execute("SELECT COUNT(*) n FROM events").fetchone()["n"]
            ents = c.execute(
                "SELECT COUNT(DISTINCT entity_id) n FROM events"
            ).fetchone()["n"]
            days = c.execute(
                "SELECT COUNT(DISTINCT cal_date) n FROM events"
            ).fetchone()["n"]
            first = c.execute("SELECT MIN(ts) t FROM events").fetchone()["t"]
            return {
                "events": total,
                "entities_seen": ents,
                "days_covered": days,
                "oldest_ts": first,
            }

    def pick_source_date(self, dow, min_events):
        """Most recent calendar date for this weekday with enough events."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT cal_date, COUNT(*) n FROM events WHERE dow=? "
                "GROUP BY cal_date ORDER BY cal_date DESC",
                (dow,),
            ).fetchall()
            for r in rows:
                if r["n"] >= max(1, min_events):
                    return r["cal_date"]
            # fallback: richest day overall
            r = c.execute(
                "SELECT cal_date FROM events GROUP BY cal_date "
                "ORDER BY COUNT(*) DESC LIMIT 1"
            ).fetchone()
            return r["cal_date"] if r else None

    def day_events(self, cal_date):
        with self._conn() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT tod,entity_id,on_state,brightness,color_temp,rgb,domain "
                    "FROM events WHERE cal_date=? ORDER BY tod, id",
                    (cal_date,),
                ).fetchall()
            ]


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------
class App:
    def __init__(self):
        self.opts = self._load_options()
        self.store = Store(DB_PATH)
        self.session: aiohttp.ClientSession = None
        self.tz = None
        self.watched = set()
        self.state = self._load_state()
        self._sim_task = None
        self._player_touched = set()  # entities the simulator switched on
        self._stop = asyncio.Event()

    # -- config / persisted state ------------------------------------------
    def _load_options(self):
        try:
            o = json.loads(OPTIONS_PATH.read_text())
        except Exception:
            o = {}
        o.setdefault("record_days", 14)
        o.setdefault("entities", [])
        o.setdefault("include_switches", False)
        o.setdefault("jitter_minutes", 15)
        o.setdefault("min_events_per_day", 2)
        o.setdefault("away_entity", "")
        o.setdefault("restore_off_on_stop", True)
        return o

    def _load_state(self):
        try:
            s = json.loads(STATE_PATH.read_text())
        except Exception:
            s = {}
        s.setdefault("recording", True)
        s.setdefault("simulating", False)
        return s

    def _save_state(self):
        STATE_PATH.write_text(json.dumps(self.state))

    # -- time helpers ------------------------------------------------------
    def now_local(self):
        return datetime.now(self.tz) if self.tz else datetime.now()

    def tod_dow(self, dt=None):
        dt = dt or self.now_local()
        tod = dt.hour * 3600 + dt.minute * 60 + dt.second
        return tod, dt.weekday()

    # -- HA REST -----------------------------------------------------------
    async def _hdr(self):
        return {"Authorization": f"Bearer {SUPERVISOR_TOKEN}"}

    async def ha_get(self, path):
        async with self.session.get(
            f"{API_BASE}{path}", headers=await self._hdr()
        ) as r:
            return await r.json()

    async def call_service(self, domain, service, data):
        try:
            async with self.session.post(
                f"{API_BASE}/services/{domain}/{service}",
                headers=await self._hdr(),
                json=data,
            ) as r:
                await r.read()
        except Exception as e:
            log("service call failed", domain, service, e)

    async def load_timezone(self):
        try:
            cfg = await self.ha_get("/config")
            name = cfg.get("time_zone")
            if name and ZoneInfo:
                self.tz = ZoneInfo(name)
                log("timezone:", name)
        except Exception as e:
            log("tz lookup failed, using system local:", e)

    async def refresh_watched(self):
        if self.opts["entities"]:
            self.watched = set(self.opts["entities"])
            return
        try:
            states = await self.ha_get("/states")
        except Exception as e:
            log("state fetch failed:", e)
            return
        domains = {"light"}
        if self.opts["include_switches"]:
            domains.add("switch")
        self.watched = {
            s["entity_id"]
            for s in states
            if s["entity_id"].split(".")[0] in domains
        }
        log(f"watching {len(self.watched)} entities")

    # -- recording ---------------------------------------------------------
    def record_event(self, entity_id, new):
        if entity_id not in self.watched:
            return
        if self.state["simulating"] or not self.state["recording"]:
            return
        st = new.get("state")
        if st in (None, "unavailable", "unknown"):
            return
        on = 1 if st == "on" else 0
        attrs = new.get("attributes", {}) or {}
        rgb = attrs.get("rgb_color")
        dt = self.now_local()
        tod, dow = self.tod_dow(dt)
        row = (
            time.time(),
            dt.strftime("%Y-%m-%d"),
            dow,
            tod,
            entity_id,
            on,
            attrs.get("brightness") if on else None,
            attrs.get("color_temp") if on else None,
            ",".join(map(str, rgb)) if (on and rgb) else None,
            entity_id.split(".")[0],
        )
        asyncio.get_event_loop().run_in_executor(None, self.store.insert, row)

    # -- playback ----------------------------------------------------------
    async def _apply_event(self, ev):
        domain = ev["domain"]
        if ev["on_state"]:
            data = {"entity_id": ev["entity_id"]}
            if domain == "light":
                if ev["brightness"]:
                    data["brightness"] = ev["brightness"]
                if ev["color_temp"]:
                    data["color_temp"] = ev["color_temp"]
                elif ev["rgb"]:
                    try:
                        data["rgb_color"] = [int(x) for x in ev["rgb"].split(",")]
                    except ValueError:
                        pass
            await self.call_service(domain, "turn_on", data)
            self._player_touched.add((domain, ev["entity_id"]))
        else:
            await self.call_service(domain, "turn_off", {"entity_id": ev["entity_id"]})

    def _build_schedule(self, dt):
        """Return (catchup_states, future_events) for the given local day."""
        tod_now, dow = self.tod_dow(dt)
        src = self.store.pick_source_date(dow, self.opts["min_events_per_day"])
        if not src:
            return {}, []
        evs = self.store.day_events(src)
        jit = self.opts["jitter_minutes"] * 60
        # Catch-up: last known state per entity at/before now (no jitter).
        catchup = {}
        for e in evs:
            if e["tod"] <= tod_now:
                catchup[e["entity_id"]] = e
        # Future events, jittered.
        future = []
        for e in evs:
            nt = e["tod"] + (random.randint(-jit, jit) if jit else 0)
            nt = max(0, min(86399, nt))
            if nt > tod_now:
                future.append((nt, e))
        future.sort(key=lambda x: x[0])
        log(f"schedule from {src}: {len(catchup)} catch-up, {len(future)} upcoming")
        return catchup, future

    async def _simulate_loop(self):
        log("simulation started")
        try:
            while self.state["simulating"] and not self._stop.is_set():
                dt = self.now_local()
                catchup, future = self._build_schedule(dt)
                for e in catchup.values():
                    await self._apply_event(e)
                day = dt.date()
                for nt, e in future:
                    if not self.state["simulating"] or self._stop.is_set():
                        break
                    midnight = datetime.combine(
                        day, datetime.min.time(), tzinfo=self.tz
                    )
                    target = midnight + timedelta(seconds=nt)
                    delay = (target - self.now_local()).total_seconds()
                    if delay > 0:
                        try:
                            await asyncio.wait_for(self._stop.wait(), timeout=delay)
                            break  # stop requested
                        except asyncio.TimeoutError:
                            pass
                    if self.state["simulating"]:
                        await self._apply_event(e)
                # Day finished (or no events) -> wait for next local midnight.
                nxt = datetime.combine(
                    day + timedelta(days=1), datetime.min.time(), tzinfo=self.tz
                )
                delay = max(5, (nxt - self.now_local()).total_seconds())
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    pass
        finally:
            log("simulation loop ended")

    async def start_sim(self):
        if self.state["simulating"]:
            return
        self.state["simulating"] = True
        self._player_touched.clear()
        self._save_state()
        self._sim_task = asyncio.create_task(self._simulate_loop())

    async def stop_sim(self):
        if not self.state["simulating"]:
            return
        self.state["simulating"] = False
        self._save_state()
        if self._sim_task:
            self._sim_task.cancel()
            self._sim_task = None
        if self.opts["restore_off_on_stop"]:
            for domain, ent in list(self._player_touched):
                await self.call_service(domain, "turn_off", {"entity_id": ent})
        self._player_touched.clear()
        log("simulation stopped")

    # -- websocket event stream -------------------------------------------
    async def ws_loop(self):
        while not self._stop.is_set():
            try:
                async with self.session.ws_connect(WS_URL, heartbeat=30) as ws:
                    await self._ws_auth(ws)
                    await ws.send_json(
                        {"id": 1, "type": "subscribe_events",
                         "event_type": "state_changed"}
                    )
                    log("subscribed to state_changed")
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        data = json.loads(msg.data)
                        if data.get("type") != "event":
                            continue
                        d = data["event"]["data"]
                        new = d.get("new_state")
                        if not new:
                            continue
                        eid = d["entity_id"]
                        self.record_event(eid, new)
                        self._maybe_away(eid, new.get("state"))
            except Exception as e:
                log("ws error, reconnecting in 5s:", e)
                await asyncio.sleep(5)

    async def _ws_auth(self, ws):
        await ws.receive_json()  # auth_required
        await ws.send_json({"type": "auth", "access_token": SUPERVISOR_TOKEN})
        res = await ws.receive_json()
        if res.get("type") != "auth_ok":
            raise RuntimeError(f"auth failed: {res}")

    def _maybe_away(self, eid, st):
        aw = self.opts.get("away_entity")
        if not aw or eid != aw or st is None:
            return
        st = st.lower()
        if st in AWAY_ON and not self.state["simulating"]:
            log("away_entity indicates away -> simulate")
            asyncio.create_task(self.start_sim())
        elif st in HOME_ON and self.state["simulating"]:
            log("away_entity indicates home -> stop")
            asyncio.create_task(self.stop_sim())

    # -- housekeeping ------------------------------------------------------
    async def prune_loop(self):
        while not self._stop.is_set():
            await asyncio.get_event_loop().run_in_executor(
                None, self.store.prune, self.opts["record_days"]
            )
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=3600)
            except asyncio.TimeoutError:
                pass

    # -- ingress web UI ----------------------------------------------------
    async def h_index(self, req):
        return web.FileResponse(STATIC_DIR / "index.html")

    async def h_status(self, req):
        stats = await asyncio.get_event_loop().run_in_executor(
            None, self.store.stats
        )
        return web.json_response(
            {
                "recording": self.state["recording"],
                "simulating": self.state["simulating"],
                "record_days": self.opts["record_days"],
                "jitter_minutes": self.opts["jitter_minutes"],
                "away_entity": self.opts.get("away_entity") or None,
                "watched": sorted(self.watched),
                "stats": stats,
                "now": self.now_local().strftime("%a %H:%M"),
            }
        )

    async def h_record(self, req):
        on = (await req.json()).get("on", True)
        self.state["recording"] = bool(on)
        self._save_state()
        log("recording", "on" if on else "off")
        return web.json_response({"recording": self.state["recording"]})

    async def h_sim(self, req):
        on = (await req.json()).get("on", True)
        if on:
            await self.start_sim()
        else:
            await self.stop_sim()
        return web.json_response({"simulating": self.state["simulating"]})

    def make_app(self):
        a = web.Application()
        a.router.add_get("/", self.h_index)
        a.router.add_get("/api/status", self.h_status)
        a.router.add_post("/api/record", self.h_record)
        a.router.add_post("/api/simulate", self.h_sim)
        a.router.add_static("/static/", STATIC_DIR)
        return a

    # -- lifecycle ---------------------------------------------------------
    async def run(self):
        self.session = aiohttp.ClientSession()
        await self.load_timezone()
        await self.refresh_watched()

        runner = web.AppRunner(self.make_app())
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", 8099)
        await site.start()
        log("ingress UI on :8099")

        # Resume a simulation that was running before a restart.
        if self.state["simulating"]:
            self.state["simulating"] = False
            await self.start_sim()

        tasks = [
            asyncio.create_task(self.ws_loop()),
            asyncio.create_task(self.prune_loop()),
        ]
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await self.stop_sim()
        await self.session.close()
        await runner.cleanup()

    def request_stop(self, *_):
        self._stop.set()


async def main():
    DATA_DIR.mkdir(exist_ok=True)
    app = App()
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, app.request_stop)
    await app.run()


if __name__ == "__main__":
    asyncio.run(main())
