"""Configuration loading from YAML file.

Reprise de l'ancien EditMind_v0 `app/config.py`, avec deux évolutions :

1. Chemin par défaut `/config/config.yaml` (au lieu de `/config.yaml`),
   surchargeable via la variable d'environnement `EDITMIND_CONFIG`.
2. Vocabulaire Gladia externalisé : si la config chargée contient
   `gladia.vocabulary_file`, ce fichier YAML est chargé (chemin résolu
   relativement au dossier du config.yaml principal) et son contenu
   est injecté dans `cfg["gladia"]["params"]`. Ça évite d'avoir ~450 entrées
   de vocabulaire métier mélangées à la configuration applicative.

Format du payload Gladia (`cfg["gladia"]["params"]`) — vérifié structurellement
identique à l'ancien `EditMind_v0_2026-08-01/config.yaml` (676 lignes, clé
`gladia.params`), lui-même envoyé tel quel à l'API Gladia par
`modules/transcriber.py::_start_transcription()` (`body = {"audio_url":
audio_url, **params}`). L'ancien format imbrique le vocabulaire ainsi (ce
n'est PAS une simple liste/dict à plat) :

    params:
      custom_vocabulary: true                  # booléen, active la fonctionnalité
      custom_vocabulary_config:
        vocabulary: [{value, intensity, language}, ...]
        default_intensity: 0.3                 # optionnel
      custom_spelling: true                    # booléen, active la fonctionnalité
      custom_spelling_config:
        spelling_dictionary: {mot: [variantes...], ...}

`_inject_vocabulary()` reconstruit cette imbrication à partir du fichier plat
`config/gladia_vocabulary.yaml` (qui stocke `custom_vocabulary:` comme liste
directe et `custom_spelling:` comme dict direct, sans les booléens ni les
clés `*_config`). Une version antérieure de cette fonction injectait la
liste/dict brut directement sous `custom_vocabulary`/`custom_spelling`
(au lieu d'un booléen + `*_config`), ce qui produisait un payload
structurellement différent de l'ancien — corrigé ici (voir
audit_archive/2_AUDIT.md §E, point ouvert du Jalon 1).
"""

import os
from pathlib import Path

import yaml

_config = None


def _default_path() -> str:
    """Chemin de config par défaut, surchargeable par EDITMIND_CONFIG."""
    return os.getenv("EDITMIND_CONFIG", "/config/config.yaml")


def _inject_vocabulary(cfg: dict, config_path: str) -> None:
    """Charge gladia.vocabulary_file (si défini) et l'injecte dans
    cfg["gladia"]["params"] avec l'imbrication booléen + *_config attendue
    par l'API Gladia (voir docstring du module)."""
    vocabulary_file = cfg.get("gladia", {}).get("vocabulary_file")
    if not vocabulary_file:
        return
    vocab_path = Path(config_path).parent / vocabulary_file
    with open(vocab_path) as f:
        vocab = yaml.safe_load(f) or {}
    params = cfg.setdefault("gladia", {}).setdefault("params", {})
    if "custom_vocabulary" in vocab:
        params["custom_vocabulary"] = True
        params["custom_vocabulary_config"] = {
            "vocabulary": vocab["custom_vocabulary"],
            # Absent de gladia_vocabulary.yaml aujourd'hui (non capturé lors de
            # l'externalisation) ; valeur reprise de l'ancien config.yaml réel
            # (custom_vocabulary_config.default_intensity: 0.3). Si le fichier
            # de vocabulaire est un jour complété avec cette clé, elle prime.
            "default_intensity": vocab.get("default_intensity", 0.3),
        }
    if "custom_spelling" in vocab:
        params["custom_spelling"] = True
        params["custom_spelling_config"] = {
            "spelling_dictionary": vocab["custom_spelling"],
        }


def load(path: str = None) -> dict:
    """Load and cache configuration from YAML file."""
    global _config
    if _config is None:
        path = path or _default_path()
        with open(path) as f:
            _config = yaml.safe_load(f)
        _inject_vocabulary(_config, path)
    return _config


def save(cfg: dict, path: str = None) -> None:
    """Save configuration to YAML file and update cache."""
    global _config
    path = path or _default_path()
    with open(path, "w") as f:
        yaml.dump(cfg, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
    _config = cfg


def reload(path: str = None) -> dict:
    """Force reload configuration."""
    global _config
    _config = None
    return load(path or _default_path())


def get(key: str, default=None):
    """Get a config value by dot-separated key. E.g. 'extract.sample_rate'."""
    cfg = load()
    for part in key.split("."):
        if isinstance(cfg, dict):
            cfg = cfg.get(part)
        else:
            return default
        if cfg is None:
            return default
    return cfg
