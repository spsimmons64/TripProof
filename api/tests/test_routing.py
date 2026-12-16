import io
import json

from app import routing
from app.config import settings

ANSWER = {"code": "Ok", "routes": [{"distance": 16093.44, "duration": 1200}]}


def _ask(monkeypatch, token, osrm=""):
    asked = []

    def fake(req, timeout=None):
        asked.append(req.full_url)
        return io.BytesIO(json.dumps(ANSWER).encode())

    monkeypatch.setattr(settings, "mapbox_token", token)
    monkeypatch.setattr(settings, "osrm_url", osrm)
    monkeypatch.setattr(routing.urllib.request, "urlopen", fake)
    routing._drive.cache_clear()
    got = routing.drive((27.95, -82.46), (28.04, -82.50))
    routing._drive.cache_clear()
    return got, asked


def test_a_mapbox_token_routes_through_mapbox_directions(monkeypatch):
    got, asked = _ask(monkeypatch, "pk.TEST")
    assert got == {"minutes": 20, "miles": 10.0, "routed": True}
    assert asked[0].startswith("https://api.mapbox.com/directions/v5/mapbox/driving/-82.460000,27.950000;-82.500000,28.040000?")
    assert "access_token=pk.TEST" in asked[0]


def test_without_a_token_the_osrm_server_is_asked(monkeypatch):
    got, asked = _ask(monkeypatch, "", "https://osrm.example.org/")
    assert got["routed"] is True
    assert asked[0].startswith("https://osrm.example.org/route/v1/driving/")
