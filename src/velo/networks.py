"""Plusieurs réseaux de vélos (fonctionnalité avancée).

V'Lille n'est qu'un réseau parmi des centaines qui publient au format GBFS :
Vélib' à Paris, Vélo'v à Lyon, V3 à Bordeaux... Comme gbfs.py sait déjà lire
n'importe quel flux GBFS, il suffit de retenir une liste de réseaux, chacun avec :
- un nom court, tapé dans les commandes : "vlille", "velib" ;
- un nom complet, affiché à l'écran : "V'Lille", "Vélib' Métropole" ;
- l'adresse de son sommaire gbfs.json.

Où est rangée cette liste ?
- le réseau de config.yaml est toujours là : c'est le réseau « de base » ;
- les réseaux ajoutés avec `velo network add` vont dans networks.json, dans le
  dossier de données. Comme favorites.json, c'est l'outil qui gère ce fichier :
  on ne réécrit jamais config.yaml, que l'utilisateur modifie à la main.

Chaque réseau a son propre dossier (vlille/, velib/...) : ses trois fichiers
GBFS, ses favoris et son historique restent donc séparés, sans rien changer
au reste du code.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from velo.config import Config, slugify
from velo.errors import VeloError

log = logging.getLogger(__name__)

FILE_NAME = "networks.json"
# Un nom court : des minuscules, des chiffres, des tirets. Exemples : "velib", "velo-v".
_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")


@dataclass(frozen=True)
class Network:
    """Un réseau connu de l'outil. Exemple : Network("velib", "Vélib' Métropole", "https://...")"""

    key: str
    name: str
    gbfs_url: str
    from_config: bool = False  # True pour le réseau de config.yaml (impossible à retirer)


@dataclass
class Registry:
    """Tous les réseaux connus, et le nom court du réseau par défaut."""

    networks: dict[str, Network]
    default: str

    def get(self, key: str) -> Network:
        """Renvoie un réseau par son nom court, ou une erreur claire qui liste les choix."""
        if key not in self.networks:
            raise VeloError(
                f"Réseau « {key} » inconnu. Réseaux disponibles : {', '.join(self.networks)}. "
                "Ajoutez-en un avec : velo network add <nom> <url>"
            )
        return self.networks[key]


# --- Lire et écrire networks.json -------------------------------------------------------


def registry_path(config: Config) -> Path:
    """L'emplacement du fichier. Exemple : ~/.local/share/velo/networks.json"""
    return config.data_folder / FILE_NAME


def config_network(config: Config) -> Network:
    """Le réseau écrit dans config.yaml. Son nom court vient de son nom : "V'Lille" -> "vlille"."""
    return Network(slugify(config.network_name), config.network_name, config.gbfs_url,
                   from_config=True)


def load_registry(config: Config) -> Registry:
    """Lit networks.json et y ajoute le réseau de config.yaml.

    Pas de fichier : seul le réseau de config.yaml existe, et c'est le réseau par défaut.
    Fichier abîmé : même chose, avec un avertissement dans le journal.
    """
    base = config_network(config)
    networks = {base.key: base}
    default = base.key
    path = registry_path(config)
    if not path.exists():
        return Registry(networks, default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("networks", {}), dict):
            raise ValueError("structure inattendue")
    except (OSError, ValueError) as exc:
        log.warning("Fichier des réseaux illisible (%s) : %s. Seul %s est utilisé.",
                    path, exc, base.name)
        return Registry(networks, default)

    for key, raw in data.get("networks", {}).items():
        if key == base.key:
            continue  # le réseau de config.yaml a toujours le dernier mot
        if (not isinstance(raw, dict) or not isinstance(raw.get("gbfs_url"), str)
                or not _KEY.match(str(key))):
            log.warning("Réseau « %s » ignoré dans %s (mal décrit)", key, path.name)
            continue
        networks[key] = Network(key, str(raw.get("name") or key), raw["gbfs_url"])
    if data.get("default") in networks:
        default = data["default"]
    return Registry(networks, default)


def save_registry(config: Config, registry: Registry) -> None:
    """Écrit networks.json. Le réseau de config.yaml n'y est pas recopié : il vit dans config.yaml."""
    content = {
        "default": registry.default,
        "networks": {
            n.key: {"name": n.name, "gbfs_url": n.gbfs_url}
            for n in registry.networks.values()
            if not n.from_config
        },
    }
    path = registry_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


# --- Les actions de velo network ----------------------------------------------------------


def check_key(key: str) -> str:
    """Vérifie un nom court tapé par l'utilisateur. Exemple : "Velib" -> "velib" ; "v l" -> erreur."""
    key = key.strip().lower()
    if not _KEY.match(key):
        raise VeloError(
            f"Nom de réseau invalide : « {key} » "
            "(minuscules, chiffres et tirets, 30 caractères au plus ; exemple : velib)."
        )
    return key


def check_url(url: str) -> str:
    """Vérifie l'adresse du sommaire gbfs.json : elle doit commencer par http(s)://."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise VeloError(f"Adresse invalide : « {url} » (une adresse http(s) est attendue).")
    return url


def add_network(config: Config, key: str, url: str, name: str | None = None) -> Network:
    """Prépare l'ajout d'un réseau : vérifie le nom et l'adresse, refuse les doublons.

    Le téléchargement des trois fichiers est fait par commands.py, AVANT d'appeler
    save_registry : un réseau injoignable n'est donc jamais enregistré.
    """
    registry = load_registry(config)
    key, url = check_key(key), check_url(url)
    if key in registry.networks:
        raise VeloError(f"Le réseau « {key} » existe déjà. Voir : velo network list")
    return Network(key, (name or key).strip() or key, url)


def register(config: Config, network: Network) -> None:
    """Enregistre un réseau dans networks.json (après un téléchargement réussi)."""
    registry = load_registry(config)
    registry.networks[network.key] = network
    save_registry(config, registry)
    log.debug("Réseau ajouté : %s (%s)", network.key, network.gbfs_url)


def remove_network(config: Config, key: str) -> Network:
    """Retire un réseau de la liste. Ses données (favoris, historique) restent sur le disque.

    Deux refus : le réseau de config.yaml (il faut modifier config.yaml),
    et le réseau par défaut (il faut d'abord en choisir un autre).
    """
    registry = load_registry(config)
    network = registry.get(check_key(key))
    if network.from_config:
        raise VeloError(
            f"« {network.key} » est le réseau de config.yaml : modifiez config.yaml pour le changer."
        )
    if network.key == registry.default:
        raise VeloError(
            f"« {network.key} » est le réseau par défaut. "
            "Choisissez-en d'abord un autre avec : velo network default <nom>"
        )
    del registry.networks[network.key]
    save_registry(config, registry)
    log.debug("Réseau retiré : %s", network.key)
    return network


def set_default(config: Config, key: str) -> Network:
    """Change le réseau utilisé quand on ne précise pas --network."""
    registry = load_registry(config)
    network = registry.get(check_key(key))
    registry.default = network.key
    save_registry(config, registry)
    log.debug("Réseau par défaut : %s", network.key)
    return network


# --- Choisir le réseau d'une commande ------------------------------------------------------


def resolve(config: Config, key: str | None) -> Config:
    """Renvoie la config de la commande, tournée vers le bon réseau.

    Même règle de priorité que pour les autres réglages :
    1. l'option --network tapée ; 2. sinon, le réseau par défaut (velo network default) ;
    3. sinon, le réseau de config.yaml.
    dataclasses.replace fabrique une copie de la config avec 3 champs changés :
    toutes les commandes utilisent ensuite config.gbfs_url et config.network_folder
    sans savoir qu'il existe plusieurs réseaux.
    """
    registry = load_registry(config)
    network = registry.get(check_key(key)) if key else registry.get(registry.default)
    return dataclasses.replace(
        config, network_name=network.name, gbfs_url=network.gbfs_url, network_key=network.key
    )
