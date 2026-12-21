"""场景映射表加载、索引与组合展开。"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import yaml

from app.scenario_matrix.schema import validate_matrix

logger = logging.getLogger(__name__)
MATRIX_PATH = Path(__file__).with_name("matrix.yaml")


class ScenarioMatrixCatalog:
    def __init__(self) -> None:
        self._data: dict[str, Any] | None = None
        self._digest: str | None = None

    def load(self, path: str | Path | None = None, *, force: bool = False) -> "ScenarioMatrixCatalog":
        if self._data is not None and not force:
            return self
        matrix_path = Path(path) if path is not None else MATRIX_PATH
        try:
            data = yaml.safe_load(matrix_path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ValueError(f"场景映射表 YAML 解析失败: {matrix_path}: {exc}") from exc
        errors = validate_matrix(data)
        if errors:
            raise ValueError("场景映射表校验失败: " + "; ".join(errors))
        self._data = data
        self._digest = None
        logger.info("场景映射表加载完成: %s", self.summary())
        return self

    @property
    def data(self) -> dict[str, Any]:
        if self._data is None:
            self.load()
        assert self._data is not None
        return self._data

    def _items(self, key: str) -> list[dict[str, Any]]:
        value = self.data.get(key) or []
        if isinstance(value, dict):
            return [dict(item, id=item_id) if isinstance(item, dict) else item for item_id, item in value.items()]
        return list(value)

    def endpoint_aliases(self) -> dict[str, str]:
        aliases: dict[str, str] = {}
        for item in self._items("endpoint_types"):
            for alias in item.get("aliases") or []:
                aliases[alias] = item["id"]
        return aliases

    @staticmethod
    def _filter_observations(path: dict[str, Any], values: list[str]) -> list[str]:
        endpoints = {path.get("caller"), path.get("callee")}
        filtered: list[str] = []
        for value in values:
            if value == "release_circuit" and not endpoints & {"digital_trunk", "fxo_trunk"}:
                continue
            if value == "release_sip" and not endpoints & {"ip", "sip_trunk", "ims_trunk"}:
                continue
            if value == "user_state" and not endpoints & {"fxs", "ip"}:
                continue
            filtered.append(value)
        return filtered

    def _merged_observations(self, path: dict[str, Any], flow: dict[str, Any], key: str) -> list[str]:
        merged = dict.fromkeys(
            (path.get(key) or []) + (flow.get(key) or [])
        )
        return self._filter_observations(path, list(merged))

    def call_cell(self, path: dict[str, Any], flow: dict[str, Any]) -> dict[str, Any] | None:
        allowed = flow.get("applies_to_callee") or []
        if allowed and path["callee"] not in allowed:
            return None
        return {
            "path_id": path["id"],
            "flow_id": flow["id"],
            "required_observations": self._merged_observations(path, flow, "required_observations"),
            "recommended_observations": self._merged_observations(path, flow, "recommended_observations"),
        }

    def call_cells(self) -> list[dict[str, Any]]:
        """展开「呼叫路径 × 呼叫流程」；流程按被叫端点类型过滤。"""
        cells: list[dict[str, Any]] = []
        for path in self._items("call_paths"):
            for flow in self._items("call_flows"):
                cell = self.call_cell(path, flow)
                if cell is not None:
                    cells.append(cell)
        return cells

    def summary(self) -> dict[str, int]:
        return {
            "version": int(self.data["version"]),
            "endpoint_types": len(self._items("endpoint_types")),
            "observations": len(self._items("observations")),
            "call_paths": len(self._items("call_paths")),
            "call_flows": len(self._items("call_flows")),
            "call_cells": len(self.call_cells()),
            "signaling_scenarios": len(self._items("signaling_scenarios")),
            "routing_scenarios": len(self._items("routing_scenarios")),
        }

    def digest(self) -> str:
        """矩阵内容摘要；只在加载后计算一次（map_case 在覆盖统计中逐用例调用）。"""
        if self._digest is None:
            payload = json.dumps(self.data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            self._digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return self._digest

    def to_dict(self) -> dict[str, Any]:
        return dict(self.data)


MATRIX = ScenarioMatrixCatalog()
