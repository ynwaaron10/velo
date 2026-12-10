"""Tests du site web (velo serve) : les données envoyées à la page, et le vrai service web."""

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from velo import networks, web
from velo.config import load_config


def test_network_status(fake_api: dict, config_path: Path) -> None:
    config = networks.resolve(load_config(config_path), None)
    data = web.network_status(config)  # télécharge les fichiers tout seul s'ils manquent
    assert data["network"] == {"key": "vlille", "name": "V'Lille"}
    assert data["summary"]["in_service"] == 4 and data["summary"]["total"] == 5
    assert data["summary"]["fill_rate"] == 37  # les mêmes chiffres que velo status
    first = data["stations"][0]
    assert {"id", "name", "lat", "lon", "bikes", "docks", "in_service", "state", "favorite"} <= set(first)
    assert all(s["state"] in web.STATE_KEYS.values() for s in data["stations"])
    assert any(s["lat"] is not None for s in data["stations"])  # les positions pour la carte


@pytest.fixture
def site(fake_api: dict, config_path: Path):
    """Le vrai service web, lancé sur un port libre le temps d'un test."""
    server = web.make_server(load_config(config_path), "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def call(url: str, method: str = "GET") -> tuple[int, dict | str]:
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:
            code, body = answer.status, answer.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        code, body = error.code, error.read().decode("utf-8")
    try:
        return code, json.loads(body)
    except ValueError:
        return code, body


def test_page_et_api(site: str) -> None:
    code, page = call(site + "/")
    assert code == 200 and "Vélo" in page and "/api/status" in page

    code, nets = call(site + "/api/networks")
    assert code == 200 and nets == [{"key": "vlille", "name": "V'Lille", "default": True}]

    code, data = call(site + "/api/status?network=vlille")
    assert code == 200 and len(data["stations"]) == 5


def test_favoris_partages_avec_la_commande(site: str, config_path: Path) -> None:
    assert call(site + "/api/favorites/add?network=vlille&id=3", "POST")[0] == 200
    code, data = call(site + "/api/status")
    assert [s["id"] for s in data["stations"] if s["favorite"]] == ["3"]
    # le même fichier que velo favorites
    folder = load_config(config_path).data_folder / "vlille"
    assert json.loads((folder / "favorites.json").read_text(encoding="utf-8")) == ["3"]

    code, data = call(site + "/api/favorites/add?network=vlille&id=3", "POST")
    assert code == 400 and "déjà" in data["error"]
    assert call(site + "/api/favorites/remove?network=vlille&id=3", "POST")[0] == 200


def test_erreurs_claires(site: str, fake_api: dict) -> None:
    code, data = call(site + "/api/status?network=toulouse")
    assert code == 400 and "inconnu" in data["error"]
    assert call(site + "/nimporte-quoi")[0] == 404
    assert call(site + "/api/favorites/add?network=vlille", "POST")[0] == 400  # pas de numéro

    del fake_api["https://test.local/station_status.json"]  # le réseau ne répond plus
    code, data = call(site + "/api/status")
    assert code == 502 and "injoignable" in data["error"]


def test_port_deja_pris(fake_api: dict, config_path: Path) -> None:
    config = load_config(config_path)
    first = web.make_server(config, "127.0.0.1", 0)
    try:
        with pytest.raises(Exception, match="--port"):
            web.make_server(config, "127.0.0.1", first.server_port)
    finally:
        first.server_close()
