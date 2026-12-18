"""Incrementally refresh German hourly observations. No future actuals requested."""
import argparse
import csv
import io
import json
import os
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql

UTC = timezone.utc
BERLIN = ZoneInfo("Europe/Berlin")
AREA = "10Y1001A1001A82H"
GEN_AREA = "10Y1001A1001A83F"
TYPES = ["B01","B02","B03","B04","B05","B06","B09","B10","B11","B12",
         "B14","B15","B16","B17","B18","B19","B20"]
CITIES = {"berlin": (52.52,13.405), "hamburg": (53.5511,9.9937),
          "cologne": (50.9375,6.9603), "frankfurt": (50.1109,8.6821),
          "leipzig": (51.3397,12.3731), "munich": (48.1351,11.582),
          "stuttgart": (48.7758,9.1829)}
VARIABLES = ["temperature_2m","relative_humidity_2m","precipitation","wind_speed_10m","cloud_cover"]
ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "incremental"

def request(url):
    for attempt in range(5):
        try:
            with urlopen(Request(url, headers={"User-Agent":"weather-energy-refresh/1.0"}), timeout=120) as r:
                return r.read()
        except HTTPError as e:
            if e.code not in (408,429,500,502,503,504,599):
                raise RuntimeError(f"Source HTTP {e.code}; check credentials and request.") from None
        except (URLError, TimeoutError, ConnectionError):
            pass
        if attempt < 4:
            time.sleep(min(30, 2**(attempt+1)))
    raise RuntimeError("Source unavailable after retries; rerun later.")

def name(e):
    return e.tag.rsplit("}",1)[-1]

def child(e, key):
    return next((x.text.strip() for x in e if name(x)==key and x.text), None)

def stamp(s):
    return datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(UTC)

def parse_xml(data, kind, start, end):
    root = ET.fromstring(data)
    if name(root) in ("Acknowledgement_MarketDocument", "AcknowledgementMarketDocument"):
        raise RuntimeError("ENTSO-E returned an acknowledgement instead of observations.")
    slots = defaultdict(set)
    for s in root.iter():
        if name(s) != "TimeSeries":
            continue
        psr = child(s,"psrType")
        business = child(s,"businessType")
        if kind == "generation":
            domain = child(s,"inBiddingZone_Domain.mRID") or child(s,"in_Domain.mRID")
            # The requested German country area can return generation
            # labelled with the DE-LU bidding-zone EIC in the response.
            if domain not in (AREA, GEN_AREA) or business != "A01" or psr not in TYPES:
                continue
            series = psr
        elif kind == "load":
            if business != "A04":
                continue
            series = "load"
        else:
            if business != "A62":
                continue
            series = "price"
        curve = child(s,"curveType")
        seq = child(s,"classificationSequence_AttributeInstanceComponent.position")
        for p in s:
            if name(p) != "Period":
                continue
            interval = {"PT15M":15,"PT30M":30,"PT60M":60,"PT1H":60}.get(child(p,"resolution"))
            if not interval:
                raise ValueError("Unsupported ENTSO-E resolution")
            bounds = next((x for x in p if name(x)=="timeInterval"), None)
            if bounds is None:
                continue
            a,b = stamp(child(bounds,"start")),stamp(child(bounds,"end"))
            points = []
            for point in p:
                if name(point) != "Point":
                    continue
                val = child(point,"price.amount" if kind=="price" else "quantity")
                pos = child(point,"position")
                if val is not None and pos:
                    points.append((int(pos),float(val)))
            points.sort()
            total = int((b-a).total_seconds()/60)//interval
            for i,(pos,val) in enumerate(points):
                # A03 points apply until the next position. A01 has individual points.
                stop = (points[i+1][0] if i+1<len(points) else total+1) if curve=="A03" else pos+1
                if pos < 1 or stop > total+1 or stop <= pos:
                    raise ValueError("Invalid ENTSO-E point positions")
                for k in range(pos,stop):
                    t = a+timedelta(minutes=(k-1)*interval)
                    if start <= t < end:
                        # Preserve sequence priority used in the existing price preparation.
                        rank = (0 if seq=="1" else 1 if seq=="2" else 2) if kind=="price" else 0
                        for offset in range(0,interval,15):
                            q = t+timedelta(minutes=offset)
                            if q < end:
                                slots[(series,q,rank)].add(val)
    selected = {}
    for (series,t,rank), vals in sorted(slots.items(), key=lambda x:x[0][2]):
        if (series,t) in selected:
            continue
        if len(vals) == 1:
            selected[(series,t)] = next(iter(vals))
        else:
            # Conflicts must remain missing, even if a lower-ranked series exists.
            selected[(series,t)] = None
    result = {}
    series_names = {s for s,t in selected}
    hour = start
    while hour < end:
        for series in series_names:
            vals = [selected.get((series,hour+timedelta(minutes=15*i))) for i in range(4)]
            if all(v is not None for v in vals):
                result[(series,hour)] = sum(vals)/4
        hour += timedelta(hours=1)
    if kind == "generation":
        print(f"Generation {start.date()}: {len(series_names)} types, {len(result)} hourly type values", flush=True)
    return result

def fetch_energy(kind, start, end, token):
    params = {"securityToken":token,"periodStart":start.strftime("%Y%m%d%H%M"),
              "periodEnd":end.strftime("%Y%m%d%H%M")}
    params.update({
        "load":{"documentType":"A65","processType":"A16","outBiddingZone_Domain":AREA},
        "price":{"documentType":"A44","in_Domain":AREA,"out_Domain":AREA},
        "generation":{"documentType":"A75","processType":"A16","in_Domain":GEN_AREA}
    }[kind])
    RAW.mkdir(parents=True,exist_ok=True)
    prefix = f"{kind}_{start:%Y%m%dT%H%M}_{end:%Y%m%dT%H%M}_"
    candidates = sorted(RAW.glob(prefix+"*.xml"), key=lambda p:p.stat().st_mtime, reverse=True)
    data = None
    for path in candidates:
        if time.time()-path.stat().st_mtime > 86400:
            continue
        try:
            candidate = path.read_bytes()
            parsed = parse_xml(candidate, kind, start, end)
            if parsed:
                print(f"Using cached {kind} {start.date()}", flush=True)
                return parsed
        except (ET.ParseError, ValueError, RuntimeError):
            continue
    data = request("https://web-api.tp.entsoe.eu/api?"+urlencode(params))
    parsed = parse_xml(data,kind,start,end)
    if parsed:
        (RAW/f"{prefix}{datetime.now(UTC):%Y%m%dT%H%M%S%f}.xml").write_bytes(data)
    return parsed

def fetch_weather(start,end):
    params = {"latitude":",".join(str(c[0]) for c in CITIES.values()),
              "longitude":",".join(str(c[1]) for c in CITIES.values()),
              "start_date":start.date().isoformat(),
              "end_date":(end-timedelta(seconds=1)).date().isoformat(),
              "hourly":",".join(VARIABLES),"models":"era5","timezone":"UTC",
              "timeformat":"unixtime"}
    data = request("https://archive-api.open-meteo.com/v1/archive?"+urlencode(params))
    RAW.mkdir(parents=True,exist_ok=True)
    (RAW/f"weather_{datetime.now(UTC):%Y%m%dT%H%M%S%f}.json").write_bytes(data)
    obj = json.loads(data)
    if not isinstance(obj,list) or len(obj)!=len(CITIES):
        raise ValueError("Unexpected weather locations")
    out = defaultdict(dict)
    for city, response in zip(CITIES, obj):
        hourly = response["hourly"]
        for i, epoch in enumerate(hourly["time"]):
            t = datetime.fromtimestamp(epoch,UTC)
            if start <= t < end:
                for v in VARIABLES:
                    value = hourly[v][i]
                    if value is not None:
                        out[t][f"{city}_{v}"] = float(value)
    return out

def connect():
    return psycopg.connect(host=os.getenv("PGHOST","localhost"),
        port=int(os.getenv("PGPORT","5434")),dbname=os.getenv("PGDATABASE","weather_energy_dev"),
        user=os.getenv("PGUSER","weather_admin"),connect_timeout=15)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--days",type=int,default=14,help="lookback in completed German days")
    p.add_argument("--lag-days",type=int,default=5,help="exclude most recent German days for weather archive latency")
    p.add_argument("--dry-run",action="store_true")
    args=p.parse_args()
    if not 1<=args.days<=31 or not 1<=args.lag_days<=30:
        raise SystemExit("Use days 1..31 and lag-days 1..30")
    end_local=datetime.now(BERLIN).date()-timedelta(days=args.lag_days-1)
    end=datetime.combine(end_local,datetime.min.time(),BERLIN).astimezone(UTC)
    start=datetime.combine(end_local-timedelta(days=args.days),datetime.min.time(),BERLIN).astimezone(UTC)
    print(f"Refreshing {start} to {end} (end exclusive)", flush=True)
    if args.dry_run:
        return
    token=os.getenv("ENTSOE_API_TOKEN")
    if not token:
        raise SystemExit("ENTSOE_API_TOKEN is required")
    weather=fetch_weather(start,end)
    # Fetch in daily chunks to limit API response size.
    energy={k:{} for k in ("load","price","generation")}
    cursor=start
    while cursor<end:
        nxt=min(cursor+timedelta(days=1),end)
        for kind in energy:
            energy[kind].update(fetch_energy(kind,cursor,nxt,token))
            time.sleep(1)
        cursor=nxt
    required=[f"{city}_{v}" for city in CITIES for v in VARIABLES]
    aligned=[]
    t=start
    while t<end:
        l=energy["load"].get(("load",t))
        price=energy["price"].get(("price",t))
        w=weather.get(t,{})
        if l is not None and price is not None and all(c in w for c in required):
            aligned.append((t,l,price,*[w[c] for c in required]))
        t+=timedelta(hours=1)
    gen=[(t,*[energy["generation"].get((b,t)) for b in TYPES])
         for t in sorted({t for _,t in energy["generation"]})]
    print(f"Complete aligned hours: {len(aligned)}; generation hours: {len(gen)}",flush=True)
    if not aligned or not gen:
        raise RuntimeError("No complete aligned hours or generation; database unchanged.")
    with connect() as conn:
        # Existing tables only. Never truncate or replace historical data.
        cols=["timestamp_utc","actual_load_mw","day_ahead_price_eur_mwh",*required]
        update=sql.SQL(",").join(sql.SQL("{}=EXCLUDED.{}").format(sql.Identifier(c),sql.Identifier(c)) for c in cols[1:])
        query=sql.SQL("INSERT INTO analytics.hourly_energy_weather ({}) VALUES ({}) ON CONFLICT (timestamp_utc) DO UPDATE SET {}").format(
            sql.SQL(",").join(map(sql.Identifier,cols)),sql.SQL(",").join(sql.Placeholder() for _ in cols),update)
        with conn.cursor() as cur:
            cur.executemany(query,aligned)
            cols=["timestamp_utc",*[b+"_mw" for b in TYPES]]
            # Preserve previously published generation when a new response lacks a value.
            update=sql.SQL(",").join(sql.SQL("{0}=COALESCE(EXCLUDED.{0},existing.{0})").format(sql.Identifier(c)) for c in cols[1:])
            query=sql.SQL("INSERT INTO analytics.hourly_generation_by_type AS existing ({}) VALUES ({}) ON CONFLICT (timestamp_utc) DO UPDATE SET {}").format(
                sql.SQL(",").join(map(sql.Identifier,cols)),sql.SQL(",").join(sql.Placeholder() for _ in cols),update)
            cur.executemany(query,gen)
    print("Refresh committed.",flush=True)

if __name__=="__main__":
    main()
