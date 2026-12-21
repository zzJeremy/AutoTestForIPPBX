"""场景模板目录：加载、校验、按用例属性匹配。

模板是代码（Git 版本化），启动时加载并校验；错误模板直接让启动失败。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

from app.scenario_templates.schema import validate_template

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parent


class ScenarioCatalog:
    """内存场景模板目录。同一 id 允许多个版本共存。"""

    def __init__(self) -> None:
        self._by_id: dict[str, list[dict[str, Any]]] = {}
        self._loaded = False

    def load(self, directory: str | Path | None = None, *, force: bool = False) -> "ScenarioCatalog":
        if self._loaded and not force:
            return self
        path = Path(directory) if directory is not None else TEMPLATE_DIR
        if not path.is_dir():
            raise ValueError(f"场景模板目录不存在: {path}")

        by_id: dict[str, list[dict[str, Any]]] = {}
        for file in sorted(path.glob("*.yaml")):
            try:
                data = yaml.safe_load(file.read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                raise ValueError(f"场景模板 YAML 解析失败: {file.name}: {exc}") from exc
            errors = validate_template(data)
            if errors:
                raise ValueError(f"场景模板校验失败: {file.name}: " + "; ".join(errors))
            by_id.setdefault(data["id"], []).append(data)

        self._by_id = by_id
        self._loaded = True
        logger.info(
            "场景模板加载完成: %d 个 id / %d 个版本",
            len(by_id),
            sum(len(items) for items in by_id.values()),
        )
        return self

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def get(self, scenario_id: str, version: int | None = None) -> dict[str, Any]:
        self._ensure_loaded()
        items = self._by_id.get(scenario_id) or []
        if not items:
            raise KeyError(f"未知场景模板: {scenario_id}")
        if version is None:
            return max(items, key=lambda item: int(item["version"]))
        for item in items:
            if int(item["version"]) == int(version):
                return item
        raise KeyError(f"场景模板 {scenario_id} 没有版本 {version}")

    def versions(self, scenario_id: str) -> list[int]:
        self._ensure_loaded()
        return sorted(int(item["version"]) for item in self._by_id.get(scenario_id) or [])

    def ids(self) -> list[str]:
        self._ensure_loaded()
        return sorted(self._by_id)

    def all(self) -> list[dict[str, Any]]:
        self._ensure_loaded()
        return [
            item
            for scenario_id in sorted(self._by_id)
            for item in sorted(self._by_id[scenario_id], key=lambda t: int(t["version"]))
        ]

    def matches(
        self,
        template: dict[str, Any],
        *,
        module: str | None = None,
        caller_interface: str | None = None,
        callee_interface: str | None = None,
        case_type: str | None = None,
        protocol: str | None = None,
    ) -> bool:
        """模板是否适用于给定用例属性。"""
        applicability = template.get("applicability") or {}
        modules = applicability.get("modules") or []
        if module and module not in modules:
            return False

        pairs = applicability.get("interface_pairs") or []
        if pairs and caller_interface and callee_interface:
            if not any(
                isinstance(pair, list)
                and len(pair) == 2
                and pair[0] == caller_interface
                and pair[1] == callee_interface
                for pair in pairs
            ):
                return False

        if case_type and case_type in (applicability.get("exclude_case_types") or []):
            return False

        protocols = applicability.get("protocols") or []
        if protocol and protocols and protocol not in protocols:
            return False

        return True

    def to_dict_list(self) -> list[dict[str, Any]]:
        """导出给前端 / AI 规则包的场景清单。"""
        self._ensure_loaded()
        return [
            {
                "id": item["id"],
                "version": item["version"],
                "category": item["category"],
                "display_name": item["display_name"],
                "applicability": item.get("applicability") or {},
                "slots": item.get("slots") or [],
            }
            for item in self.all()
        ]

    def __len__(self) -> int:
        self._ensure_loaded()
        return sum(len(items) for items in self._by_id.values())


CATALOG = ScenarioCatalog()
