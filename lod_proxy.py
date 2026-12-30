# SPDX-License-Identifier: GPL-3.0-or-later
"""Cached viewport point clouds, ordered by cell and stable LOD rank."""
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

import bpy
import numpy as np
from . import lod_trace, lod_debug

SOCKET = 'LOD viewport proxy'
ENABLED_SOCKET = 'LOD enabled'
BATCH = 250_000
DISK_RESERVE = 512 * 1024 ** 2
_cache = {}
_ordering = set()
_worker = None
_stop = threading.Event()
_BYTE = np.arange(256, dtype=np.float32) / np.float32(255)
_LINEAR = np.where(_BYTE <= 0.04045, _BYTE / 12.92, ((_BYTE + 0.055) / 1.055) ** 2.4).astype(np.float32)


class Cancelled(Exception):
    pass


def socket_id(group, name=SOCKET):
    return next(item.identifier for item in group.interface.items_tree
                if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name == name)


def ensure_toggle(group):
    """With LOD off, the viewport uses the source mesh instead of the cached points."""
    if group.library or group.nodes.get('LAZ_LodEnabled') is not None:
        return
    item = group.interface.new_socket(name=ENABLED_SOCKET, in_out='INPUT', socket_type='NodeSocketBool')
    item.default_value = True
    nodes, links = group.nodes, group.links
    inp = next(node for node in nodes if node.bl_idname == 'NodeGroupInput')
    switch = next(node for node in nodes if node.label == 'Viewport cache / render LOD')
    both = nodes.new('FunctionNodeBooleanMath')
    both.name = 'LAZ_LodEnabled'
    both.operation = 'AND'
    both.location = (-20, 440)
    links.new(switch.inputs['Switch'].links[0].from_socket, both.inputs[0])
    links.new(inp.outputs[ENABLED_SOCKET], both.inputs[1])
    links.new(both.outputs[0], switch.inputs['Switch'])


def set_enabled(obj, mod, active):
    socket = getattr(mod.properties.inputs, socket_id(mod.node_group, ENABLED_SOCKET))
    if socket.value != active:
        socket.value = active
        obj.update_tag()


def ensure_nodes(group):
    if group.nodes.get('LAZ_ViewportProxy') is not None:
        ensure_toggle(group)
        return
    group.interface.new_socket(name=SOCKET, in_out='INPUT', socket_type='NodeSocketObject')
    nodes, links = group.nodes, group.links
    inp = next(node for node in nodes if node.bl_idname == 'NodeGroupInput')
    setmat = next(node for node in nodes if node.bl_idname == 'GeometryNodeSetMaterial')
    render_geometry = setmat.inputs['Geometry'].links[0].from_socket
    proxy = nodes.new('GeometryNodeObjectInfo')
    proxy.name = 'LAZ_ViewportProxy'
    proxy.label = 'Cached viewport points'
    proxy.location = (-200, 240)
    proxy.transform_space = 'ORIGINAL'
    links.new(inp.outputs[SOCKET], proxy.inputs['Object'])
    viewport = nodes.new('GeometryNodeIsViewport')
    viewport.location = (-200, 440)
    switch = nodes.new('GeometryNodeSwitch')
    switch.input_type = 'GEOMETRY'
    switch.label = 'Viewport cache / render LOD'
    switch.location = (70, 180)
    links.new(viewport.outputs[0], switch.inputs['Switch'])
    links.new(proxy.outputs['Geometry'], switch.inputs['True'])
    links.new(render_geometry, switch.inputs['False'])
    links.new(switch.outputs[0], setmat.inputs['Geometry'])
    ensure_toggle(group)


def ensure(obj, mod, collection):
    socket = getattr(mod.properties.inputs, socket_id(mod.node_group))
    proxy = socket.value
    if isinstance(proxy, bpy.types.Object) and proxy.type == 'POINTCLOUD':
        return proxy
    cloud = bpy.data.pointclouds.new(obj.name + ' viewport points')
    proxy = bpy.data.objects.new(obj.name + ' viewport LOD', cloud)
    collection.objects.link(proxy)
    proxy.hide_viewport = True
    proxy.hide_render = True
    proxy.hide_select = True
    socket.value = proxy
    obj.update_tag()
    return proxy


def duplicate(obj, mod, proxy, collection):
    copy = proxy.copy()
    copy.data = proxy.data.copy()
    collection.objects.link(copy)
    getattr(mod.properties.inputs, socket_id(mod.node_group)).value = copy
    obj.update_tag()
    return copy


def remove(mod):
    socket = getattr(mod.properties.inputs, socket_id(mod.node_group))
    proxy = socket.value
    if isinstance(proxy, bpy.types.Object) and proxy.type == 'POINTCLOUD':
        data = proxy.data
        bpy.data.objects.remove(proxy, do_unlink=True)
        if data.users == 0:
            bpy.data.pointclouds.remove(data)


def scratch(shape, dtype):
    """An array in a temporary file that the system deletes itself, even after a crash."""
    size = int(np.prod(shape)) * np.dtype(dtype).itemsize
    try:
        if size and shutil.disk_usage(tempfile.gettempdir()).free > size + DISK_RESERVE:
            with tempfile.TemporaryFile(prefix='laz_viewport_') as file:
                return np.memmap(file, dtype=dtype, mode='w+', shape=shape)
    except OSError as exc:
        lod_trace.event('LOD CACHE in memory: %s', exc)
    # A full disk must not switch LOD off.
    return np.empty(shape, dtype=dtype)


def read_source(mesh, counts):
    """Copy what sorting needs. Only the main thread may touch Blender data."""
    n = len(mesh.vertices)
    cells = np.empty(n, dtype=np.int32)
    ranks = np.empty(n, dtype=np.int32)
    coords = np.empty((n, 3), dtype=np.float32)
    mesh.attributes['laz_lod_cell'].data.foreach_get('value', cells)
    mesh.attributes['laz_lod_rank'].data.foreach_get('value', ranks)
    mesh.attributes['position'].data.foreach_get('vector', coords.reshape(-1))
    color = mesh.color_attributes.get('Col')
    raw, byte = None, False
    if color is not None and color.domain == 'POINT':
        byte = color.data_type == 'BYTE_COLOR'
        raw = np.empty((n, 4), dtype=np.float32)
        color.data.foreach_get('color_srgb' if byte else 'color', raw.reshape(-1))
    return mesh.session_uid, cells, ranks, coords, raw, byte, counts.copy()


def order_source(data, cancel=None):
    """Write points ordered by cell and rank, so that every quota is one contiguous slice."""
    key, cells, ranks, coords, raw, byte, counts = data
    n = len(cells)
    starts = np.cumsum(counts, dtype=np.int64) - counts
    order = np.empty(n, dtype=np.int32)
    positions = scratch((n, 3), np.float32)
    colors = None
    if raw is not None:
        colors = scratch((n, 4), np.uint8 if byte else np.float32)
    for start in range(0, n, BATCH):
        stop = min(start + BATCH, n)
        order[starts[cells[start:stop]] + ranks[start:stop]] = np.arange(start, stop, dtype=np.int32)
    for start in range(0, n, BATCH):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        part = order[start:start + BATCH]
        positions[start:start + BATCH] = coords[part]
        if raw is not None:
            values = raw[part]
            colors[start:start + BATCH] = np.rint(values.clip(0, 1) * 255).astype(np.uint8) if byte else values
    _cache[key] = (positions, colors, starts)


def cached_source(mesh):
    source = _cache.get(mesh.session_uid)
    return source if source is not None and len(source[0]) == len(mesh.vertices) else None


def gather(key, counts, quotas, scales, diameter, debug=False, cancel=None):
    """Collect the selected points. Uses NumPy only and is safe on the worker thread."""
    positions, colors, starts = _cache[key]
    total = int(quotas.sum(dtype=np.int64))
    co = np.empty((total, 3), dtype=np.float32)
    rgba = np.empty((total, 4), dtype=np.float32) if colors is not None or debug else None
    out = 0
    for index in np.flatnonzero(quotas):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        # Long cells are split so that the interface thread is never locked out for long.
        first, left = int(starts[index]), int(quotas[index])
        while left:
            size = min(left, BATCH)
            co[out:out + size] = positions[first:first + size]
            if rgba is not None and not debug:
                part = colors[first:first + size]
                if part.dtype == np.uint8:
                    rgba[out:out + size, :3] = _LINEAR[part[:, :3]]
                    rgba[out:out + size, 3] = _BYTE[part[:, 3]]
                else:
                    rgba[out:out + size] = part
            out, first, left = out + size, first + size, left - size
    radii = np.repeat(scales.astype(np.float32) * np.float32(diameter * 0.5), quotas)
    if debug:
        rgba = np.repeat(lod_debug.colors(counts, quotas), quotas, axis=0)
    return co, radii, rgba


def submit(mesh, *args, cancel):
    """Prepare points in the background; returns a future with the gather() result."""
    global _worker
    if _worker is None:
        _worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='LAZ-LOD')
    key, data = mesh.session_uid, None
    if cached_source(mesh) is None and (key, len(mesh.vertices)) not in _ordering:
        drop_source(key)
        data = read_source(mesh, args[0])
        _ordering.add((key, len(mesh.vertices)))

    def run():
        nonlocal data
        if data is not None:
            try:
                # Not cancelled with the view: the next view needs the same order.
                order_source(data, _stop)
            finally:
                _ordering.discard((key, len(data[1])))
                data = None
        return gather(key, *args, cancel=cancel)
    return _worker.submit(run)


def update(obj, proxy, counts, quotas, scales, diameter, debug=False):
    """Prepare and publish at once, for the first display of a cloud."""
    if cached_source(obj.data) is None:
        finish_worker()
        drop_source(obj.data.session_uid)
        order_source(read_source(obj.data, counts))
    publish(obj, proxy, gather(obj.data.session_uid, counts, quotas, scales, diameter, debug), diameter, debug)


def publish(obj, proxy, points, diameter, debug=False):
    """Swap in the prepared points; the source mesh is never re-evaluated by GN in the viewport."""
    co, radii, rgba = points
    uid = obj.session_uid
    cloud = bpy.data.pointclouds.new(obj.name + ' viewport points')
    try:
        cloud.resize(len(co))
        if len(co):
            # Attribute access copies whole arrays. points.foreach_set('co'/'radius') and
            # byte colors convert every value separately and are 30-250 times slower.
            cloud.attributes['position'].data.foreach_set('vector', co.reshape(-1))
            radius = cloud.attributes.get('radius') or cloud.attributes.new('radius', 'FLOAT', 'POINT')
            radius.data.foreach_set('value', radii)
            if rgba is not None:
                color = cloud.color_attributes.new(name='Col', type='FLOAT_COLOR', domain='POINT')
                color.data.foreach_set('color', rgba.reshape(-1))
        previous = proxy.data
    except Exception:
        bpy.data.pointclouds.remove(cloud)
        raise
    lod_trace.event("PROXY SWAP BEGIN source=%s proxy=%s old=%s new=%s points=%d",
                    uid, proxy.session_uid, previous.session_uid, cloud.session_uid, len(co))
    proxy.data = cloud
    proxy['laz_lod_diameter'] = float(diameter)
    proxy['laz_lod_debug'] = bool(debug)
    proxy['laz_lod_ready'] = True
    proxy.update_tag()
    lod_trace.tagged("proxy swap", uid)
    if previous.users == 0:
        bpy.data.pointclouds.remove(previous)
    lod_trace.event("PROXY SWAP END source=%s", uid)


def release(proxy):
    """Free the cached points while LOD is off."""
    if not proxy.get('laz_lod_ready'):
        return
    previous = proxy.data
    proxy.data = bpy.data.pointclouds.new(previous.name)
    proxy['laz_lod_ready'] = False
    if previous.users == 0:
        bpy.data.pointclouds.remove(previous)


def drop_source(key):
    # Never close the maps explicitly: the worker may still be reading them.
    # Each file disappears with the last reference to its array.
    _cache.pop(key, None)


def prune():
    """Forget deleted clouds."""
    alive = {mesh.session_uid for mesh in bpy.data.meshes}
    for key in [key for key in _cache if key not in alive]:
        drop_source(key)


def finish_worker():
    global _worker
    if _worker is not None:
        _stop.set()
        _worker.shutdown(wait=True, cancel_futures=True)
        _worker = None
        _stop.clear()
    _ordering.clear()


def reset():
    finish_worker()
    _cache.clear()
