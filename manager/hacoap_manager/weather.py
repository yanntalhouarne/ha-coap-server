"""The weather where the plants are, next to how fast they dry (Settings → Weather, off until a
place is chosen).

The hourly weather comes from Open-Meteo (open-meteo.com: free, no account, no key): the last 92
days at first, then every hour the last few days (measured since) and the next 7 (forecast). Only
the place's position, rounded to about a kilometre, is sent. It's kept in the database's weather
table and shown on the boards' charts: the temperature outside next to the board's, the sunshine
behind the soil's line.

Indoor plants still dry faster on some days than others. For each plant the app compares, day by
day, how much its soil dried with the day's sunshine and with its temperature outside. When one
of them clearly goes with it (a correlation of at least MIN_R over at least MIN_DAYS days of
drying), the watering forecast uses the coming days' forecast: a plant that dries faster on sunny
days needs water sooner when the coming days are sunnier than the ones it dried in so far."""

import asyncio
import contextlib
import logging
import math
import time

from . import fleet

log = logging.getLogger(__name__)

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
PLACES_URL = "https://geocoding-api.open-meteo.com/v1/search"
HOURLY = {"temperature_2m": "temperature", "relative_humidity_2m": "humidity", "shortwave_radiation": "radiation",
          "precipitation": "precipitation", "cloud_cover": "cloud"}
FIRST_DAYS = 92        # what Open-Meteo gives of the past at first (its most)
AGAIN_DAYS = 3         # then each time: the last days, measured by now
FORECAST_DAYS = 7
FETCH_EVERY_S = 3600
ROUND_TO = 2           # decimals of the position sent (about 1 km)
MODEL_DAYS = 60        # the days of readings each plant's link with the weather is worked out from
MODEL_EVERY_S = 3600   # worked out again this often
MIN_DAYS = 7           # days of drying with their weather, at least, before a link is believed...
MIN_R = 0.5            # ...and a correlation at least this strong
DAY_HOURS = 20         # hours of weather a day needs to count (the first and last days are partial)
DRYING_POINTS = 4      # readings in a day, at least, to tell how much the soil dried that day...
DRYING_HOURS = 12      # ...over at least this many hours
FACTORS = {"sunshine": ("sunshine", "kWh/m²", "on sunny days"), "temperature": ("temperature outside", "°C", "on warm days")}


class WeatherError(Exception):
    pass


def day_of(t):
    """A day's key, in this computer's time zone: the weather's days and the drying's are the same days."""
    return time.strftime("%Y-%m-%d", time.localtime(t))


def parse_hours(data):
    """Open-Meteo's hourly answer → [{time, temperature, humidity, radiation, precipitation, cloud}]."""
    hourly = (data or {}).get("hourly") or {}
    times = hourly.get("time") or []
    hours = []
    for i, t in enumerate(times):
        hour = {"time": int(t)}
        for theirs, ours in HOURLY.items():
            values = hourly.get(theirs) or []
            value = values[i] if i < len(values) else None
            hour[ours] = float(value) if isinstance(value, (int, float)) else None
        hours.append(hour)
    return hours


def daily(hours):
    """{day: {temperature (mean), high, low, sunshine (kWh/m²), precipitation (mm)}} for the days
    with most of their hours."""
    by_day = {}
    for hour in hours:
        by_day.setdefault(day_of(hour["time"]), []).append(hour)
    days = {}
    for day, hs in by_day.items():
        temps = [h["temperature"] for h in hs if h["temperature"] is not None]
        if len(hs) < DAY_HOURS or len(temps) < DAY_HOURS:
            continue
        days[day] = {"temperature": round(sum(temps) / len(temps), 2), "high": max(temps), "low": min(temps),
                     "sunshine": round(sum(h["radiation"] or 0 for h in hs) / 1000, 3),
                     "precipitation": round(sum(h["precipitation"] or 0 for h in hs), 1)}
    return days


def _runs(points):
    """Soil points split at each watering (a rise of more than fleet.WATERING_RISE)."""
    runs, run = [], []
    for p in points:
        if run and p[1] > run[-1][1] + fleet.WATERING_RISE:
            runs.append(run)
            run = []
        run.append(p)
    if run:
        runs.append(run)
    return runs


def daily_drying(readings):
    """{day: % of soil moisture lost that day} for the days with enough readings between waterings."""
    drying = {}
    for run in _runs(fleet._soil_points(readings)):
        by_day = {}
        for p in run:
            by_day.setdefault(day_of(p[0]), []).append(p)
        for day, pts in by_day.items():
            span = pts[-1][0] - pts[0][0]
            if len(pts) < DRYING_POINTS or span < DRYING_HOURS * 3600:
                continue
            if day not in drying or span > drying[day][1]:  # a day watered in the middle: its longer part
                drying[day] = (-fleet._slope(pts) * fleet.DAY, span)
    return {day: round(v, 3) for day, (v, _) in drying.items()}


def fit(pairs):
    """Least squares through [(x, y)]: (intercept, slope, correlation), or None when x doesn't vary."""
    n = len(pairs)
    mx, my = sum(x for x, _ in pairs) / n, sum(y for _, y in pairs) / n
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    if sxx <= 1e-9 or syy <= 1e-9:
        return None
    slope = sxy / sxx
    return my - slope * mx, slope, sxy / math.sqrt(sxx * syy)


def drying_model(readings, weather_days):
    """How a plant's drying goes with the weather: {factor, r, per_unit, days, compared} with
    factor None when neither sunshine nor the temperature clearly goes with it."""
    drying = daily_drying(readings)
    best = {"factor": None, "r": None, "per_unit": None, "days": 0}
    compared = {}
    for factor in FACTORS:
        pairs = [(weather_days[d][factor], v) for d, v in drying.items() if d in weather_days]
        best["days"] = max(best["days"], len(pairs))
        if len(pairs) < MIN_DAYS:
            continue
        line = fit(pairs)
        if line is None:
            continue
        compared[factor] = round(line[2], 2)
        if line[2] >= MIN_R and line[1] > 0 and (best["factor"] is None or line[2] > best["r"]):
            best = {"factor": factor, "r": round(line[2], 2), "per_unit": line[1], "days": len(pairs)}
    best["compared"] = compared  # each factor's correlation, strong enough or not
    return best


def adjusted_forecast(forecast, readings, model, weather_days, now):
    """The watering forecast ('forecast': fleet.water_forecast, at the rate the plant dried since
    its last watering) with the coming days' weather: each day dries faster or slower than that
    rate by how much sunnier (or warmer) it is than the days the rate was measured on. Adds
    plain_days (the forecast without the weather) and weather (what it went by)."""
    if not forecast or not forecast.get("days") or not model or not model.get("factor"):
        return forecast
    factor, per_unit = model["factor"], model["per_unit"]
    runs = _runs(fleet._soil_points(readings))
    if not runs:
        return forecast
    run = runs[-1]
    measured = [weather_days[d][factor] for d in {day_of(t) for t, _ in run} if d in weather_days]
    if not measured:
        return forecast
    baseline = sum(measured) / len(measured)
    rate, target = forecast["per_day"], forecast["soil"] - forecast["per_day"] * (forecast["days"] + (now - run[-1][0]) / fleet.DAY)
    soil = forecast["soil"] - rate * (now - run[-1][0]) / fleet.DAY  # about now
    floor = rate * 0.25  # a cold, dark day still dries it a little
    t, days, used = now, 0.0, []
    while soil > target and days < 60:
        day = day_of(t)
        left = (86400 - (t - time.mktime(time.strptime(day, "%Y-%m-%d")))) / fleet.DAY  # of this day
        coming = weather_days.get(day)
        day_rate = max(floor, rate + per_unit * (coming[factor] - baseline)) if coming else rate
        if coming:
            used.append(day)
        if soil - day_rate * left <= target:
            days += (soil - target) / day_rate
            break
        soil -= day_rate * left
        days += left
        t += left * fleet.DAY + 1
    label, unit, when_words = FACTORS[factor]
    return {**forecast, "days": round(days, 2), "plain_days": forecast["days"],
            "weather": {"factor": factor, "label": label, "unit": unit, "words": when_words, "r": model["r"],
                        "days_compared": model["days"], "baseline": round(baseline, 2), "forecast_days": len(used)}}


class WeatherService:
    def __init__(self, db, settings, client_factory=None):
        self.db = db
        self.settings = settings
        self._client_factory = client_factory  # the tests give a fake Open-Meteo
        self._client = None
        self.error = ""          # the last fetch's problem, '' when it went well
        self.last_try = 0.0
        self._days = (0.0, {})   # (worked out at, daily())
        self._models = {}        # device_id: (worked out at, drying_model())

    @property
    def enabled(self):
        return bool(self.settings.weather_place)

    def _http(self):
        if self._client is None:
            import httpx
            self._client = self._client_factory() if self._client_factory else httpx.AsyncClient(timeout=20)
        return self._client

    async def close(self):
        if self._client is not None:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None

    async def places(self, query):
        """Places named like 'query' (Open-Meteo's geocoding): [{name, region, country, latitude, longitude}]."""
        query = str(query or "").strip()
        if len(query) < 2:
            return []
        try:
            response = await self._http().get(PLACES_URL, params={"name": query[:80], "count": 8, "language": "en",
                                                                   "format": "json"})
            response.raise_for_status()
            results = response.json().get("results") or []
        except Exception as exc:  # noqa: BLE001
            raise WeatherError(f"Open-Meteo didn't answer: {exc or type(exc).__name__}") from None
        return [{"name": r.get("name", ""), "region": r.get("admin1", ""), "country": r.get("country", ""),
                 "latitude": round(float(r["latitude"]), ROUND_TO), "longitude": round(float(r["longitude"]), ROUND_TO)}
                for r in results if isinstance(r.get("latitude"), (int, float)) and isinstance(r.get("longitude"), (int, float))]

    async def fetch(self, past_days=None):
        """Asks Open-Meteo for the hours (FIRST_DAYS of the past at first): how many it saved."""
        if not self.enabled:
            return 0
        if past_days is None:
            span = await asyncio.to_thread(self.db.weather_span)
            past_days = FIRST_DAYS if span is None else AGAIN_DAYS
        params = {"latitude": round(self.settings.weather_latitude, ROUND_TO),
                  "longitude": round(self.settings.weather_longitude, ROUND_TO),
                  "hourly": ",".join(HOURLY), "past_days": past_days, "forecast_days": FORECAST_DAYS,
                  "timeformat": "unixtime", "timezone": "GMT"}
        self.last_try = time.time()
        try:
            response = await self._http().get(FORECAST_URL, params=params)
            if response.status_code != 200:
                reason = ""
                with contextlib.suppress(Exception):
                    reason = response.json().get("reason", "")
                raise WeatherError(f"Open-Meteo answered {response.status_code}{f': {reason}' if reason else ''}")
            hours = parse_hours(response.json())
        except WeatherError as exc:
            self.error = str(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - no network: try again later
            self.error = f"Open-Meteo didn't answer: {exc or type(exc).__name__}"
            raise WeatherError(self.error) from None
        await asyncio.to_thread(self.db.save_weather, hours)
        self.error = ""
        self._days = (0.0, {})
        self._models = {}
        return len(hours)

    async def set_place(self, place, latitude=None, longitude=None):
        """Chooses where the plants are ('': no weather; ValueError for a position that isn't one). A
        new place starts over: its hours fetched at once (WeatherError when Open-Meteo doesn't
        answer: the place is kept, and fetched again within the hour)."""
        place = str(place or "").strip()[:120]
        if place:
            try:
                latitude, longitude = float(latitude), float(longitude)
            except (TypeError, ValueError):
                raise ValueError("Choose a place from the list") from None
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                raise ValueError("That isn't a place on Earth")
            latitude, longitude = round(latitude, ROUND_TO), round(longitude, ROUND_TO)
        else:
            latitude = longitude = 0.0
        moved = (place, latitude, longitude) != (self.settings.weather_place, self.settings.weather_latitude,
                                                 self.settings.weather_longitude)
        self.settings.update({"weather_place": place, "weather_latitude": latitude, "weather_longitude": longitude})
        if moved:
            await asyncio.to_thread(self.db.clear_weather)
            self._days, self._models, self.error = (0.0, {}), {}, ""
        if place and moved:
            await self.fetch(FIRST_DAYS)
        return moved

    def days(self):
        """daily() of every hour kept, worked out again after each fetch (and hourly)."""
        made, days = self._days
        if time.monotonic() - made > MODEL_EVERY_S or not made:
            days = daily(self.db.weather())
            self._days = (time.monotonic(), days)
        return days

    def model(self, device_id, now=None):
        """drying_model() of a board's last MODEL_DAYS days, worked out hourly."""
        if not self.enabled:
            return None
        made, model = self._models.get(device_id, (0.0, None))
        if time.monotonic() - made > MODEL_EVERY_S or not made:
            now = now or time.time()
            model = drying_model(self.db.readings(device_id, since=now - MODEL_DAYS * fleet.DAY), self.days())
            self._models[device_id] = (time.monotonic(), model)
        return model

    def adjust(self, device_id, readings, forecast, now=None):
        """fleet.water_forecast() with the coming days' weather, when this plant's drying goes with it."""
        if not self.enabled or not forecast or not forecast.get("days"):
            return forecast
        now = now or time.time()
        try:
            return adjusted_forecast(forecast, readings, self.model(device_id, now), self.days(), now)
        except Exception:  # noqa: BLE001 - the plain forecast is still right
            log.exception("weather-adjusted forecast")
            return forecast

    def describe(self, since=None, until=None, place=True, now=None):
        """What the page shows: the place (unless 'place' is False: a dashboard link), the hours
        between 'since' and 'until' as [time, temperature, humidity, radiation, precipitation,
        cloud], the hour now and the coming days."""
        now = now or time.time()
        state = {"enabled": self.enabled, "error": self.error}
        if place:
            state.update(place=self.settings.weather_place, latitude=self.settings.weather_latitude,
                         longitude=self.settings.weather_longitude)
        if not self.enabled:
            return state
        span = self.db.weather_span()
        rows = self.db.weather(since if since is not None else now - 7 * fleet.DAY, until)
        state["hours"] = [[r["time"], r["temperature"], r["humidity"], r["radiation"], r["precipitation"], r["cloud"]]
                          for r in rows]
        current = self.db.weather(now - 3600, now + 1)
        state["now"] = current[-1] if current else None
        today = day_of(now)
        state["days"] = [{"day": d, **v} for d, v in sorted(self.days().items()) if d >= today][:FORECAST_DAYS]
        state["updated"] = span[2] if span else None
        return state

    def board(self, device_id, now=None):
        """A board's drying day by day with each day's weather, and the link found, for its page."""
        now = now or time.time()
        model = self.model(device_id, now) if self.enabled else None
        if model is None:
            return {"enabled": self.enabled}
        days = self.days()
        drying = daily_drying(self.db.readings(device_id, since=now - MODEL_DAYS * fleet.DAY))
        return {"enabled": True, "model": {k: v for k, v in model.items() if k != "per_unit"},
                "per_unit": model["per_unit"], "min_days": MIN_DAYS, "min_r": MIN_R,
                "days": [{"day": d, "drying": v, "sunshine": days[d]["sunshine"], "temperature": days[d]["temperature"]}
                         for d, v in sorted(drying.items()) if d in days]}


async def watch(service, period_s=600):
    """Fetches the weather every hour while a place is chosen (runs while the app does)."""
    while True:
        try:
            if service.enabled and time.time() - service.last_try >= FETCH_EVERY_S:
                await service.fetch()
        except WeatherError as exc:
            log.warning("weather: %s", exc)
        except Exception:  # noqa: BLE001
            log.exception("weather")
        await asyncio.sleep(period_s)
