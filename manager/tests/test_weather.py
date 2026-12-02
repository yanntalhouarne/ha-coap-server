"""The weather where the plants are (weather.py): Open-Meteo's hours kept, each plant's drying
compared with the sunshine and the temperature, and the watering forecast with the coming days."""

import time

import httpx
import pytest

from hacoap_manager import fleet, weather
from hacoap_manager.app import create_app, create_services

CHANGE = {"X-HACoap": "1"}
DAY = 86400


def midnight(days_ago, now=None):
    """Local midnight 'days_ago' days before today."""
    lt = time.localtime(now or time.time())
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - days_ago, 0, 0, 0, 0, 0, -1))


def sunshine_of(i):
    """A made-up day's sunshine (kWh/m²): sunny and dull days mixed."""
    return [1.0, 4.0, 2.0, 6.0, 0.5, 5.0, 3.0][i % 7]


def hours_for(first_day, count, sunshine=sunshine_of, temperature=lambda i: 10 + (i % 5)):
    """Hourly weather for 'count' days from local midnight 'first_day' days ago, each day's
    radiation adding up to its sunshine."""
    hours = []
    for i in range(count):
        start = midnight(first_day - i)
        for hour in range(24):
            sun = sunshine(i) * 1000 / 12 if 6 <= hour < 18 else 0.0  # W/m² for 12 hours
            hours.append({"time": int(start + hour * 3600), "temperature": float(temperature(i)), "humidity": 70.0,
                          "radiation": sun, "precipitation": 0.0, "cloud": 50.0})
    return hours


def readings_drying(first_day, count, rate_of, top=80.0, bottom=30.0):
    """Hourly soil readings: it dries rate_of(i) % on day i, and is watered back to 'top' under 'bottom'."""
    readings, soil = [], top
    for i in range(count):
        start = midnight(first_day - i)
        for hour in range(24):
            if soil < bottom:
                soil = top
            readings.append({"time": start + hour * 3600 + 600, "soil_moisture": round(soil, 2), "battery": 90,
                             "air_humidity": 50, "temperature": 20, "power": ""})
            soil -= rate_of(i) / 24
    return readings


def test_parse_and_days():
    data = {"hourly": {"time": [0, 3600], "temperature_2m": [1.5, None], "relative_humidity_2m": [80, 81],
                       "shortwave_radiation": [0, 100], "precipitation": [0.2, 0], "cloud_cover": [100, 90]}}
    assert weather.parse_hours(data) == [
        {"time": 0, "temperature": 1.5, "humidity": 80.0, "radiation": 0.0, "precipitation": 0.2, "cloud": 100.0},
        {"time": 3600, "temperature": None, "humidity": 81.0, "radiation": 100.0, "precipitation": 0.0, "cloud": 90.0}]
    days = weather.daily(hours_for(3, 3) + hours_for(0, 1)[:5])  # today: only 5 hours, left out
    assert len(days) == 3
    first = days[weather.day_of(midnight(3))]
    assert first["sunshine"] == pytest.approx(1.0) and first["temperature"] == 10 and first["high"] == 10


def test_a_plant_that_dries_faster_on_sunny_days():
    days = weather.daily(hours_for(40, 40))
    readings = readings_drying(40, 40, lambda i: 2 + 1.5 * sunshine_of(i))
    drying = weather.daily_drying(readings)
    assert len(drying) >= 30  # the days it was watered: their longer part
    model = weather.drying_model(readings, days)
    assert model["factor"] == "sunshine" and model["r"] > 0.9 and model["per_unit"] == pytest.approx(1.5, rel=0.15)
    # The temperature here doesn't go with it
    assert model["compared"]["temperature"] < weather.MIN_R


def test_no_link_no_change():
    days = weather.daily(hours_for(40, 40))
    readings = readings_drying(40, 40, lambda i: 3.0 + (0.4 if i % 3 == 0 else -0.4))  # nothing to do with the sun
    model = weather.drying_model(readings, days)
    assert model["factor"] is None and model["days"] >= weather.MIN_DAYS
    forecast = fleet.water_forecast(readings, 25, time.time())
    assert weather.adjusted_forecast(forecast, readings, model, days, time.time()) is forecast
    # And too few days: nothing believed yet
    short = readings_drying(5, 5, lambda i: 2 + 1.5 * sunshine_of(i))
    assert weather.drying_model(short, weather.daily(hours_for(5, 5)))["factor"] is None


def test_sunny_days_ahead_bring_the_watering_closer():
    now = midnight(0) + 9 * 3600  # 9 in the morning
    rate = lambda i: 2 + 1.5 * sunshine_of(i)  # noqa: E731
    readings = [r for r in readings_drying(40, 41, rate, bottom=5) if r["time"] <= now]
    past = hours_for(40, 40)
    model = weather.drying_model(readings, weather.daily(past))
    forecast = fleet.water_forecast(readings, 20, now)
    assert forecast["days"] > 1
    sunny = weather.daily(past + hours_for(0, 8, sunshine=lambda i: 7.0))
    dull = weather.daily(past + hours_for(0, 8, sunshine=lambda i: 0.2))
    soon = weather.adjusted_forecast(forecast, readings, model, sunny, now)
    late = weather.adjusted_forecast(forecast, readings, model, dull, now)
    assert soon["days"] < forecast["days"] < late["days"]
    assert soon["plain_days"] == forecast["days"] and soon["weather"]["factor"] == "sunshine"
    assert soon["weather"]["forecast_days"] >= 1


class FakeOpenMeteo:
    def __init__(self):
        self.asked = []
        self.status = 200

    def __call__(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        self.asked.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": True, "reason": "Too many requests"})
        if "geocoding" in request.url.host:
            return httpx.Response(200, json={"results": [
                {"name": "Lyon", "admin1": "Auvergne-Rhône-Alpes", "country": "France", "latitude": 45.74846, "longitude": 4.84671}]})
        past = int(request.url.params["past_days"])
        hours = hours_for(past, past + 7, sunshine=lambda i: sunshine_of(i - past + 40))  # the same days as the plant's
        return httpx.Response(200, json={"hourly": {
            "time": [h["time"] for h in hours], "temperature_2m": [h["temperature"] for h in hours],
            "relative_humidity_2m": [h["humidity"] for h in hours], "shortwave_radiation": [h["radiation"] for h in hours],
            "precipitation": [h["precipitation"] for h in hours], "cloud_cover": [h["cloud"] for h in hours]}})


@pytest.fixture
def services(tmp_path):
    services = create_services(tmp_path / "data", discover=None)
    services.weather._client_factory = FakeOpenMeteo()
    yield services
    services.console.close()
    services.db.close()


def client_for(services, address="127.0.0.1", base_url="http://127.0.0.1:8710"):
    app = create_app(services, background_tasks=False, on_quit=lambda: None, port=8710)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(address, 50000)), base_url=base_url)


async def test_choosing_the_place_and_the_forecast_with_the_weather(services):
    fake = services.weather._client_factory
    services.db.upsert_device("aa", name="ha-coap-1", plant="Basil", address="fd00::1", water_below=20)
    for r in readings_drying(40, 41, lambda i: 2 + 1.5 * sunshine_of(i), bottom=5):
        if r["time"] <= time.time():
            services.db.add_reading("aa", 90, r["soil_moisture"], 50, 20, when=r["time"])
    async with client_for(services) as local:
        assert (await local.get("/api/weather")).json()["enabled"] is False
        found = (await local.get("/api/weather/places", params={"q": "Lyon"})).json()
        assert found == [{"name": "Lyon", "region": "Auvergne-Rhône-Alpes", "country": "France",
                          "latitude": 45.75, "longitude": 4.85}]
        bad = await local.put("/api/weather", json={"place": "Lyon"}, headers=CHANGE)
        assert bad.status_code == 400
        chosen = await local.put("/api/weather", json={"place": "Lyon, France", "latitude": 45.74846, "longitude": 4.84671},
                                 headers=CHANGE)
        assert chosen.status_code == 200, chosen.text
        state = chosen.json()
        assert state["place"] == "Lyon, France" and state["hours"] and len(state["days"]) >= 5
        sent = fake.asked[-1].url.params
        assert sent["latitude"] == "45.75" and sent["longitude"] == "4.85" and sent["past_days"] == str(weather.FIRST_DAYS)
        assert services.db.weather_span() is not None
        details = (await local.get("/api/devices/aa/details")).json()
        forecast = details["health"]["water_forecast"]
        assert forecast["weather"]["factor"] == "sunshine" and "plain_days" in forecast
        board = (await local.get("/api/devices/aa/weather")).json()
        assert board["model"]["factor"] == "sunshine" and len(board["days"]) >= weather.MIN_DAYS
        # Open-Meteo down: the place is kept, the error said
        fake.status = 429
        with pytest.raises(weather.WeatherError):
            await services.weather.fetch()
        assert "429" in (await local.get("/api/weather")).json()["error"]
        # No weather any more: its hours go
        off = await local.put("/api/weather", json={"place": ""}, headers=CHANGE)
        assert off.json()["enabled"] is False and services.db.weather_span() is None
        assert "weather" not in ((await local.get("/api/devices/aa/details")).json()["health"]["water_forecast"] or {})


async def test_a_dashboard_link_sees_the_weather_but_not_where(services, tmp_path):
    from hacoap_manager import remote
    services.remote = remote.RemoteAccess(services.data_dir, networks=lambda: [
        {"network": "192.168.50.0/24", "address": "192.168.50.178", "interface": "eth0", "kind": "lan"}])
    async with client_for(services) as local:
        await local.put("/api/weather", json={"place": "Lyon, France", "latitude": 45.75, "longitude": 4.85}, headers=CHANGE)
        await local.put("/api/remote-access", json={"enabled": True, "networks": ["192.168.50.0/24"],
                                                    "password": "correct horse battery"}, headers=CHANGE)
        key = (await local.post("/api/remote-access/links", json={"name": "Wall"}, headers=CHANGE)).json()["link"]["key"]
    async with client_for(services, "192.168.50.20", "http://192.168.50.178:8710") as tablet:
        state = (await tablet.get("/api/weather", headers={"X-HACoap-Key": key})).json()
        assert state["hours"] and "place" not in state and "latitude" not in state
        assert (await tablet.get("/api/weather/places", params={"q": "x"}, headers={"X-HACoap-Key": key})).status_code == 403
        assert (await tablet.put("/api/weather", json={"place": ""}, headers={**CHANGE, "X-HACoap-Key": key})).status_code == 403
