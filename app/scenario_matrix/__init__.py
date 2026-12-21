"""IPPBX 固定场景映射表。"""

from app.scenario_matrix.catalog import MATRIX, ScenarioMatrixCatalog
from app.scenario_matrix.mapper import build_coverage, map_case, validate_matrix_selection
from app.scenario_matrix.schema import validate_matrix

__all__ = [
    "MATRIX",
    "ScenarioMatrixCatalog",
    "build_coverage",
    "map_case",
    "validate_matrix",
    "validate_matrix_selection",
]
