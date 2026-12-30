# SPDX-License-Identifier: GPL-3.0-or-later
"""Crop Geoportal LAS/LAZ tiles to a map rectangle; safe to run on a background thread."""
from hashlib import sha256
import math
from pathlib import Path
from uuid import uuid4

CHUNK_POINTS = 500_000
# Hides float noise in scaled LAS coordinates so that boundary points count as inside.
EDGE_TOLERANCE = 1e-6

# GRS80 transverse Mercator, Kruger series to the fourth order in the third flattening n.
_F = 1 / 298.257222101
_N = _F / (2 - _F)
_RADIUS = 6378137.0 / (1 + _N) * (1 + _N**2 / 4 + _N**4 / 64)
_ALPHA = (
    _N / 2 - 2 * _N**2 / 3 + 5 * _N**3 / 16 + 41 * _N**4 / 180,
    13 * _N**2 / 48 - 3 * _N**3 / 5 + 557 * _N**4 / 1440,
    61 * _N**3 / 240 - 103 * _N**4 / 140,
    49561 * _N**4 / 161280,
)
_BETA = (
    _N / 2 - 2 * _N**2 / 3 + 37 * _N**3 / 96 - _N**4 / 360,
    _N**2 / 48 + _N**3 / 15 - 437 * _N**4 / 1440,
    17 * _N**3 / 480 - 37 * _N**4 / 840,
    4397 * _N**4 / 161280,
)
# CRS: (central meridian, scale, false easting, false northing)
_PL1992 = (19, 0.9993, 500000.0, -5300000.0)
_PL2000 = {f"PL-2000:S{zone}": (zone * 3, 0.999923, zone * 1000000.0 + 500000.0, 0.0)
           for zone in range(5, 9)}


def _series(xi, eta, coefficients):
    pairs = list(enumerate(coefficients, 1))
    return (sum(c * math.sin(2 * j * xi) * math.cosh(2 * j * eta) for j, c in pairs),
            sum(c * math.cos(2 * j * xi) * math.sinh(2 * j * eta) for j, c in pairs))


def project_1992_to(crs, point):
    """Convert (easting, northing) from PL-1992 to 'PL-1992' or 'PL-2000:S5'..'PL-2000:S8'."""
    easting, northing = map(float, point)
    if crs == "PL-1992":
        return easting, northing
    if crs not in _PL2000:
        raise ValueError(f"Unsupported coordinate system: {crs}")

    meridian, scale, false_easting, false_northing = _PL1992
    xi = (northing - false_northing) / (scale * _RADIUS)
    eta = (easting - false_easting) / (scale * _RADIUS)
    d_xi, d_eta = _series(xi, eta, _BETA)
    xi, eta = xi - d_xi, eta - d_eta
    # Both systems share the ellipsoid, so the conformal latitude needs no geodetic step.
    tan_latitude = math.sin(xi) / math.hypot(math.sinh(eta), math.cos(xi))
    longitude = math.radians(meridian) + math.atan2(math.sinh(eta), math.cos(xi))

    meridian, scale, false_easting, false_northing = _PL2000[crs]
    longitude -= math.radians(meridian)
    xi = math.atan2(tan_latitude, math.cos(longitude))
    eta = math.asinh(math.sin(longitude) / math.hypot(tan_latitude, math.cos(longitude)))
    d_xi, d_eta = _series(xi, eta, _ALPHA)
    return (false_easting + scale * _RADIUS * (eta + d_eta),
            false_northing + scale * _RADIUS * (xi + d_xi))


def clip_name(tile_path_name, bounds):
    """Return a stable file name for one tile cropped to one rectangle."""
    name = Path(tile_path_name).name
    # Tile names contain dots, so only a real point cloud extension may be removed.
    if name.lower().endswith((".laz", ".las")):
        name = name[:-4]
    key = ",".join(f"{value:.2f}" for value in bounds)
    return f"{name}_clip_{sha256(key.encode()).hexdigest()[:10]}.laz"


def _corners(bounds, crs):
    e1, n1, e2, n2 = map(float, bounds)
    e1, e2 = sorted((e1, e2))
    n1, n2 = sorted((n1, n2))
    if not all(map(math.isfinite, (e1, n1, e2, n2))) or e1 == e2 or n1 == n2:
        raise ValueError("The crop rectangle is empty or invalid")
    return [project_1992_to(crs, p) for p in ((e1, n1), (e2, n1), (e2, n2), (e1, n2))]


def _inside(np, x, y, corners):
    """Indices of points inside a convex, counter-clockwise polygon, edges included."""
    xs, ys = zip(*corners)
    tol = EDGE_TOLERANCE
    index = np.flatnonzero((x >= min(xs) - tol) & (x <= max(xs) + tol)
                           & (y >= min(ys) - tol) & (y <= max(ys) + tol))
    x, y = x[index], y[index]
    keep = np.ones(len(index), dtype=bool)
    for (ax, ay), (bx, by) in zip(corners, corners[1:] + corners[:1]):
        dx, dy = bx - ax, by - ay
        keep &= dx * (y - ay) - dy * (x - ax) >= -tol * math.hypot(dx, dy)
    return index[keep]


def clip_file(source, target, bounds, crs, cancel, progress=None):
    """Write the points of source inside bounds (e1, n1, e2, n2 in PL-1992) to a LAZ target.

    Returns the number of points kept; with zero points no target is written.
    Raises InterruptedError when the cancel event is set.
    """
    import laspy
    import numpy as np

    def check_cancelled():
        if cancel.is_set():
            raise InterruptedError("Cancelled")

    target = Path(target)
    corners = _corners(bounds, crs)
    check_cancelled()
    temp = target.with_name(f"{target.name}.{uuid4().hex[:8]}.part")
    done = kept = 0
    try:
        # The streams are opened here because laspy leaves them open if its constructors fail.
        with open(source, "rb") as src, open(temp, "xb") as dst:
            with laspy.open(src, closefd=False) as reader:
                header = reader.header
                total = int(header.point_count)
                # A COPC index describes the original point order and would be wrong here.
                header.vlrs[:] = [v for v in header.vlrs if v.user_id != "copc"]
                evlrs = laspy.vlrs.vlrlist.VLRList(
                    v for v in header.evlrs or () if v.user_id != "copc")
                with laspy.open(dst, mode="w", header=header, do_compress=True,
                                closefd=False) as writer:
                    for chunk in reader.chunk_iterator(CHUNK_POINTS):
                        check_cancelled()
                        index = _inside(np, np.asarray(chunk.x), np.asarray(chunk.y), corners)
                        if len(index):
                            writer.write_points(chunk[index])
                            kept += len(index)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
                    if done != total:
                        raise ValueError(f"Incomplete point cloud: read {done} of {total} points")
                    # laspy miscounts the min/max of extra dimensions; the tile's range stays valid.
                    for new, old in zip(writer.header.vlrs.get("ExtraBytesVlr"),
                                        header.vlrs.get("ExtraBytesVlr")):
                        new.extra_bytes_structs = old.extra_bytes_structs
                    if kept and evlrs:
                        writer.write_evlrs(evlrs)
        check_cancelled()
        if kept:
            temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return kept
