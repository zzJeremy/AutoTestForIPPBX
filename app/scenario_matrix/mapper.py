"""把自然语言用例映射到固定场景矩阵。"""

from __future__ import annotations

import re
from typing import Any

from app.scenario_matrix.catalog import MATRIX, ScenarioMatrixCatalog

_DIGITAL_PROTOCOLS = {"SS7(ISUP/TUP)", "PRI(DSS1)", "中国1号", "中国一号信令", "ISUP", "DSS1", "SS7", "PRI"}
_LOCAL_ENDPOINTS = {"fxs", "ip"}
_TRUNK_ENDPOINTS = {"digital_trunk", "sip_trunk", "fxo_trunk", "ims_trunk"}
_PATH_ENDPOINT = {
    "digital_trunk": "digital",
    "sip_trunk": "sip",
    "fxo_trunk": "fxo",
    "ims_trunk": "ims",
}
_CALL_MODULES = {"基本呼叫", "中继对接", "路由呼叫"}
_CALL_KEYWORDS = ("拨打", "拨号", "摘机", "挂机", "振铃", "通话", "接续", "主叫", "被叫")


def _path_token(endpoint: str) -> str:
    return _PATH_ENDPOINT.get(endpoint, endpoint)


def _value(value: Any) -> Any:
    return getattr(value, "value", value)


def _normalize(value: Any) -> str:
    text = str(_value(value) or "").strip().lower()
    return re.sub(r"[\s_\-/()]+", "", text)


_DIGITAL_PROTOCOL_KEYS = frozenset(_normalize(item) for item in _DIGITAL_PROTOCOLS)
_FXO_PROTOCOL_KEYS = frozenset({"fxo", _normalize("环路中继")})


def _get(case: Any, key: str, default: Any = None) -> Any:
    """统一 dict / ORM 对象的字段读取。"""
    if isinstance(case, dict):
        return case.get(key, default)
    return getattr(case, key, default)


def _case_text(case: Any) -> str:
    return "\n".join(
        str(_get(case, key, "") or "")
        for key in (
            "case_name",
            "title",
            "module",
            "precondition",
            "test_steps",
            "expected_result",
            "verify_points",
        )
    )


def _looks_like_call(case: Any, text: str) -> bool:
    module = str(_value(_get(case, "module")) or "")
    return (
        module in _CALL_MODULES
        or _direction(case) in {"outbound", "inbound", "transit"}
        or any(keyword in text for keyword in _CALL_KEYWORDS)
    )


def _endpoint_type(value: Any, catalog: ScenarioMatrixCatalog) -> str | None:
    normalized = _normalize(value)
    if not normalized or normalized in {"无", "不适用", "na", "none"}:
        return None
    for alias, endpoint_id in catalog.endpoint_aliases().items():
        if _normalize(alias) == normalized:
            return endpoint_id
    return None


def _protocol_endpoint(protocol: Any) -> str | None:
    normalized = _normalize(protocol)
    if normalized in _DIGITAL_PROTOCOL_KEYS:
        return "digital_trunk"
    if normalized == "sip":
        return "sip_trunk"
    if normalized in _FXO_PROTOCOL_KEYS:
        return "fxo_trunk"
    if normalized == "ims":
        return "ims_trunk"
    return None


def _direction(case: Any) -> str:
    raw = _get(case, "trunk_direction")
    value = str(_value(raw) or "").strip()
    return {"本局": "local", "出局": "outbound", "入局": "inbound", "汇接": "transit"}.get(value, value)


def _path_ids(catalog: ScenarioMatrixCatalog) -> set[str]:
    return {item["id"] for item in catalog._items("call_paths")}


def _trunk_pair_path(caller: str | None, callee: str | None) -> str | None:
    """SIP ↔ 数字中继的汇接路径；其他组合返回 None。"""
    if caller == "sip_trunk" and callee == "digital_trunk":
        return "transit.sip_digital"
    if caller == "digital_trunk" and callee == "sip_trunk":
        return "transit.digital_sip"
    return None


def _directed_trunk_path(caller: str | None, callee: str | None) -> str | None:
    """本端用户 → 中继（出局）/ 中继 → 本端用户（入局）的直达路径。"""
    if caller in _LOCAL_ENDPOINTS and callee in _TRUNK_ENDPOINTS:
        return f"trunk.{_path_token(caller)}_{_path_token(callee)}.outbound"
    if caller in _TRUNK_ENDPOINTS and callee in _LOCAL_ENDPOINTS:
        return f"trunk.{_path_token(caller)}_{_path_token(callee)}.inbound"
    return None


def _detect_paths(case: Any, catalog: ScenarioMatrixCatalog, text: str) -> tuple[list[str], list[str]]:
    caller = _endpoint_type(_get(case, "caller_interface"), catalog)
    callee = _endpoint_type(_get(case, "callee_interface"), catalog)
    protocol = _get(case, "protocol")
    direction = _direction(case)
    reasons: list[str] = []
    candidates: list[str] = []

    # 明确的汇接字段或原文优先于接口列语义。
    if direction == "transit" or "汇接" in text:
        if "sip" in text.lower() and any(word in text for word in ("PSTN", "ISUP", "DSS1", "一号信令", "数字中继")):
            if "SIP" in text and ("入局" in text or "出局" in text):
                if "SIP信令入局" in text or "SIP入局" in text:
                    candidates = ["transit.sip_digital"]
                elif "SIP信令出局" in text or "SIP出局" in text:
                    candidates = ["transit.digital_sip"]
                else:
                    candidates = ["transit.sip_digital", "transit.digital_sip"]
                    reasons.append("汇接方向未明确，需人工确认 SIP→数字 或 数字→SIP")
            else:
                candidates = ["transit.sip_digital", "transit.digital_sip"]
                reasons.append("汇接方向未明确，需人工确认 SIP→数字 或 数字→SIP")
        elif caller in _TRUNK_ENDPOINTS and callee in _TRUNK_ENDPOINTS:
            transit = _trunk_pair_path(caller, callee)
            candidates = [transit] if transit else []
        return list(dict.fromkeys(candidates)), reasons

    # 出局/入局时以方向 + 本端接口 + 协议推断对端，避免 PBX 语料把远端也写成 FXS。
    if direction in {"outbound", "inbound"}:
        remote = _protocol_endpoint(protocol)
        if direction == "outbound" and caller in _LOCAL_ENDPOINTS and remote:
            candidates = [f"trunk.{_path_token(caller)}_{_path_token(remote)}.outbound"]
        elif direction == "inbound" and callee in _LOCAL_ENDPOINTS and remote:
            candidates = [f"trunk.{_path_token(remote)}_{_path_token(callee)}.inbound"]
        else:
            direct = _directed_trunk_path(caller, callee)
            candidates = [direct] if direct else []
        return [item for item in candidates if item in _path_ids(catalog)], reasons

    # 接口列可直接表达的路径。
    if caller in _LOCAL_ENDPOINTS and callee in _LOCAL_ENDPOINTS:
        if caller == callee == "fxs":
            same = any(word in text for word in ("板内", "同板", "同一块板"))
            cross = any(word in text for word in ("板间", "跨板", "不同板", "不同单板"))
            if same and not cross:
                candidates = ["local.fxs_fxs.same_board"]
            elif cross and not same:
                candidates = ["local.fxs_fxs.cross_board"]
            elif same and cross:
                candidates = ["local.fxs_fxs.same_board", "local.fxs_fxs.cross_board"]
            else:
                candidates = ["local.fxs_fxs.same_board", "local.fxs_fxs.cross_board"]
                reasons.append("FXS-FXS 未注明板内/板间，需人工确认或拆成两条")
        else:
            candidates = [f"local.{caller}_{callee}"]
    elif direct := _directed_trunk_path(caller, callee):
        candidates = [direct]
    elif caller in _TRUNK_ENDPOINTS and callee in _TRUNK_ENDPOINTS:
        transit = _trunk_pair_path(caller, callee)
        if transit:
            candidates = [transit]

    return [item for item in dict.fromkeys(candidates) if item in _path_ids(catalog)], reasons


def _detect_flows(catalog: ScenarioMatrixCatalog, text: str) -> list[str]:
    abnormal: list[str] = []
    normal: list[str] = []
    for flow in catalog._items("call_flows"):
        if not any(keyword in text for keyword in flow.get("keywords") or []):
            continue
        if flow["id"].startswith("abnormal."):
            abnormal.append(flow["id"])
        else:
            normal.append(flow["id"])
    explicit_normal = any(
        keyword in text
        for keyword in ("成功接续", "正常接续", "正常通话", "正常接听", "分别主叫挂机", "主叫先挂机", "被叫先挂机")
    )
    return abnormal + (normal if explicit_normal or not abnormal else [])


def _detect_signaling(case: Any, catalog: ScenarioMatrixCatalog, text: str, paths: list[str]) -> list[str]:
    protocol = str(_value(_get(case, "protocol")) or "")
    direction = _direction(case)
    matches: list[str] = []
    for item in catalog._items("signaling_scenarios"):
        keywords = item.get("keywords") or []
        if keywords and any(keyword in text for keyword in keywords):
            matches.append(item["id"])
            continue
        if item["id"] == "sig.transit.sip_to_digital":
            if "transit.sip_digital" in paths:
                matches.append(item["id"])
            continue
        if item["id"] == "sig.transit.digital_to_sip":
            if "transit.digital_sip" in paths:
                matches.append(item["id"])
            continue
        if item["id"] in {"sig.double_grab.bidirectional", "sig.link.changeover"} or item["id"].startswith("sig.release."):
            continue
        if item["direction"] == direction and protocol in item.get("protocols", []):
            matches.append(item["id"])
    return list(dict.fromkeys(matches))


def _detect_routing(catalog: ScenarioMatrixCatalog, text: str) -> list[str]:
    return [
        item["id"]
        for item in catalog._items("routing_scenarios")
        if any(keyword in text for keyword in item.get("keywords") or [])
    ]


def map_case(case: Any, catalog: ScenarioMatrixCatalog = MATRIX) -> dict[str, Any]:
    catalog.load()
    text = _case_text(case)
    call_like = _looks_like_call(case, text)
    paths, reasons = _detect_paths(case, catalog, text) if call_like else ([], [])
    flows = _detect_flows(catalog, text) if call_like else []
    signaling = _detect_signaling(case, catalog, text, paths)
    routing = _detect_routing(catalog, text)

    path_by_id = {item["id"]: item for item in catalog._items("call_paths")}
    flow_by_id = {item["id"]: item for item in catalog._items("call_flows")}
    cells: list[dict[str, Any]] = []
    observations: set[str] = set()
    flow_cell_count = {flow_id: 0 for flow_id in flows}
    for path_id in paths:
        path = path_by_id[path_id]
        for flow_id in flows:
            flow = flow_by_id[flow_id]
            cell = catalog.call_cell(path, flow)
            if cell is None:
                continue
            flow_cell_count[flow_id] += 1
            cells.append(cell)
            observations.update(cell["required_observations"])
            observations.update(cell["recommended_observations"])
    for flow_id, count in flow_cell_count.items():
        if paths and count == 0:
            reasons.append(f"流程 {flow_id} 不适用于已识别路径的被叫类型")

    for item in catalog._items("signaling_scenarios"):
        if item["id"] in signaling:
            observations.update(item.get("required_observations") or [])
    for item in catalog._items("routing_scenarios"):
        if item["id"] in routing:
            observations.update(item.get("required_observations") or [])

    if paths and not flows:
        reasons.append("已识别呼叫路径，但未识别正常/异常流程")
    if flows and not paths:
        reasons.append("已识别呼叫流程，但未识别主被叫路径")
    if not paths and not signaling and not routing:
        reasons.append("未命中任何固定场景")

    families: set[str] = set()
    if cells:
        families.add("call")
    if signaling:
        families.add("signaling")
    if routing:
        families.add("routing")
    family = next(iter(families)) if len(families) == 1 else ("mixed" if families else "unknown")

    case_id = _get(case, "case_id")
    return {
        "matrix_version": catalog.data["version"],
        "matrix_digest": catalog.digest(),
        "case_id": case_id,
        "family": family,
        "paths": paths,
        "flows": flows,
        "cells": cells,
        "observations": sorted(observations),
        "signaling": signaling,
        "routing": routing,
        "needs_review": bool(reasons),
        "needs_split": len(paths) > 1 or len(flows) > 1 or len(signaling) > 1 or len(routing) > 1,
        "reasons": list(dict.fromkeys(reasons)),
    }


def validate_matrix_selection(
    selection: Any,
    case: Any,
    catalog: ScenarioMatrixCatalog = MATRIX,
) -> list[str]:
    """校验 AI/人工填写的矩阵坐标与用例原文一致。"""
    if selection is None:
        return []
    if not isinstance(selection, dict):
        return ["matrix_invalid: matrix 必须是对象"]
    allowed_keys = {"path_id", "flow_ids", "signaling_ids", "routing_ids"}
    unknown = sorted(set(selection) - allowed_keys)
    if unknown:
        return [f"matrix_invalid: 未知字段 {', '.join(unknown)}"]

    detected = map_case(case, catalog)
    errors: list[str] = []
    path_id = selection.get("path_id")
    if path_id and path_id not in detected["paths"]:
        errors.append(f"matrix_mismatch: path_id={path_id} 与用例识别路径 {detected['paths']} 不一致")
    for field, detected_key in (
        ("flow_ids", "flows"),
        ("signaling_ids", "signaling"),
        ("routing_ids", "routing"),
    ):
        values = selection.get(field) or []
        if not isinstance(values, list):
            errors.append(f"matrix_invalid: {field} 必须是数组")
            continue
        for value in values:
            if value not in detected[detected_key]:
                errors.append(f"matrix_mismatch: {field} 含 {value}，用例未识别到该场景")
    return errors


def build_coverage(
    cases: list[Any],
    catalog: ScenarioMatrixCatalog = MATRIX,
) -> dict[str, Any]:
    catalog.load()
    mappings = [map_case(case, catalog) for case in cases]
    expected_cells = catalog.call_cells()
    expected_call_keys = {(item["path_id"], item["flow_id"]) for item in expected_cells}
    covered_call_keys = {
        (item["path_id"], item["flow_id"])
        for mapping in mappings
        for item in mapping["cells"]
    }
    expected_signaling = {item["id"] for item in catalog._items("signaling_scenarios")}
    expected_routing = {item["id"] for item in catalog._items("routing_scenarios")}
    covered_signaling = {item for mapping in mappings for item in mapping["signaling"]}
    covered_routing = {item for mapping in mappings for item in mapping["routing"]}

    missing_cells = [
        item for item in expected_cells
        if (item["path_id"], item["flow_id"]) not in covered_call_keys
    ]
    return {
        "matrix_version": catalog.data["version"],
        "matrix_digest": catalog.digest(),
        "summary": {
            "cases": len(cases),
            "mapped_cases": sum(1 for item in mappings if item["family"] != "unknown"),
            "unmapped_cases": sum(1 for item in mappings if item["family"] == "unknown"),
            "bundled_cases": sum(1 for item in mappings if item["needs_split"]),
            "call_cells_expected": len(expected_call_keys),
            "call_cells_covered": len(expected_call_keys & covered_call_keys),
            "call_coverage": round(len(expected_call_keys & covered_call_keys) / len(expected_call_keys), 4)
            if expected_call_keys else 1.0,
            "signaling_expected": len(expected_signaling),
            "signaling_covered": len(expected_signaling & covered_signaling),
            "routing_expected": len(expected_routing),
            "routing_covered": len(expected_routing & covered_routing),
        },
        "missing_call_cells": missing_cells,
        "missing_signaling": sorted(expected_signaling - covered_signaling),
        "missing_routing": sorted(expected_routing - covered_routing),
        "mappings": mappings,
    }
