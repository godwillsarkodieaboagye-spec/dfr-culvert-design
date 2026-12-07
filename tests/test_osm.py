import json

from culvert.catchment import fetch_osm_waterways


class Resp:
    def __init__(self, code, payload=None):
        self.status_code, self._p = code, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}", response=self)

    def json(self):
        return self._p


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append((url, headers))
        return self.responses.pop(0)


OK = {"elements": [{"geometry": [{"lat": 6.6, "lon": -0.7}, {"lat": 6.61, "lon": -0.71}]}]}


def test_falls_back_to_second_server(tmp_path, monkeypatch):
    monkeypatch.setenv("DEM_CACHE_DIR", str(tmp_path))
    s = Session([Resp(406), Resp(200, OK)])
    g, note = fetch_osm_waterways((-0.8, 6.5, -0.6, 6.7), endpoints=("https://a.example/x", "https://b.example/x"),
                                  session=s)
    assert g is not None and "1 OpenStreetMap waterways" in note
    assert all(h["User-Agent"].startswith("DFR-Culvert-Design") for _, h in s.calls)
    # cached: no further requests
    s2 = Session([])
    g2, _ = fetch_osm_waterways((-0.8, 6.5, -0.6, 6.7), endpoints=("https://a.example/x",), session=s2)
    assert g2 is not None and s2.calls == []


def test_retries_when_busy(tmp_path, monkeypatch):
    monkeypatch.setenv("DEM_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr("time.sleep", lambda s: None)
    s = Session([Resp(429), Resp(200, OK)])
    g, _ = fetch_osm_waterways((-0.8, 6.5, -0.6, 6.7), endpoints=("https://a.example/x",), session=s)
    assert g is not None and len(s.calls) == 2


def test_all_servers_fail_gives_clear_note(tmp_path, monkeypatch):
    monkeypatch.setenv("DEM_CACHE_DIR", str(tmp_path))
    s = Session([Resp(406), Resp(500)])
    g, note = fetch_osm_waterways((-0.8, 6.5, -0.6, 6.7), endpoints=("https://a.example/x", "https://b.example/x"),
                                  session=s)
    assert g is None and "a.example: HTTPError 406" in note and "continues without" in note
