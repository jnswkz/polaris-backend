from __future__ import annotations

import json


def _pts_close(a: list[float], b: list[float]) -> bool:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 < 1e-12


def _normalize_position(raw_point) -> list[float] | None:
    if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
        return None
    try:
        return [float(raw_point[0]), float(raw_point[1])]
    except (TypeError, ValueError):
        return None


def _parse_linestring_geojson(geom_json: str) -> list[list[float]]:
    if not geom_json:
        return []
    try:
        geometry = json.loads(geom_json)
    except json.JSONDecodeError:
        return []

    geom_type = geometry.get("type")
    coordinates = geometry.get("coordinates")
    if geom_type == "LineString":
        points = coordinates or []
        return [pt for raw in points if (pt := _normalize_position(raw))]

    if geom_type != "MultiLineString":
        return []

    coords = []
    for segment in coordinates or []:
        line = [pt for raw in segment if (pt := _normalize_position(raw))]
        if not line:
            continue
        start_idx = 1 if coords and _pts_close(coords[-1], line[0]) else 0
        coords.extend(line[start_idx:])
    return coords


def _parse_polygon_geojson(geom_json: str) -> list[list[float]]:
    if not geom_json:
        return []
    try:
        geometry = json.loads(geom_json)
    except json.JSONDecodeError:
        return []

    geom_type = geometry.get("type")
    coordinates = geometry.get("coordinates") or []
    rings = []
    if geom_type == "Polygon":
        rings = coordinates
    elif geom_type == "MultiPolygon":
        rings = coordinates[0] if coordinates else []
    else:
        return []

    outer_ring = rings[0] if rings else []
    return [pt for raw in outer_ring if (pt := _normalize_position(raw))]

