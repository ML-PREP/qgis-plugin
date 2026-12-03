"""Matching the ROI search box's text against every admin unit's label.

QCompleter used to filter all ~44k labels on every keystroke on the GUI thread
(~0.4 s for one letter), then lay out every match in its popup. Runs without
QGIS.
"""

import importlib
import os
import sys
import types

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_pkg = types.ModuleType("mlprep_plugin")
_pkg.__path__ = [PLUGIN_DIR]
sys.modules.setdefault("mlprep_plugin", _pkg)

roi = importlib.import_module("mlprep_plugin.common.roi")

LABELS = (
    "Alamada, Cotabato",
    "Banisilan, Cotabato",
    "Makilala, Cotabato",
    "Poblacion, Alamada, Cotabato",
    "Poblacion, Makilala, Cotabato",
)


def entries():
    return roi.search_entries(LABELS)


def test_matches_anywhere_in_the_label_ignoring_case():
    # Act
    found = roi.search_labels(entries(), "MAKILALA")

    # Assert
    assert found == ("Makilala, Cotabato", "Poblacion, Makilala, Cotabato")


def test_labels_starting_with_the_query_come_first():
    # Act
    found = roi.search_labels(entries(), "alamada")

    # Assert -- the unit itself before the units inside it.
    assert found == ("Alamada, Cotabato", "Poblacion, Alamada, Cotabato")


def test_results_are_capped():
    # Act
    found = roi.search_labels(entries(), "cotabato", limit=2)

    # Assert
    assert len(found) == 2


def test_too_short_a_query_matches_nothing():
    # Act -- one letter would match nearly every unit in the country.
    found = roi.search_labels(entries(), "a")

    # Assert
    assert found == ()


def test_surrounding_spaces_are_ignored():
    # Act
    found = roi.search_labels(entries(), "  banisilan ")

    # Assert
    assert found == ("Banisilan, Cotabato",)


def test_no_match_is_empty():
    # Act
    found = roi.search_labels(entries(), "zamboanga")

    # Assert
    assert found == ()
