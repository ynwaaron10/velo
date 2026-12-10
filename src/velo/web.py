"""velo serve : le site web de Vélo (fonctionnalité avancée « service web »).

Le site est une seule page (site.html) qui s'ouvre dans le navigateur. La page
ne calcule rien elle-même : elle demande les données à un petit service web,
lancé par `velo serve` sur l'ordinateur, qui réutilise le code de l'outil.

    GET  /                                   la page du site
    GET  /api/networks                       les réseaux (comme velo network list)
    GET  /api/status?network=vlille          l'état de toutes les stations, en direct
    POST /api/favorites/add?network=..&id=.. ajoute un favori (comme velo favorites add)
    POST /api/favorites/remove?network=..&id=..

Pourquoi le module http.server de Python plutôt que FastAPI ? Il est livré avec
Python : rien de plus à installer, et l'outil reste aussi simple à installer
qu'avant. Pour quatre adresses, c'est largement suffisant.
"""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, urlparse

from velo import favorites, gbfs, networks, states
from velo.config import Config
from velo.errors import VeloError
from velo.models import StationInfo

log = logging.getLogger(__name__)

# Le mot de states.state_label -> une clé courte pour la page (couleur, filtre).
STATE_KEYS = {
    "": "ok",
    "presque vide": "low_bikes",
    "vide": "empty",
    "presque pleine": "low_docks",
    "pleine": "full",
    "hors service": "out",
}


# --- Les données, prêtes à être envoyées en JSON ------------------------------------------


def list_networks(config: Config) -> list[dict[str, Any]]:
    """Les réseaux connus. Exemple : [{"key": "vlille", "name": "V'Lille", "default": True}]"""
    registry = networks.load_registry(config)
    return [
        {"key": n.key, "name": n.name, "default": n.key == registry.default}
        for n in registry.networks.values()
    ]


def load_stations(config: Config) -> dict[str, StationInfo]:
    """Les stations du réseau. Si leurs fichiers manquent, on les télécharge d'abord."""
    try:
        return gbfs.load_stations(config.network_folder)
    except VeloError:
        log.info("Fichiers de %s absents : téléchargement", config.network_name)
        gbfs.download_static_files(config.gbfs_url, config.network_folder)
        return gbfs.load_stations(config.network_folder)


def network_status(config: Config) -> dict[str, Any]:
    """L'état de toutes les stations d'un réseau, en direct : tout ce dont la page a besoin."""
    stations = load_stations(config)
    snapshot = gbfs.fetch_snapshot(config.gbfs_url)
    summary = states.summarize(snapshot)
    favs = set(favorites.load_favorites(config.network_folder))

    rows = []
    for status in snapshot.stations:
        info = stations.get(status.station_id)
        label = states.state_label(status, config.low_bikes, config.low_docks)
        rows.append({
            "id": status.station_id,
            "name": states.station_name(stations, status.station_id),
            "lat": info.lat if info else None,
            "lon": info.lon if info else None,
            "bikes": status.bikes,
            "docks": status.docks,
            "in_service": not states.is_out_of_service(status),
            "state": STATE_KEYS.get(label, "ok"),
            "label": label or "en service",
            "favorite": status.station_id in favs,
        })
    rows.sort(key=lambda r: r["name"].lower())

    return {
        "network": {"key": config.network_key, "name": config.network_name},
        "updated": snapshot.last_updated.isoformat(),
        "low_bikes": config.low_bikes,
        "low_docks": config.low_docks,
        "summary": {
            "total": summary.total,
            "in_service": summary.in_service,
            "out_of_service": summary.out_of_service,
            "empty": summary.empty,
            "full": summary.full,
            "bikes": summary.bikes,
            "docks": summary.docks,
            "fill_rate": round(summary.fill_rate),
        },
        "stations": rows,
    }


def change_favorite(config: Config, action: str, station_id: str) -> dict[str, Any]:
    """Ajoute ou retire un favori : les mêmes règles et le même fichier que velo favorites."""
    if action == "add":
        favorites.add_favorite(config.network_folder, station_id, load_stations(config))
    else:
        favorites.remove_favorite(config.network_folder, station_id)
    return {"favorites": favorites.load_favorites(config.network_folder)}


# --- Le service web -------------------------------------------------------------------------


def site_page() -> bytes:
    """La page du site, livrée avec le paquet (src/velo/site.html)."""
    return resources.files("velo").joinpath("site.html").read_bytes()


class Handler(BaseHTTPRequestHandler):
    """Répond aux demandes du navigateur. `config` est fixé par make_server."""

    config: Config

    def do_GET(self) -> None:  # noqa: N802 (nom imposé par http.server)
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._send(HTTPStatus.OK, site_page(), "text/html; charset=utf-8")
        elif url.path == "/api/networks":
            self._answer(lambda: list_networks(self.config))
        elif url.path == "/api/status":
            self._answer(lambda: network_status(self._network(url.query)))
        else:
            self._json(HTTPStatus.NOT_FOUND, {"error": "Adresse inconnue."})

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        action = url.path.removeprefix("/api/favorites/")
        if not url.path.startswith("/api/favorites/") or action not in ("add", "remove"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "Adresse inconnue."})
            return
        station_id = parse_qs(url.query).get("id", [""])[0].strip()
        if not station_id:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "Numéro de station manquant."})
            return
        self._answer(lambda: change_favorite(self._network(url.query), action, station_id))

    def _network(self, query: str) -> Config:
        """La config tournée vers le réseau demandé (?network=velib), sinon le réseau par défaut."""
        key = parse_qs(query).get("network", [""])[0] or None
        return networks.resolve(self.config, key)

    def _answer(self, compute: Any) -> None:
        """Calcule la réponse ; une erreur de Vélo devient un message clair, jamais une trace."""
        try:
            self._json(HTTPStatus.OK, compute())
        except gbfs.NetworkError as exc:
            log.warning("Service web : %s", exc)
            self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
        except VeloError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception as exc:  # un bug imprévu ne fait pas tomber le site
            log.error("Erreur inattendue du service web : %r", exc, exc_info=True)
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Erreur inattendue (voir velo.log)."})

    def _json(self, code: HTTPStatus, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _send(self, code: HTTPStatus, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        log.debug("Service web : " + format, *args)  # dans velo.log, pas à l'écran


def make_server(config: Config, host: str, port: int) -> ThreadingHTTPServer:
    """Prépare le service web. port=0 : un port libre au hasard (pratique pour les tests)."""
    handler = type("VeloHandler", (Handler,), {"config": config})
    try:
        return ThreadingHTTPServer((host, port), handler)
    except OSError as exc:
        raise VeloError(
            f"Impossible de démarrer le site sur le port {port} ({exc.strerror}). "
            f"Essayez un autre port : velo serve --port {port + 1}"
        ) from exc
