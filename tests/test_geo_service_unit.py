"""Testes unitários dedicados à validação de CEP, limites WGS-84 e geocodificação."""

import os
import sys
from unittest.mock import MagicMock

import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from pertoja.services import geo


def _fake_response(status_code: int, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload if payload is not None else {}
    return resp


def test_is_valid_lat_lng_and_parse_valid_coords():
    assert geo._is_valid_lat_lng(0.0, 0.0) is True
    assert geo._is_valid_lat_lng(-90.0, -180.0) is True
    assert geo._is_valid_lat_lng(90.0, 180.0) is True
    assert geo._is_valid_lat_lng(90.1, 0.0) is False
    assert geo._is_valid_lat_lng(0.0, -180.1) is False
    assert geo._is_valid_lat_lng(float("nan"), 0.0) is False
    assert geo._is_valid_lat_lng(0.0, float("inf")) is False

    assert geo._parse_valid_coords("0", "0") == (0.0, 0.0)
    assert geo._parse_valid_coords("-15.7942", "-47.8822") == (-15.7942, -47.8822)
    assert geo._parse_valid_coords("", "-47.88") is None
    assert geo._parse_valid_coords(None, "-47.88") is None
    assert geo._parse_valid_coords("abc", "-47.88") is None
    assert geo._parse_valid_coords("999", "-47.88") is None
    assert geo._parse_valid_coords("nan", "10") is None


def test_geocode_address_rejects_out_of_bounds_nominatim_and_caches_valid(monkeypatch):
    geo.reset_nominatim_throttle()
    saved = []
    monkeypatch.setattr(geo, "get_cached_geocode", lambda _q: None)
    monkeypatch.setattr(geo, "save_cached_geocode", lambda *args, **kwargs: saved.append((args, kwargs)))
    monkeypatch.setattr(geo, "_throttle_nominatim_request", lambda: None)

    fake_req = MagicMock()
    fake_req.get.side_effect = [
        _fake_response(200, [{"lat": "95.0", "lon": "-47.88"}]),
        _fake_response(200, [{"lat": "-15.7942", "lon": "-47.8822"}]),
    ]
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)

    lat, lng = geo.geocode_address("Rua das Flores 120", city="Brasília", state="DF")
    assert (lat, lng) == (-15.7942, -47.8822)
    assert len(saved) >= 1
    assert saved[0][0][1] == -15.7942
    assert saved[0][0][2] == -47.8822


def test_geocode_address_returns_fallback_and_uses_cache(monkeypatch):
    monkeypatch.setattr(geo, "get_cached_geocode", lambda q: (-23.55, -46.63) if q == "Av Paulista" else None)
    assert geo.geocode_address("Av Paulista") == (-23.55, -46.63)

    monkeypatch.setattr(geo, "get_cached_geocode", lambda _q: None)
    monkeypatch.setattr(geo, "_throttle_nominatim_request", lambda: None)
    fake_req = MagicMock()
    fake_req.get.side_effect = requests.ConnectionError("timeout")
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)

    assert geo.geocode_address("Inexistente", fallback=(-1.0, -2.0)) == (-1.0, -2.0)
    assert geo.geocode_address("Inexistente") == (None, None)


def test_lookup_cep_and_coords_rejects_invalid_cep_without_http(monkeypatch):
    fake_req = MagicMock()
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)

    for bad in ("", "123", "123456789", "abc-defg"):
        assert geo.lookup_cep_and_coords(bad) is None
    fake_req.get.assert_not_called()


def test_lookup_cep_and_coords_strips_formatting_and_uses_viacep_then_geocode(monkeypatch):
    fake_req = MagicMock()
    fake_req.get.return_value = _fake_response(
        200,
        {
            "cep": "01310-100",
            "logradouro": "Avenida Paulista",
            "bairro": "Bela Vista",
            "localidade": "São Paulo",
            "uf": "SP",
        },
    )
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)
    monkeypatch.setattr(geo, "geocode_address", lambda **_kw: (-23.5614, -46.6559))

    res = geo.lookup_cep_and_coords("01310-100")
    assert res is not None
    assert res["lat"] == -23.5614
    assert res["lng"] == -46.6559
    assert "01310100" in fake_req.get.call_args.args[0]


def test_lookup_cep_and_coords_falls_back_to_brasilapi_and_rejects_bad_coords(monkeypatch):
    fake_req = MagicMock()
    fake_req.get.side_effect = [
        _fake_response(200, {"erro": True}),
        _fake_response(
            200,
            {
                "cep": "70040900",
                "street": "Quadra 1",
                "neighborhood": "Asa Sul",
                "city": "Brasília",
                "state": "DF",
                "ibge": {"city": "5300108"},
                "location": {"coordinates": {"latitude": "999.0", "longitude": "-47.88"}},
            },
        ),
        _fake_response(
            200,
            {
                "location": {"coordinates": {"latitude": "-15.80", "longitude": "-47.89"}},
            },
        ),
    ]
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)
    monkeypatch.setattr(geo, "geocode_address", lambda **_kw: (None, None))

    res = geo.lookup_cep_and_coords("70.040-900")
    assert res is not None
    assert res["ibge"] == "5300108"
    assert res["lat"] == -15.80
    assert res["lng"] == -47.89
    assert res.get("aproximado") is None


def test_lookup_cep_and_coords_marks_approximate_when_only_city_geocode_succeeds(monkeypatch):
    fake_req = MagicMock()
    fake_req.get.side_effect = [
        _fake_response(200, {"logradouro": "", "bairro": "", "localidade": "Goiânia", "uf": "GO"}),
        _fake_response(200, {"location": {"coordinates": {"latitude": "nan", "longitude": "-49.26"}}}),
    ]
    monkeypatch.setattr(geo, "resolve_compat", lambda *_args: fake_req)
    monkeypatch.setattr(geo, "geocode_address", lambda **_kw: (-16.6869, -49.2648))

    res = geo.lookup_cep_and_coords("74000-000")
    assert res is not None
    assert res["aproximado"] is True
    assert (res["lat"], res["lng"]) == (-16.6869, -49.2648)
