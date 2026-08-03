"""Tests pour sequence_manager (Option C XMEML chirurgical).

Couvre :
  - _slugify_axis : nettoyage suffixe version
  - _next_version : increment majeur/mineur

Tests rewrite_pathurls supprimes (dependaient de build_xmeml_from_timeline,
fonction OTIO retiree). A reecrire avec chargement XML direct si besoin.

Pour lancer :
  docker exec editmind python3 -m pytest \\
    /app/modules/narrative/tests/test_sequence_manager.py -v
"""
from __future__ import annotations

import os
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest


REF_XML = "/data/narrative/test_fixtures/ours_v02_nicolas_reference.xml"

pytestmark = pytest.mark.skipif(
    not os.path.exists(REF_XML),
    reason=f"Reference XML manquante : {REF_XML}",
)


def test_slugify_axis_strips_version_suffix():
    from modules.narrative.sequence_manager import _slugify_axis
    assert _slugify_axis("Nicolas-depart-v0.8") == "nicolas-depart"
    assert _slugify_axis("Premier voyage") == "premier-voyage"
    assert _slugify_axis("Ours V0.2-nicolas-destructure") == "ours-v0-2-nicolas-destructure"


def test_next_version_increments_correctly():
    from modules.narrative.sequence_manager import _next_version
    # Pas de parent : v1.1 (human_major) ou v0.1 (ai_minor)
    assert _next_version(None, 'human_major') == (1, 1, 'v1.1')
    assert _next_version(None, 'ai_minor') == (0, 1, 'v0.1')
