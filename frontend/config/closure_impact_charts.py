"""First-party chart geometry calculated solely from disclosed simulation fields."""

from math import cos, hypot, radians


PRIORITIES = ("urgent", "high", "medium", "low")


def sankey_layout(counts, destination_names):
    """Give every booking exactly the same band thickness, including non-allocations."""
    total = sum(counts.values())
    if not total:
        return {"links": [], "left": [], "right": [], "matrix": []}
    scale = min(16, 176 / total)
    priority_keys = [
        key
        for key in (*PRIORITIES, "unavailable")
        if any(priority == key for priority, _ in counts)
    ]
    centre_keys = [
        key
        for key in sorted(destination_names)
        if any(dest == key for _, dest in counts)
    ] + [None]

    def column(keys, is_priority):
        nodes = []
        top = 0
        for key in keys:
            count = sum(
                value
                for pair, value in counts.items()
                if pair[0 if is_priority else 1] == key
            )
            label = (
                key.title()
                if is_priority
                else destination_names.get(key, "Unallocated")
            )
            height = count * scale
            row = max(24, height)
            nodes.append(
                {
                    "key": key,
                    "label": label,
                    "short": label if len(label) <= 29 else label[:26] + "…",
                    "count": count,
                    "height": height,
                    "mid": top + row / 2,
                }
            )
            top += row + 12
        return nodes, top - 12

    left, left_height = column(priority_keys, True)
    right, right_height = column(centre_keys, False)
    content_height = max(left_height, right_height, 150)
    for nodes, column_height in ((left, left_height), (right, right_height)):
        for node in nodes:
            node["mid"] += 16 + (content_height - column_height) / 2
            node["y"] = node["mid"] - node["height"] / 2
    target_y = {node["key"]: node["y"] for node in right}
    links = []
    matrix = []
    for priority in left:
        start = priority["y"]
        cells = []
        for destination in right:
            key = destination["key"]
            count = counts[priority["key"], key]
            cells.append(count)
            if not count:
                continue
            thickness = count * scale
            y1, y2 = start + thickness / 2, target_y[key] + thickness / 2
            links.append(
                {
                    "count": count,
                    "priority": priority["key"],
                    "destination": destination["label"],
                    "thickness": thickness,
                    "path": f"M 130 {y1:.4f} C 265 {y1:.4f} 300 {y2:.4f} 435 {y2:.4f}",
                }
            )
            start += thickness
            target_y[key] += thickness
        matrix.append(
            {"label": priority["label"], "cells": cells, "count": priority["count"]}
        )
    return {
        "links": links,
        "left": left,
        "right": right,
        "matrix": matrix,
        "height": content_height + 32,
    }


def geographical_plot(source, destinations):
    """Project the shortest longitude span and put labelled callouts in distinct cells."""
    points = [
        {**source, "key": "S", "source": True, "incoming": 0},
        *destinations,
    ]
    points = [point for point in points if point["position"] is not None]
    if not points:
        return {"markers": [], "connections": []}

    latitudes = [p["position"]["latitude"] for p in points]
    longitudes = sorted(p["position"]["longitude"] % 360 for p in points)
    # Cut the circle at its largest empty arc so neighbours across ±180° stay neighbours.
    wrapped = longitudes[1:] + [longitudes[0] + 360]
    gap_index = max(range(len(points)), key=lambda i: wrapped[i] - longitudes[i])
    west = longitudes[(gap_index + 1) % len(points)]
    mid_latitude = (max(latitudes) + min(latitudes)) / 2
    longitude_scale = cos(radians(mid_latitude))
    projected = [
        (
            (((p["position"]["longitude"] % 360) - west) % 360) * longitude_scale,
            p["position"]["latitude"],
        )
        for p in points
    ]
    eastings, northings = zip(*projected)
    mid_x = (min(eastings) + max(eastings)) / 2
    mid_y = (min(northings) + max(northings)) / 2
    scale = min(
        585 / max(max(eastings) - min(eastings), 1e-5),
        198 / max(max(northings) - min(northings), 1e-5),
    )
    # The display supports 32 destinations plus the source. Numbered callouts use
    # disjoint cells. A leader ends at the stored position even for coincident centres.
    cells = [(45 + 70 * col, 46 + 35 * row) for row in range(8) for col in range(10)]
    markers = []
    for point, (px, py) in zip(points, projected, strict=True):
        ax, ay = 360 + (px - mid_x) * scale, 168 - (py - mid_y) * scale
        cell = min(cells, key=lambda xy: (xy[0] - ax) ** 2 + (xy[1] - ay) ** 2)
        cells.remove(cell)
        markers.append(
            {**point, "x": cell[0], "y": cell[1], "anchor_x": ax, "anchor_y": ay}
        )

    connections = []
    if source["position"] is not None:
        origin = markers[0]
        for marker in markers[1:]:
            count = marker["incoming"]
            if not count:
                continue
            dx, dy = marker["x"] - origin["x"], marker["y"] - origin["y"]
            # Stop at the edge of the destination label so arrowheads remain visible.
            stop = min(27 / abs(dx) if dx else 1, 14 / abs(dy) if dy else 1)
            end_x, end_y = marker["x"] - dx * stop, marker["y"] - dy * stop
            bend = min(22, hypot(dx, dy) / 8)
            length = hypot(dx, dy)
            cx = (origin["x"] + end_x) / 2 - bend * dy / length
            cy = (origin["y"] + end_y) / 2 + bend * dx / length
            path = f"M {origin['x']} {origin['y']} Q {cx:.2f} {cy:.2f} {end_x:.2f} {end_y:.2f}"
            connections.append(
                {
                    "path": path,
                    "width": 1.4 + count**0.5,
                    "count": count,
                    "name": marker["name"],
                }
            )
    return {"markers": markers, "connections": connections}
