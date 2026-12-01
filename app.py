"""China Economic Pulse: Python 3.12 / Streamlit Community Cloud.

Only this file, requirements.txt and README.md are needed in the repository.
Network requests happen exclusively inside the manual Refresh data operation.
No timers, scheduled jobs, automatic widget-triggered fetches or AI are used.
"""
from __future__ import annotations

import copy
import csv
import io
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

START_YEAR = 2000
SCHEMA_VERSION = 3
NBS_BASE = "https://data.stats.gov.cn/dg/website/publicrelease/web/external/"
NBS_PAGE = "https://data.stats.gov.cn/dg/website/page.html#/pc/national/home"
MONTHLY_ROOT = "fc982599aa684be7969d7b90b1bd0e84"
QUARTERLY_ROOT = "a94b8b7365a94874968cabbe392cf679"
# Catalogue identifiers were read from the live official NBS metadata interface.
CATALOGUES = {
    "quarterly_amounts": "28d936104e304aa191e338eb82b6dc09",
    "quarterly_real_indices": "f9b694c9b79e4ce5958bc88c6410fa67",
    "retail": "d0cb882c7f27443ab6b3ef9421901961",
    "monthly_industry": "3f2e14f0542348ed9fe02476eca3450b",
    "exports": "7e11b47c828d4e4e925f1c5a98305558",
    "cpi_parent": "5b434e4d5e634a39b27a95f8251e9aae",
}


def spec(title, frequency, unit, producer, definition, provider="NBS National Data"):
    return dict(title=title, frequency=frequency, unit=unit, producer=producer,
                provider=provider, definition=definition,
                source_url=NBS_PAGE if provider.startswith("NBS") else "https://fred.stlouisfed.org/series/DEXCHUS")


SERIES = {
    "gdp_level": spec("Nominal GDP", "quarterly", "CNY billion", "National Bureau of Statistics of China",
                      "Individual-quarter GDP at current prices. Not year-to-date GDP."),
    "gdp_growth": spec("Real GDP growth", "quarterly", "% YoY", "National Bureau of Statistics of China",
                       "Official individual-quarter constant-price GDP index, previous-year quarter = 100, minus 100."),
    "retail_level": spec("Retail sales", "monthly", "CNY billion", "National Bureau of Statistics of China",
                         "Total retail sales of consumer goods, including catering; not all household consumption."),
    "retail_growth": spec("Retail sales growth", "monthly", "% YoY", "National Bureau of Statistics of China",
                          "Official nominal comparable-coverage retail sales growth. January-February can be combined."),
    "cpi": spec("Headline CPI inflation", "monthly", "% YoY", "National Bureau of Statistics of China",
                "National all-items CPI, same month last year = 100, minus 100."),
    "industry_level": spec("All-industry value added", "quarterly", "CNY billion", "National Bureau of Statistics of China",
                           "Individual-quarter current-price value added of ALL industry. Not gross output or factory sales."),
    "industry_growth": spec("All-industry real growth", "quarterly", "% YoY", "National Bureau of Statistics of China",
                            "Official quarterly real all-industry value-added index, previous-year quarter = 100, minus 100."),
    "industry_monthly": spec("Monthly industrial production growth", "monthly", "% YoY", "National Bureau of Statistics of China",
                             "Real growth of value added of enterprises above the designated size. Coverage differs from quarterly all-industry totals."),
    "exports_level": spec("Merchandise exports: CNY equivalent", "monthly", "CNY billion", "General Administration of Customs of China",
                          "Official USD merchandise exports multiplied by the matching monthly average CNY/USD rate. Estimated CNY equivalent, not Customs' directly published CNY total.",
                          "NBS (Customs data) + Federal Reserve/FRED EXCHUS"),
    "exports_growth": spec("Export growth: CNY equivalent", "monthly", "% YoY", "General Administration of Customs of China",
                           "Year-over-year growth of the converted CNY-equivalent export series. Not official USD growth or official Customs CNY growth.",
                           "NBS (Customs data) + Federal Reserve/FRED EXCHUS"),
    "fx": spec("RMB / US dollar", "daily", "CNY per USD", "Federal Reserve Board",
               "H.10 New York noon buying spot rate. Higher means RMB depreciation. Daily observations, normally released weekly; not the PBOC fixing.",
               "FRED / Federal Reserve Board, DEXCHUS"),
}


class DataError(Exception):
    """A retrieval or economic-definition error; no fabricated fallback."""


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_name(text):
    return re.sub(r"[\s_（）()]", "", str(text or ""))


def number(value):
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "").replace("，", "").replace("−", "-")
    if text in ("", ".", "..", "...", "…", "-", "--", "—", "null"):
        return None
    try:
        result = float(text)
    except ValueError as exc:
        raise DataError("Non-numeric source observation: " + text[:60]) from exc
    if not math.isfinite(result):
        raise DataError("Non-finite source observation.")
    return result


def decode_period(code, frequency):
    code = str(code)
    if frequency == "quarterly":
        match = re.fullmatch(r"(\d{4})0?([1-4])SS", code)
        if not match:
            match = re.fullmatch(r"(\d{4})-?Q([1-4])", code, re.I)
        if not match:
            raise DataError("Unexpected NBS quarter encoding: " + code)
        year, quarter = map(int, match.groups())
        month = quarter * 3
        import calendar
        return f"{year}-Q{quarter}", date(year, month, calendar.monthrange(year, month)[1]).isoformat()
    match = re.fullmatch(r"(\d{4})(0[1-9]|1[0-2])(?:MM)?", code)
    if not match:
        raise DataError("Unexpected NBS monthly encoding: " + code)
    year, month = map(int, match.groups())
    import calendar
    return f"{year}-{month:02d}", date(year, month, calendar.monthrange(year, month)[1]).isoformat()


def make_point(period, stamp, value, url=NBS_PAGE, note="", **extra):
    return dict(period=period, date=stamp, value=round(float(value), 10),
                source_url=url, note=note, **extra)


def transform(value, kind, unit):
    if kind == "cny":
        factors = {"亿元": .1, "人民币亿元": .1, "万元": .00001, "万亿元": 1000}
        if clean_name(unit) not in factors:
            raise DataError("Expected a recognized CNY unit; got " + str(unit))
        if value < 0:
            raise DataError("Negative monetary total.")
        return value * factors[clean_name(unit)]
    if kind == "usd":
        factors = {"千美元": .000001, "万美元": .00001, "亿美元": .1}
        if clean_name(unit) not in factors:
            raise DataError("Expected a recognized USD export source unit; got " + str(unit))
        return value * factors[clean_name(unit)]  # Internal USD billion, never a headline amount.
    if kind == "index":
        return value - 100.0
    if kind == "rate":
        if clean_name(unit) not in ("%", "％"):
            raise DataError("Expected percentage units; got " + str(unit))
        if not -100 <= value <= 5000:
            raise DataError("Unexpected percentage scale.")
        return value
    raise DataError("Unknown transformation.")


class HTTP:
    def __init__(self):
        import requests
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        self.session = requests.Session()
        retry = Retry(total=1, connect=1, read=0, backoff_factor=.4,
                      status_forcelist=[429, 500, 502, 503, 504], allowed_methods=["GET", "POST"])
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers.update({"User-Agent": "Mozilla/5.0 ChinaEconomicPulse/2.0",
                                     "Accept": "application/json,text/csv,text/plain,*/*"})
        self.last_nbs = 0.0

    def text(self, url, body=None):
        if url.startswith(NBS_BASE):
            delay = .35 - (time.monotonic() - self.last_nbs)
            if delay > 0:
                time.sleep(delay)
            self.last_nbs = time.monotonic()
        headers = {"Referer": "https://data.stats.gov.cn/"} if "stats.gov.cn" in url else {}
        try:
            response = self.session.get(url, headers=headers, timeout=(10, 30)) if body is None else self.session.post(url, json=body, headers=headers, timeout=(10, 45))
            response.raise_for_status()
            if len(response.content) > 40 * 1024 * 1024:
                raise DataError("Source response too large; it was not silently truncated.")
            response.encoding = "utf-8-sig"
            return response.text
        except Exception as exc:
            raise DataError(f"{url.split('/')[2]}: {exc}") from exc

    def json(self, endpoint, params=None, body=None):
        url = NBS_BASE + endpoint
        if params:
            url += "?" + urlencode(params)
        try:
            payload = json.loads(self.text(url, body))
        except ValueError as exc:
            raise DataError("NBS returned non-JSON content, possibly an access challenge.") from exc
        if not isinstance(payload, dict) or payload.get("success") is False:
            raise DataError("NBS returned an unsuccessful response.")
        return payload


def select_metadata(items, pattern):
    options = [item for item in items if re.fullmatch(pattern, clean_name(item.get("i_showname", "")))]
    if len(options) != 1:
        raise DataError(f"Expected one indicator matching {pattern!r}; found {len(options)}. Source definitions may have changed.")
    return options[0]


def get_catalogue(http, cid, root, frequency, selection, start_year=START_YEAR, end_year=None):
    """Read explicit official definitions, then fetch bounded five-year blocks.

    selection maps internal keys to (anchored metadata pattern, transform).
    No catalogue IDs or indicator IDs are generated algorithmically.
    """
    metadata = http.json("new/queryIndicatorsByCid", {"cid": cid, "dt": "", "name": ""}).get("data", {})
    items = metadata.get("list", []) if isinstance(metadata, dict) else []
    if not items:
        raise DataError("NBS catalogue has no indicator metadata: " + cid)
    chosen = {key: (select_metadata(items, pattern), kind) for key, (pattern, kind) in selection.items()}
    results = {key: [] for key in chosen}
    notes = {key: [] for key in chosen}
    for key, (item, kind) in chosen.items():
        for note in (item.get("i_mark"), item.get("i_annotation")):
            if note and note not in notes[key]:
                notes[key].append(note)
    year_end = end_year or date.today().year
    # Explicit blocks avoid an undocumented most-recent-record default. Empty
    # blocks remain empty; the application never invents pre-coverage values.
    for first in range(start_year, year_end + 1, 5):
        last = min(first + 4, year_end)
        suffix = "MM" if frequency == "monthly" else "SS"
        lower = f"{first}01{suffix}"
        upper = f"{last}{'12' if frequency == 'monthly' else '04'}{suffix}"
        body = {"cid": cid, "indicatorIds": [item["_id"] for item, kind in chosen.values()],
                "daCatalogId": "", "das": [{"text": "全国", "value": "000000000000"}],
                "showType": "1", "dts": [lower + "-" + upper], "rootId": root}
        blocks = http.json("stream/esData", body=body).get("data")
        if not isinstance(blocks, list):
            raise DataError("Unexpected NBS stream data structure.")
        for block in blocks:
            period, stamp = decode_period(block.get("code"), frequency)
            if int(period[:4]) < first or int(period[:4]) > last:
                raise DataError("NBS returned observations outside the explicitly requested block.")
            for item in block.get("values", []):
                region = str(item.get("da", "000000000000"))
                if region not in ("", "000000000000") or item.get("da_name") not in (None, "", "全国"):
                    raise DataError("NBS returned non-national observations.")
                for key, (meta, kind) in chosen.items():
                    if item.get("_id") != meta["_id"]:
                        continue
                    value = number(item.get("value"))
                    if value is None:
                        continue
                    value = transform(value, kind, item.get("du_name") or meta.get("du_name"))
                    results[key].append(make_point(period, stamp, value, catalogue=cid,
                                                   source_indicator=meta["i_showname"],
                                                   note="Source unit: " + str(meta.get("du_name", ""))))
    for key in results:
        by_period = {}
        for p in results[key]:
            if p["period"] in by_period and by_period[p["period"]]["value"] != p["value"]:
                raise DataError("Conflicting duplicate observation in " + key)
            by_period[p["period"]] = p
        results[key] = sorted(by_period.values(), key=lambda p: p["date"])
    return results, notes


def monthly_with_combined(current, cumulative, growth=None, cumulative_growth=None):
    """Use Feb cumulative totals only when BOTH individual Jan/Feb are missing.

    Keep an explicit Jan-Feb observation. Never split it into invented months.
    Non-February cumulative values are never substituted for monthly values.
    """
    out = {p["period"]: copy.deepcopy(p) for p in current}
    gout = {p["period"]: copy.deepcopy(p) for p in (growth or [])}
    c = {p["period"]: p for p in cumulative}
    cg = {p["period"]: p for p in (cumulative_growth or [])}
    for period, p in c.items():
        if not period.endswith("-02"):
            continue
        year = period[:4]
        if year + "-01" in out or period in out:
            continue
        combined = copy.deepcopy(p)
        combined.update(period=year + "-01/02", note="Combined January-February; source February cumulative value.")
        out[combined["period"]] = combined
        if period in cg:
            g = copy.deepcopy(cg[period]); g.update(period=combined["period"], note="Combined January-February real/nominal growth as defined by this series.")
            gout.pop(period, None)
            gout[g["period"]] = g
    return sorted(out.values(), key=lambda p: p["date"]), sorted(gout.values(), key=lambda p: p["date"])


def fetch_quarterly_levels(http):
    return get_catalogue(http, CATALOGUES["quarterly_amounts"], QUARTERLY_ROOT, "quarterly", {
        "gdp_level": (r"国内生产总值当季值亿元", "cny"),
        "industry_level": (r"工业增加值当季值亿元", "cny")})


def fetch_quarterly_growth(http):
    return get_catalogue(http, CATALOGUES["quarterly_real_indices"], QUARTERLY_ROOT, "quarterly", {
        "gdp_growth": (r"国内生产总值指数上年同期=100当季值", "index"),
        "industry_growth": (r"工业增加值指数上年同期=100当季值", "index")})


def fetch_retail(http):
    result, notes = get_catalogue(http, CATALOGUES["retail"], MONTHLY_ROOT, "monthly", {
        "retail_level": (r"社会消费品零售总额当期值亿元", "cny"),
        "retail_growth": (r"社会消费品零售总额同比增长%", "rate"),
        "retail_cumulative": (r"社会消费品零售总额累计值亿元", "cny"),
        "retail_cumulative_growth": (r"社会消费品零售总额累计增长%", "rate")})
    level, growth = monthly_with_combined(result["retail_level"], result["retail_cumulative"],
                                          result["retail_growth"], result["retail_cumulative_growth"])
    return {"retail_level": level, "retail_growth": growth}, notes


def fetch_industry_monthly(http):
    result, notes = get_catalogue(http, CATALOGUES["monthly_industry"], MONTHLY_ROOT, "monthly", {
        "industry_monthly": (r"规上工业增加值同比增长%", "rate"),
        "industry_cumulative": (r"规上工业增加值累计增长%", "rate")})
    out = {p["period"]: p for p in result["industry_monthly"]}
    for p in result["industry_cumulative"]:
        if p["period"].endswith("-02") and p["period"] not in out and p["period"][:4] + "-01" not in out:
            item = copy.deepcopy(p); item["period"] = p["period"][:4] + "-01/02"
            item["note"] = "Combined January-February growth; source February cumulative rate."
            out[item["period"]] = item
    return {"industry_monthly": sorted(out.values(), key=lambda p: p["date"])}, notes


def fetch_cpi(http):
    children = http.json("new/queryIndexTreeAsync", {"pid": CATALOGUES["cpi_parent"], "code": "1"}).get("data", [])
    leaves = [node for node in children if node.get("isLeaf") and re.match(r"^全国居民消费价格分类指数上年同月=100", clean_name(node.get("name")))]
    if not leaves:
        raise DataError("Could not discover national headline CPI history slices.")
    out, notes, slice_errors = {}, [], []
    for node in leaves:
        if node.get("edate") and int(str(node["edate"])[:4]) < START_YEAR:
            continue
        try:
            result, found_notes = get_catalogue(http, node["_id"], MONTHLY_ROOT, "monthly", {
                "cpi": (r"居民消费价格指数上年同月=100", "index")},
                start_year=max(START_YEAR, int(str(node.get("sdate") or START_YEAR)[:4])),
                end_year=min(date.today().year, int(str(node.get("edate") or date.today().year)[:4])))
            for p in result["cpi"]:
                if p["period"] in out and out[p["period"]]["value"] != p["value"]:
                    raise DataError("Overlapping CPI slices disagree; no automatic splice was made.")
                out[p["period"]] = p
            notes.extend(found_notes["cpi"])
        except DataError as exc:
            slice_errors.append(str(exc))
    if slice_errors:
        raise DataError("Incomplete CPI historical retrieval: " + "; ".join(slice_errors))
    return {"cpi": sorted(out.values(), key=lambda p: p["date"])}, {"cpi": list(dict.fromkeys(notes))}


def fetch_fred(http, series, since="2000-01-01"):
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?" + urlencode({"id": series, "cosd": since})
    reader = csv.DictReader(io.StringIO(http.text(url)))
    if not reader.fieldnames or series not in reader.fieldnames:
        raise DataError("Expected Federal Reserve CSV column " + series + "; received another format.")
    date_key = "observation_date" if "observation_date" in reader.fieldnames else "DATE"
    if date_key not in reader.fieldnames:
        raise DataError("Federal Reserve CSV date column is missing.")
    points = []
    for row in reader:
        value = number(row.get(series))
        if value is None:
            continue
        stamp = date.fromisoformat(row[date_key]).isoformat()
        if stamp < since:
            continue
        if value <= 0:
            raise DataError("Nonpositive exchange rate.")
        points.append(make_point(stamp if series == "DEXCHUS" else stamp[:7], stamp, value,
                                 "https://fred.stlouisfed.org/series/" + series,
                                 "CNY per USD; Federal Reserve Board via FRED."))
    if not points:
        raise DataError("Federal Reserve returned no usable observations.")
    return sorted(points, key=lambda p: p["date"])


def convert_exports(usd_points, monthly_fx):
    rates = {p["period"]: p for p in monthly_fx}
    level, missing = [], []
    for point in usd_points:
        period = point["period"]
        if period not in rates:
            missing.append(period); continue
        rate = rates[period]
        item = make_point(period, point["date"], point["value"] * rate["value"], NBS_PAGE,
                          "Estimated CNY equivalent = Customs/NBS USD billion × same-month average CNY per USD (EXCHUS).",
                          fx_rate=rate["value"], fx_source_url=rate["source_url"],
                          catalogue=point.get("catalogue", ""), conversion="estimated_cny_equivalent")
        level.append(item)
    # Exact calendar matching, not pct_change(12) on a gappy observation array.
    by_period = {p["period"]: p for p in level}
    growth = []
    for point in level:
        year, month = point["period"].split("-")
        prior = by_period.get(f"{int(year)-1}-{month}")
        if prior and prior["value"] > 0:
            growth.append(make_point(point["period"], point["date"],
                                     (point["value"] / prior["value"] - 1) * 100,
                                     note="Calculated nominal CNY-equivalent YoY; exact same month of previous year."))
    # 1999 is fetched solely to support YoY calculations in 2000.
    filtered = [p for p in level if p["period"] >= "2000-01"]
    return {"exports_level": filtered, "exports_growth": [p for p in growth if p["period"] >= "2000-01"]}, missing


def fetch_exports(http):
    result, notes = get_catalogue(http, CATALOGUES["exports"], MONTHLY_ROOT, "monthly", {
        "exports_usd": (r"出口总值当期值千美元", "usd")}, start_year=1999)
    rates = fetch_fred(http, "EXCHUS", since="1999-01-01")
    converted, missing = convert_exports(result["exports_usd"], rates)
    if missing:
        # Avoid silently presenting a shorter or stale converted series as a full success.
        raise DataError("Missing matching monthly FX rates for export months: " + ", ".join(missing[:12]))
    explanation = ["Estimated CNY equivalent, not Customs' official CNY-denominated total.",
                   "Source export value in thousand USD is divided by 1,000,000, then multiplied by same-month average CNY/USD.",
                   "CNY-equivalent YoY includes both export changes and exchange-rate movements."]
    return converted, {key: explanation + notes["exports_usd"] for key in converted}


JOBS = [
    ("Quarterly monetary totals", ("gdp_level", "industry_level"), fetch_quarterly_levels),
    ("Quarterly real growth", ("gdp_growth", "industry_growth"), fetch_quarterly_growth),
    ("Retail sales", ("retail_level", "retail_growth"), fetch_retail),
    ("Consumer prices", ("cpi",), fetch_cpi),
    ("Monthly industrial production", ("industry_monthly",), fetch_industry_monthly),
    ("Merchandise exports in CNY equivalent", ("exports_level", "exports_growth"), fetch_exports),
    ("RMB/USD spot exchange rate", ("fx",), lambda http: ({"fx": fetch_fred(http, "DEXCHUS")}, {"fx": ["Daily observations; normally published in weekly H.10 releases."]})),
]


def empty_store():
    return dict(schema=SCHEMA_VERSION, series={}, last_full_success=None,
                last_attempt=None, status="not_loaded", log=[])


def validate_points(points):
    if not points:
        raise DataError("No usable observations in the requested period.")
    out = {}
    for p in points:
        if p["date"] < "2000-01-01":
            continue
        if p["date"] > date.today().isoformat() or not math.isfinite(p["value"]):
            raise DataError("Invalid future-dated or non-finite observation.")
        if p["period"] in out and out[p["period"]]["value"] != p["value"]:
            raise DataError("Conflicting duplicate observation.")
        out[p["period"]] = p
    if not out:
        raise DataError("No observations from 2000 onward.")
    return sorted(out.values(), key=lambda p: p["date"])


def apply_result(store, key, result, notes, attempt, error=None):
    old = copy.deepcopy(store["series"].get(key, {}))
    old.update(SERIES[key], last_attempt=attempt)
    if error is None:
        try:
            observations = validate_points(result)
            previous = old.get("observations", [])
            if previous and observations[-1]["date"] < previous[-1]["date"]:
                raise DataError("New source response ends before the newest saved observation; prior data retained.")
            old.update(observations=observations, source_notes=notes,
                       last_success=attempt, status="success", error=None,
                       available_from=observations[0]["period"], available_to=observations[-1]["period"])
        except (DataError, KeyError, ValueError) as exc:
            error = str(exc)
    if error is not None:
        old.update(status="failed", error=str(error))
        old.setdefault("observations", [])
        old.setdefault("last_success", None)
        old.setdefault("source_notes", [])
    store["series"][key] = old


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.refresh_lock = threading.Lock()
        base = Path(os.environ.get("CHINA_CACHE_DIR", tempfile.gettempdir())) / "china-economic-pulse"
        self.path = base / f"streamlit-{SCHEMA_VERSION}.json"
        self.data = empty_store()
        self.persistence_error = None
        try:
            if self.path.exists():
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if saved.get("schema") == SCHEMA_VERSION and isinstance(saved.get("series"), dict):
                    for key in saved["series"]:
                        if key not in SERIES:
                            raise DataError("Unexpected series in saved cache.")
                        if saved["series"][key].get("observations"):
                            validate_points(saved["series"][key]["observations"])
                    self.data = saved
        except Exception as exc:
            self.persistence_error = "Saved cache could not be read; it was not treated as valid data. " + str(exc)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def save(self):
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as f:
                json.dump(self.data, f, ensure_ascii=False)
                temporary = f.name
            os.replace(temporary, self.path)
            self.persistence_error = None
        except OSError as exc:
            self.persistence_error = "Data remain in memory but could not be saved to disk: " + str(exc)
            if temporary:
                Path(temporary).unlink(missing_ok=True)

    def refresh(self, progress=lambda fraction, message: None, http=None):
        if not self.refresh_lock.acquire(blocking=False):
            raise DataError("Another visitor is already refreshing the data. Try again after that request finishes.")
        try:
            attempt = utcnow()
            work = self.snapshot()
            errors, successes = {}, []
            client = http or HTTP()
            for index, (title, keys, fetcher) in enumerate(JOBS):
                progress(index / len(JOBS), "Retrieving " + title + "…")
                try:
                    result, notes = fetcher(client)
                    for key in keys:
                        apply_result(work, key, result.get(key, []), notes.get(key, []), attempt)
                except Exception as exc:
                    for key in keys:
                        apply_result(work, key, [], [], attempt, str(exc))
                for key in keys:
                    if work["series"][key]["status"] == "success":
                        successes.append(key)
                    else:
                        errors[key] = work["series"][key]["error"]
            status = "success" if not errors else "partial" if successes else "failed"
            work.update(last_attempt=attempt, status=status)
            if status == "success":
                work["last_full_success"] = attempt
            work["log"] = (work["log"] + [dict(at=attempt, status=status, successful=len(successes),
                                                total=len(SERIES), errors=errors)])[-30:]
            with self.lock:
                self.data = work
                self.save()
            progress(1.0, "Refresh finished: " + status)
            return self.snapshot()
        finally:
            self.refresh_lock.release()


def get_store():
    return Store()


def csv_text(snapshot, start="2000-01-01", end=None):
    output = io.StringIO()
    names = ["series_id", "series", "period", "observation_date", "value", "units", "frequency",
             "producer", "provider", "source_url", "source_indicator", "catalogue", "transformation_note",
             "conversion_fx_cny_per_usd", "fx_source_url", "last_successful_retrieval_utc", "last_attempt_utc", "refresh_status"]
    writer = csv.DictWriter(output, fieldnames=names)
    writer.writeheader()
    for key, s in snapshot["series"].items():
        for p in s.get("observations", []):
            if p["date"] < start or (end and p["date"] > end):
                continue
            writer.writerow(dict(series_id=key, series=s["title"], period=p["period"], observation_date=p["date"],
                                 value=p["value"], units=s["unit"], frequency=s["frequency"], producer=s["producer"],
                                 provider=s["provider"], source_url=p.get("source_url", s["source_url"]),
                                 source_indicator=p.get("source_indicator", ""), catalogue=p.get("catalogue", ""),
                                 transformation_note=p.get("note", ""), conversion_fx_cny_per_usd=p.get("fx_rate", ""),
                                 fx_source_url=p.get("fx_source_url", ""), last_successful_retrieval_utc=s.get("last_success", ""),
                                 last_attempt_utc=s.get("last_attempt", ""), refresh_status=s.get("status", "")))
    return output.getvalue()


def render():
    import html
    import pandas as pd
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    import streamlit as st

    st.set_page_config(page_title="China Economic Pulse", page_icon="📊", layout="wide")
    cached_store = st.cache_resource(get_store)
    store = cached_store()
    st.markdown("""<style>
    :root{--pulse-red:#b52c40} .stApp{background:#f3f6f8;color:#182633}
    [data-testid="stSidebar"]{background:#14212d} [data-testid="stSidebar"] *{color:#e5edf3}
    [data-testid="stSidebar"] [data-baseweb="select"] *{color:#182633}
    .block-container{padding-top:2.5rem;max-width:1450px}
    h1{font-family:Georgia,serif!important;font-size:3rem!important;font-weight:400!important;letter-spacing:-1.4px}
    .eyebrow{color:#b52c40;font-size:.8rem;letter-spacing:2px;font-weight:700;margin-bottom:10px}
    .subtitle{color:#596b79;font-size:1rem;line-height:1.7;margin-bottom:22px}
    [data-testid="stVerticalBlockBorderWrapper"]>div{background:white;border-radius:14px}
    [data-testid="stMetricValue"]{font-size:1.85rem;font-weight:550;letter-spacing:-.5px}
    [data-testid="stMetricLabel"]{font-size:.9rem}
    .source-note{color:#596b79;font-size:.85rem;line-height:1.6}
    .panel-title{font-size:1.1rem;font-weight:650;margin-bottom:3px}
    .panel-subtitle{font-size:.85rem;color:#596b79;margin-bottom:15px}
    div.stButton>button[kind="primary"]{background:#b52c40;border-color:#b52c40}
    </style>""", unsafe_allow_html=True)
    with st.sidebar:
        st.markdown("## Economic Pulse")
        st.caption("CHINA OBSERVATORY")
        nav = st.radio("Workspace", ["Overview", "Explore data", "Sources & methods", "Refresh history"])
        st.divider()
        st.markdown("**CNY · 人民币**")
        st.caption("2000 onward, where available. Monetary totals in Chinese yuan. Updates only when you click.")
    left, right = st.columns([4, 1], vertical_alignment="center")
    with left:
        st.markdown('<div class="eyebrow">THE ECONOMY AT A GLANCE</div>', unsafe_allow_html=True)
        st.title("China, in perspective.")
        st.markdown('<div class="subtitle">Growth, domestic demand, industry and trade.<br>Six indicators. CNY totals. Context behind every number.</div>', unsafe_allow_html=True)
    with right:
        refresh = st.button("Refresh data", type="primary", width="stretch", help="Fetch all source series from 2000 onward. No AI, schedule or automatic polling.")
    if refresh:
        bar = st.progress(0, text="Connecting to official sources…")
        try:
            store.refresh(lambda fraction, message: bar.progress(fraction, text=message))
        except Exception as exc:
            st.error(str(exc))
        finally:
            bar.empty()
    snapshot = store.snapshot()
    def stamp(value):
        if not value:
            return "No successful retrieval yet"
        return datetime.fromisoformat(value).strftime("%d %b %Y, %H:%M UTC")
    st.caption("Last successful full refresh: " + stamp(snapshot["last_full_success"]) +
               "  |  Last attempted refresh: " + stamp(snapshot["last_attempt"]))
    if snapshot["status"] == "not_loaded":
        st.info("Click Refresh data to load the official series. This first load is manual too. No example data are displayed.")
    elif snapshot["status"] == "failed":
        st.error("Source retrieval failed. Any previously saved data remain visible. Open Refresh history for the errors.")
    elif snapshot["status"] == "partial":
        st.warning("Partial refresh: some series could not be retrieved. Their previous observations and successful-retrieval timestamps were preserved.")
    if store.persistence_error:
        st.warning(store.persistence_error)

    def get_points(key):
        return snapshot["series"].get(key, {}).get("observations", [])
    def latest(key):
        points = get_points(key)
        return points[-1] if points else None
    def period_label(period):
        if "/02" in period:
            return "Jan–Feb " + period[:4]
        if "-Q" in period:
            return period.replace("-Q", " Q")
        if len(period) == 7:
            return datetime.strptime(period, "%Y-%m").strftime("%b %Y")
        return datetime.strptime(period, "%Y-%m-%d").strftime("%d %b %Y")
    def metric(key, label=None):
        item = latest(key)
        definition = SERIES[key]
        if item is None:
            st.metric(label or definition["title"], "—")
            return
        if definition["unit"] == "CNY billion":
            value = f"CNY {item['value']/1000:,.2f} tn"
        elif key == "fx":
            value = f"{item['value']:.4f}"
        else:
            value = f"{item['value']:+.1f}%"
        st.metric(label or definition["title"], value)
        st.caption(period_label(item["period"]))

    with st.sidebar:
        st.divider()
        range_choice = st.radio("Chart history", ["2000 onward", "10 years", "5 years", "1 year", "Custom"], index=0)
        today = date.today()
        if range_choice == "Custom":
            start = st.date_input("Start", value=date(2000, 1, 1), min_value=date(2000, 1, 1), max_value=today)
            end = st.date_input("End", value=today, min_value=date(2000, 1, 1), max_value=today)
        else:
            years = {"10 years": 10, "5 years": 5, "1 year": 1}.get(range_choice)
            start = date(max(START_YEAR, today.year-years), today.month, min(today.day, 28)) if years else date(2000, 1, 1)
            end = today
        if start > end:
            st.error("Start must be on or before end.")
            st.stop()
        st.download_button("Download selected data CSV", csv_text(snapshot, start.isoformat(), end.isoformat()).encode("utf-8-sig"),
                           "china_economic_data.csv", "text/csv", width="stretch")
        st.download_button("Download all saved data JSON", json.dumps(snapshot, ensure_ascii=False, indent=2),
                           "china_economic_data.json", "application/json", width="stretch")

    def selected_frame(key):
        points = get_points(key)
        if not points:
            return pd.DataFrame(columns=["date", "period", "value"])
        df = pd.DataFrame(points)
        df["date"] = pd.to_datetime(df["date"])
        return df[(df["date"] >= pd.Timestamp(start)) & (df["date"] <= pd.Timestamp(end))].copy()

    def plot(keys, both=False):
        fig = make_subplots(specs=[[{"secondary_y": True}]]) if both else go.Figure()
        for index, key in enumerate(keys):
            df = selected_frame(key)
            if df.empty:
                continue
            monetary = SERIES[key]["unit"] == "CNY billion"
            # Break monthly/quarterly gaps; do not interpolate missing months.
            values, dates, labels = [], [], []
            previous = None
            for row in df.to_dict("records"):
                threshold = {"quarterly": 100, "monthly": 40, "daily": 10}[SERIES[key]["frequency"]]
                if previous is not None and (row["date"] - previous).days > threshold:
                    dates.append(row["date"]); values.append(None); labels.append("")
                dates.append(row["date"]); values.append(row["value"] / 1000 if monetary else row["value"])
                labels.append(period_label(row["period"]))
                previous = row["date"]
            unit = "CNY trillion" if monetary else SERIES[key]["unit"]
            trace = go.Scatter(x=dates, y=values, name=SERIES[key]["title"], customdata=labels,
                               mode="lines", connectgaps=False,
                               line=dict(color="#b52c40" if index == 0 and key != "fx" else "#137b78", width=2.3),
                               hovertemplate="%{customdata}<br>%{y:,.4f} " + unit + "<extra></extra>")
            if both:
                fig.add_trace(trace, secondary_y=index > 0)
            else:
                fig.add_trace(trace)
        if not fig.data:
            st.info("No observations available in this date range.")
            return
        fig.update_layout(height=280, margin=dict(l=8, r=8, t=15, b=5),
                          paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                          font=dict(family="Arial", color="#596b79", size=12),
                          legend=dict(orientation="h", y=-.3), hovermode="x unified",
                          xaxis=dict(showgrid=False, title=None),
                          yaxis=dict(gridcolor="#e5ebef", zerolinecolor="#b9c5cc"))
        if both:
            fig.update_yaxes(title_text="CNY trillion", secondary_y=False)
            fig.update_yaxes(title_text="% YoY", secondary_y=True, showgrid=False)
        else:
            key = keys[0]
            fig.update_yaxes(title_text="CNY trillion" if SERIES[key]["unit"] == "CNY billion" else SERIES[key]["unit"])
        st.plotly_chart(fig, width="stretch", config={"displaylogo": False})

    def coverage(keys):
        parts = []
        for key in keys:
            s = snapshot["series"].get(key)
            if not s or not s.get("observations"):
                parts.append(SERIES[key]["title"] + ": not loaded")
                continue
            p = s["observations"]
            parts.append(f"{SERIES[key]['title']}: {period_label(p[0]['period'])} – {period_label(p[-1]['period'])} · {len(p):,} observations")
            age = (date.today() - date.fromisoformat(p[-1]["date"])).days
            if age > {"daily": 21, "monthly": 70, "quarterly": 160}[s["frequency"]]:
                st.caption("Potentially stale: " + s["title"] + ". Check the source's publication schedule.")
        st.caption(" | ".join(parts))

    def panel(title, subtitle, primary, growth=None, monthly=None, explanation=""):
        with st.container(border=True):
            st.markdown('<div class="panel-title">' + html.escape(title) + '</div><div class="panel-subtitle">' + html.escape(subtitle) + '</div>', unsafe_allow_html=True)
            if growth:
                c1, c2 = st.columns([1.3, 1])
                with c1: metric(primary, "Nominal total" if primary != "exports_level" else "Estimated CNY equivalent")
                with c2: metric(growth, "Real growth · YoY" if primary in ("gdp_level", "industry_level") else "Nominal growth · YoY")
                views = ["Amount", "Growth", "Both"] + (["Monthly growth"] if monthly else [])
                view = st.radio("Chart view", views, horizontal=True, key="view_" + primary, label_visibility="collapsed")
                chosen = [monthly] if view == "Monthly growth" else [growth] if view == "Growth" else [primary, growth] if view == "Both" else [primary]
                plot(chosen, view == "Both")
                if monthly:
                    m = latest(monthly)
                    st.caption("Monthly above-designated-size production: " + (f"{m['value']:+.1f}% YoY · {period_label(m['period'])}" if m else "not loaded"))
            else:
                metric(primary, "CNY per USD" if primary == "fx" else "Headline inflation · YoY")
                chosen = [primary]
                plot(chosen)
            st.caption(explanation)
            coverage(chosen)
            s = snapshot["series"].get(chosen[0], {})
            st.caption("Last successful retrieval: " + stamp(s.get("last_success")))
            st.markdown("[Official source](" + SERIES[chosen[0]]["source_url"] + ")")
            if s.get("error"):
                st.caption("Refresh failed; saved data shown. Details in Refresh history.")

    if nav == "Overview":
        st.caption("Headline values show the latest available observations. Date controls apply to charts and the selected-data CSV.")
        c1, c2 = st.columns(2)
        with c1:
            panel("Gross domestic product", "Quarterly · economic scale and real growth", "gdp_level", "gdp_growth",
                  explanation="Nominal individual-quarter total; growth is measured at constant prices.")
        with c2:
            panel("Retail sales", "Monthly · consumer spending", "retail_level", "retail_growth",
                  explanation="Goods and catering at current prices. January-February is combined where the source reports it jointly.")
        c1, c2 = st.columns(2)
        with c1:
            panel("Consumer price inflation", "Monthly · national headline CPI", "cpi",
                  explanation="Year-over-year consumer-price change; not an amount to convert into CNY.")
        with c2:
            panel("Industrial activity", "Quarterly totals + monthly production momentum", "industry_level", "industry_growth", "industry_monthly",
                  "Quarterly figures cover ALL industry; monthly figures cover firms above the designated size. These are different series.")
        c1, c2 = st.columns(2)
        with c1:
            panel("Merchandise exports", "Monthly · estimated CNY equivalent", "exports_level", "exports_growth",
                  explanation="Official USD merchandise exports × same-month average CNY/USD. This is NOT Customs' directly published CNY total or CNY growth.")
        with c2:
            panel("RMB / US dollar", "Daily observations · market spot rate", "fx",
                  explanation="CNY per USD. An increase means RMB depreciation. H.10 observations are normally released weekly.")
    elif nav == "Explore data":
        st.subheader("Explore the underlying data")
        key = st.selectbox("Series", list(SERIES), format_func=lambda k: SERIES[k]["title"])
        frame = selected_frame(key)
        coverage([key])
        st.dataframe(frame, width="stretch", hide_index=True)
        st.caption("The CSV includes values, units, original producer, retrieval provider, source URLs, transformations and retrieval timestamps.")
    elif nav == "Sources & methods":
        st.subheader("Sources, definitions and transformations")
        st.markdown("**Sample:** 1 January 2000 onward, subject to each series' actual coverage. No missing early history is fabricated. The 1999 export and monthly FX inputs are fetched only to calculate year-over-year export growth in 2000.")
        st.markdown("**Monetary units:** original CNY values in 亿元 are divided by 10 to store CNY billion. Charts and headline totals display CNY trillion. Growth rates and inflation are percentages.")
        st.warning("Export amounts are estimated CNY equivalents, not the official Customs CNY series. Formula: USD exports × matching-month EXCHUS average CNY per USD. Growth is computed from these converted levels using the exact same month one year earlier.")
        st.markdown("**Combined months:** February cumulative retail totals/growth are used as an explicit Jan-Feb observation only when both January and February individual monthly totals are absent. Industrial January-February rates can likewise be represented as a combined observation. Other cumulative values are never substituted for monthly observations.")
        st.markdown("**Refresh:** all upstream requests are initiated by the Refresh data button. Date, view and download controls do not fetch new data. No scheduled refresh, polling or AI call exists. An initial empty deployment also waits for the button.")
        st.markdown("**Persistence:** the deployed process shares the last saved data across visitors. Cloud restarts/redeployments may erase the temporary disk cache; if that happens, press Refresh data again. A partial failure preserves earlier observations and their last-success timestamps.")
        st.markdown("**Interpretation:** nominal totals are seasonal and include price changes; real GDP and industry growth remove prices. Monthly industrial growth uses a firm-size threshold that changed in 2011. CPI basket classifications change over time; only the published national headline YoY series is joined, with source notes retained. GDP uses official retrospective individual-quarter values rather than cumulative totals.")
        for key, s in SERIES.items():
            with st.expander(s["title"]):
                current = snapshot["series"].get(key, {})
                st.write(s["definition"])
                st.write("Producer: " + s["producer"])
                st.write("Provider: " + s["provider"])
                st.write("Units: " + s["unit"] + " | Frequency: " + s["frequency"])
                st.markdown("[Open source](" + s["source_url"] + ")")
                coverage([key])
                st.caption("Last successful retrieval: " + stamp(current.get("last_success")))
                for note in current.get("source_notes", []):
                    st.write(note)
                if current.get("error"):
                    st.error(current["error"])
    else:
        st.subheader("Refresh history")
        if not snapshot["log"]:
            st.info("No refresh has been attempted yet.")
        for entry in reversed(snapshot["log"]):
            with st.expander(f"{stamp(entry['at'])} · {entry['status'].upper()} · {entry['successful']}/{entry['total']} series", expanded=entry is snapshot["log"][-1]):
                st.write(entry)
        st.caption("A successful fetch can return unchanged values. An attempted or partial refresh is never described as a fully successful refresh.")
    st.divider()
    st.caption("CHINA ECONOMIC PULSE · NBS · China Customs · Federal Reserve / FRED · CNY totals · Manual refresh only")


if __name__ == "__main__":
    render()
