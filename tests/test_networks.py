"""Tests de networks.py : liste des réseaux, réseau par défaut, choix avec --network."""

from pathlib import Path

import pytest

from velo import gbfs, networks
from velo.config import Config, parse_config
from velo.errors import VeloError

VELIB_URL = "https://exemple.test/velib/gbfs.json"


@pytest.fixture
def config(tmp_path: Path) -> Config:
    """Une config V'Lille dont le dossier de données est temporaire."""
    return parse_config({"data": {"folder": str(tmp_path)}})


def test_sans_fichier_seul_le_reseau_de_config(config: Config) -> None:
    registry = networks.load_registry(config)
    assert list(registry.networks) == ["vlille"]
    assert registry.default == "vlille"
    assert registry.networks["vlille"].from_config


def test_ajout_puis_resolve(config: Config) -> None:
    network = networks.add_network(config, "Velib", VELIB_URL, "Vélib' Métropole")
    assert network.key == "velib"  # le nom court est mis en minuscules
    networks.register(config, network)

    velib = networks.resolve(config, "velib")
    assert velib.gbfs_url == VELIB_URL
    assert velib.network_name == "Vélib' Métropole"
    # dossier séparé : favoris et historique ne se mélangent pas
    assert velib.network_folder == config.data_folder / "velib"
    # sans --network : toujours V'Lille, rien ne change pour les autres commandes
    assert networks.resolve(config, None).network_folder == config.data_folder / "vlille"


def test_reseau_par_defaut(config: Config) -> None:
    networks.register(config, networks.Network("velib", "Vélib'", VELIB_URL))
    networks.set_default(config, "velib")
    assert networks.resolve(config, None).network_key == "velib"
    # --network garde la priorité sur le réseau par défaut
    assert networks.resolve(config, "vlille").network_key == "vlille"


def test_refus(config: Config) -> None:
    networks.register(config, networks.Network("velib", "Vélib'", VELIB_URL))
    with pytest.raises(VeloError, match="existe déjà"):
        networks.add_network(config, "velib", VELIB_URL)
    with pytest.raises(VeloError, match="invalide"):
        networks.add_network(config, "mon reseau", VELIB_URL)
    with pytest.raises(VeloError, match="http"):
        networks.add_network(config, "lyon", "pas-une-adresse")
    with pytest.raises(VeloError, match="inconnu"):
        networks.resolve(config, "toulouse")
    with pytest.raises(VeloError, match="config.yaml"):
        networks.remove_network(config, "vlille")
    networks.set_default(config, "velib")
    with pytest.raises(VeloError, match="par défaut"):
        networks.remove_network(config, "velib")


def test_retrait(config: Config) -> None:
    networks.register(config, networks.Network("velib", "Vélib'", VELIB_URL))
    networks.remove_network(config, "velib")
    assert list(networks.load_registry(config).networks) == ["vlille"]


def test_fichier_abime(config: Config) -> None:
    networks.registry_path(config).write_text("{pas du json", encoding="utf-8")
    assert list(networks.load_registry(config).networks) == ["vlille"]


def test_vehicle_types_facultatif(fake_api: dict, tmp_path: Path) -> None:
    """Un vieux flux GBFS (1.0) sans vehicle_types est accepté quand même."""
    feeds = fake_api["https://test.local/gbfs.json"]["data"]["fr"]["feeds"]
    feeds[:] = [f for f in feeds if f["name"] != "vehicle_types"]
    gbfs.download_static_files("https://test.local/gbfs.json", tmp_path)
    assert (tmp_path / "station_information.json").exists()
    assert not (tmp_path / "vehicle_types.json").exists()
    assert gbfs.static_files_date(tmp_path) is not None


def test_date_lastupdatedother_de_velib() -> None:
    """Vélib' écrit « lastUpdatedOther » au lieu de « last_updated » : accepté aussi."""
    data = {
        "lastUpdatedOther": 1796381756,
        "ttl": 3600,
        "data": {"stations": [{
            "station_id": 213688169, "num_bikes_available": 0, "num_docks_available": 32,
            "is_installed": 1, "is_renting": 1, "is_returning": 1, "last_reported": 1796378503,
        }]},
    }
    snapshot = gbfs.parse_station_status(data)
    assert snapshot.last_updated.timestamp() == 1796381756
    assert snapshot.stations[0].station_id == "213688169"
    assert snapshot.stations[0].docks == 32
