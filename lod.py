# SPDX-License-Identifier: GPL-3.0-or-later
"""Spatial level of detail for imported LAS/LAZ meshes.

The original mesh and colors stay intact. A small, hidden mesh holds the per-cell
point quotas for the viewport and render. Geometry Nodes only emits selected
points, using a stable shuffled rank within each cell.
"""
import logging
import math
import threading
import time
from collections import deque

import bpy
import numpy as np
from mathutils import Vector
from . import lod_proxy, lod_trace, measure_snap, lod_debug

GROUP_NAME = 'LAZ_Points_LOD_v3'
CELL_SIZE = 32.0
CELL_ATTR = 'laz_lod_cell'
RANK_ATTR = 'laz_lod_rank'
COUNT_ATTR = 'laz_lod_count'
MODES = ('view', 'render')
HELPER_SOCKET = 'LOD cells'
_cache = {}
_last_view = {}
_view_motion = {}
_view_jobs = {}
_applied = {}
VIEW_IDLE = 0.15
VIEW_UPDATE_SLICE = 0.012
# Cells keep their points while the ideal quota stays within this range, so
# small view changes reuse the cache instead of uploading it again.
KEEP_LOW, KEEP_HIGH = 0.75, 1.6
# Interval between frames while the user moves the view.
SLOW_FRAME, GOOD_FRAME, FAST_FRAME = 0.030, 0.022, 0.019
MIN_SPEED = 0.15
_speed = 1.0
_frames = deque(maxlen=60)
_drawn = {}
_draw_handle = None
# Keep enough samples to cover the displayed image even in an elevated or
# orthographic view, where distance alone can substantially under-sample it.
SCREEN_POINTS_PER_PIXEL = 1.5
_rendering = False
_render_frame = None
_timer_failed = False


def named_attribute(nodes, name, data_type):
    node = nodes.new('GeometryNodeInputNamedAttribute')
    node.data_type = data_type
    node.inputs['Name'].default_value = name
    return node.outputs['Attribute']


def add_selection(ng, inp, mesh_pts):
    """Mesh-to-Points selection avoids allocating a full point cloud first."""
    nodes, links = ng.nodes, ng.links
    info = nodes.new('GeometryNodeObjectInfo')
    info.location = (-900, -380)
    links.new(inp.outputs[HELPER_SOCKET], info.inputs['Object'])
    cell = named_attribute(nodes, CELL_ATTR, 'INT')
    cell.node.location = (-900, -630)
    rank = named_attribute(nodes, RANK_ATTR, 'INT')
    rank.node.location = (-430, -350)
    viewport = nodes.new('GeometryNodeIsViewport')
    viewport.location = (-900, -1040)

    def mode_sample(prefix, data_type, y):
        samples = []
        for mode, offset in zip(MODES, (0, -180)):
            attr = named_attribute(nodes, f'laz_lod_{prefix}_{mode}', data_type)
            attr.node.location = (-900, y + offset)
            sample = nodes.new('GeometryNodeSampleIndex')
            sample.data_type = data_type
            sample.domain = 'POINT'
            sample.location = (-650, y + offset)
            links.new(info.outputs['Geometry'], sample.inputs['Geometry'])
            links.new(attr, sample.inputs['Value'])
            links.new(cell, sample.inputs['Index'])
            samples.append(sample.outputs['Value'])
        switch = nodes.new('GeometryNodeSwitch')
        switch.input_type = data_type
        switch.location = (-420, y)
        links.new(viewport.outputs[0], switch.inputs['Switch'])
        links.new(samples[0], switch.inputs['True'])
        links.new(samples[1], switch.inputs['False'])
        return switch.outputs[0]

    quota = mode_sample('quota', 'INT', -780)
    scale = mode_sample('scale', 'FLOAT', -1260)
    compare = nodes.new('FunctionNodeCompare')
    compare.data_type = 'INT'
    compare.operation = 'LESS_THAN'
    compare.location = (-180, -300)
    links.new(rank, compare.inputs['A'])
    links.new(quota, compare.inputs['B'])
    links.new(compare.outputs[0], mesh_pts.inputs['Selection'])
    radius = nodes.new('ShaderNodeMath')
    radius.name = 'LAZ_BaseRadius'
    radius.label = 'Base radius × LOD coverage'
    radius.operation = 'MULTIPLY'
    radius.location = (-180, -520)
    radius.inputs[0].default_value = 0.1
    links.new(scale, radius.inputs[1])
    links.new(radius.outputs[0], mesh_pts.inputs['Radius'])


def set_attribute(mesh, name, data_type, values):
    attr = mesh.attributes.get(name)
    if attr is None:
        attr = mesh.attributes.new(name=name, type=data_type, domain='POINT')
    attr.data.foreach_set('value', values)


def helper_collection(scene):
    for collection in scene.collection.children:
        if collection.get('laz_lod_helpers'):
            return collection
    collection = bpy.data.collections.new('LAZ LOD (internal)')
    collection['laz_lod_helpers'] = True
    collection.hide_render = True
    collection.hide_viewport = True
    scene.collection.children.link(collection)
    return collection


def socket_id(group):
    return next(item.identifier for item in group.interface.items_tree
                if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name == HELPER_SOCKET)


def ensure_cells(scene, obj, mod):
    """Build once on first use; older imported meshes are upgraded in-place."""
    ident = socket_id(mod.node_group)
    helper = getattr(mod.properties.inputs, ident).value
    mesh = obj.data
    if (isinstance(helper, bpy.types.Object) and helper.type == 'MESH'
            and helper.data.attributes.get(COUNT_ATTR) is not None
            and mesh.attributes.get(CELL_ATTR) is not None
            and mesh.attributes.get(RANK_ATTR) is not None
            and helper.get('laz_lod_source_count') == len(mesh.vertices)):
        return helper
    n = len(mesh.vertices)
    if not n:
        return None
    coords = np.empty((n, 3), dtype=np.float32)
    mesh.attributes['position'].data.foreach_get('vector', coords.reshape(-1))
    origin = coords.min(axis=0)
    grid = np.floor((coords - origin) / CELL_SIZE).astype(np.int32)
    shape = grid.max(axis=0).astype(np.int64) + 1
    keys = (grid[:, 0].astype(np.int64) * shape[1] + grid[:, 1]) * shape[2] + grid[:, 2]
    space = int(shape.prod())
    if space <= max(4 * n, 1_000_000):
        # Counting is much faster than sorting millions of keys.
        full = np.bincount(keys, minlength=space)
        unique = np.flatnonzero(full)
        counts = full[unique].astype(np.int32)
        lookup = np.zeros(space, dtype=np.int32)
        lookup[unique] = np.arange(len(unique), dtype=np.int32)
        cells = lookup[keys]
    else:
        unique, cells, counts = np.unique(keys, return_inverse=True, return_counts=True)
        cells = cells.astype(np.int32)
        counts = counts.astype(np.int32)
    # The rank is a stable pseudorandom order, so reducing the quota only
    # removes points and increasing it restores precisely the same points.
    shuffled = np.random.default_rng(42).permutation(n).astype(np.int32)
    # NumPy sorts 16-bit integers in linear time.
    small = np.uint16 if len(counts) <= 65536 else np.int32
    order = shuffled[np.argsort(cells[shuffled].astype(small), kind='stable')]
    starts = np.cumsum(counts, dtype=np.int64) - counts
    ranks = np.empty(n, dtype=np.int32)
    ranks[order] = np.arange(n, dtype=np.int64) - np.repeat(starts, counts)
    centers = np.column_stack((unique // (shape[1] * shape[2]),
                              (unique // shape[2]) % shape[1], unique % shape[2]))
    centers = origin + (centers.astype(np.float32) + 0.5) * CELL_SIZE
    set_attribute(mesh, CELL_ATTR, 'INT', cells)
    set_attribute(mesh, RANK_ATTR, 'INT', ranks)
    mesh.update()
    data = bpy.data.meshes.new(obj.name + ' LOD cells')
    data.vertices.add(len(counts))
    data.vertices.foreach_set('co', centers.astype(np.float32).reshape(-1))
    set_attribute(data, COUNT_ATTR, 'INT', counts)
    for mode in MODES:
        set_attribute(data, f'laz_lod_quota_{mode}', 'INT', counts)
        set_attribute(data, f'laz_lod_scale_{mode}', 'FLOAT', np.ones(len(counts), dtype=np.float32))
    data.update()
    helper = bpy.data.objects.new(obj.name + ' LOD cells', data)
    helper_collection(scene).objects.link(helper)
    helper.hide_render = True
    helper.hide_viewport = True
    helper.hide_select = True
    helper['laz_lod_source_count'] = n
    getattr(mod.properties.inputs, ident).value = helper
    obj.update_tag()
    return helper


def remove_cells(obj):
    for mod in obj.modifiers:
        if mod.type != 'NODES' or not mod.node_group or mod.node_group.name != GROUP_NAME:
            continue
        if mod.node_group.nodes.get('LAZ_ViewportProxy') is not None:
            lod_proxy.remove(mod)
        helper = getattr(mod.properties.inputs, socket_id(mod.node_group)).value
        if not isinstance(helper, bpy.types.Object):
            continue
        data = helper.data
        _cache.pop(data.as_pointer(), None)
        bpy.data.objects.remove(helper, do_unlink=True)
        if data.users == 0:
            bpy.data.meshes.remove(data)


def cloud_entries(scene):
    seen_helpers = set()
    for obj in list(scene.objects):
        if obj.type != 'MESH' or 'source_laz' not in obj or 'classification' not in obj:
            continue
        for mod in obj.modifiers:
            if mod.type == 'NODES' and mod.node_group and mod.node_group.name == GROUP_NAME:
                socket = getattr(mod.properties.inputs, socket_id(mod.node_group))
                helper = socket.value
                if (isinstance(helper, bpy.types.Object) and helper.type == 'MESH'
                        and not helper.library and not helper.data.library and not obj.library):
                    # Duplicating a cloud in Blender also copies its modifier input.
                    # Each transformed copy needs its own quotas to honor the cap.
                    if helper.as_pointer() in seen_helpers:
                        copy = helper.copy()
                        copy.data = helper.data.copy()
                        helper_collection(scene).objects.link(copy)
                        socket.value = copy
                        obj.update_tag()
                        helper = copy
                    seen_helpers.add(helper.as_pointer())
                    yield obj, mod, helper
                break


def cell_data(helper):
    data = helper.data
    key = data.as_pointer()
    cached = _cache.get(key)
    if cached is None or cached[0] != len(data.vertices):
        n = len(data.vertices)
        centers = np.empty((n, 3), dtype=np.float32)
        counts = np.empty(n, dtype=np.int32)
        data.vertices.foreach_get('co', centers.reshape(-1))
        data.attributes[COUNT_ATTR].data.foreach_get('value', counts)
        cached = (n, centers, counts)
        _cache[key] = cached
    return cached[1], cached[2]


def fit_screen_budget(counts, weights, budget):
    """Reduce requested pixel density before capping at the available samples.

    Sparse cells can stay at full quality when dense cells need thinning.
    Scaling the already-capped quotas would reduce sparse cells unnecessarily.
    """
    if budget <= 0:
        return np.zeros(len(counts), dtype=np.float64)
    low, high = 0.0, 1.0
    for _ in range(24):
        factor = (low + high) * 0.5
        if np.minimum(counts, weights * factor).sum() <= budget:
            low = factor
        else:
            high = factor
    return np.minimum(counts, weights * low)


def allocate(counts, distances, quality, budget, in_frame=None, strength=0.35, quantize=False,
             screen_pixels=None):
    """Share the cap across cells, retaining a lightweight off-frame preview."""
    quality = max(1.0, float(quality))
    if in_frame is None:
        in_frame = np.ones(len(counts), dtype=bool)
    distance_demand = counts * np.minimum(1.0, (quality / np.maximum(quality, distances)) ** 2)
    desired = distance_demand.copy()
    screen_weights = None
    if screen_pixels is not None and SCREEN_POINTS_PER_PIXEL > 0:
        screen_weights = np.maximum(distance_demand, screen_pixels * SCREEN_POINTS_PER_PIXEL)
        desired[in_frame] = np.minimum(counts[in_frame], screen_weights[in_frame])
    desired[~in_frame] *= 0.05
    inside_total = desired[in_frame].sum()
    outside_total = desired[~in_frame].sum()
    if inside_total + outside_total > budget:
        # Reserve at most 3% of the budget for context during orbit/pan.
        outside_budget = min(outside_total, max(budget - inside_total, budget * 0.03))
        inside_budget = budget - outside_budget
        if outside_total:
            desired[~in_frame] *= outside_budget / outside_total
        if inside_total > inside_budget:
            near = in_frame & (distances <= quality)
            near_count = int(counts[near].sum(dtype=np.int64))
            far = in_frame & ~near
            if near_count <= inside_budget:
                far_total = desired[far].sum()
                if screen_weights is not None and far_total:
                    desired[far] = fit_screen_budget(counts[far], screen_weights[far], inside_budget - near_count)
                elif far_total:
                    desired[far] *= (inside_budget - near_count) / far_total
            else:
                # The near region alone exceeds the cap. Preserve the existing
                # close-up allocation instead of stealing points for the floor.
                desired[in_frame] = distance_demand[in_frame]
                desired[in_frame] *= inside_budget / desired[in_frame].sum()
    quotas = np.floor(desired).astype(np.int32)
    target = min(int(budget), int(round(desired.sum())))
    remainder = target - int(quotas.sum(dtype=np.int64))
    if remainder > 0:
        order = np.argsort(-(desired - quotas), kind='stable')[:remainder]
        quotas[order] += 1
    quotas = np.minimum(counts, quotas)
    if quantize:
        # Small distance changes should not rebuild a large viewport cache.
        step = np.maximum(1, np.exp2(np.floor(np.log2(np.maximum(quotas, 1))) - 4)).astype(np.int32)
        quotas = np.where(quotas == counts, counts, (quotas // step) * step)
    coverage = np.sqrt(counts / np.maximum(quotas, 1)).clip(1.0, 12.0)
    scales = (1.0 + np.clip(strength, 0.0, 1.0) * (coverage - 1.0)).astype(np.float32)
    return quotas, scales


def keep_similar(quotas, previous, counts, budget):
    """Reuse earlier quotas that are still close enough, within the shared budget."""
    close = (previous >= quotas * KEEP_LOW) & (previous <= quotas * KEEP_HIGH) & (previous <= counts)
    close |= np.abs(previous - quotas) <= 16
    # Never settle for less where every original point is wanted.
    close &= (quotas < counts) | (previous == counts)
    kept = np.where(close, previous, quotas)
    return kept if kept.sum(dtype=np.int64) <= budget else quotas


def enabled(scene):
    return bool(scene.get('laz_lod_applied_enabled', scene.laz_lod_enabled))


def view_budget(scene):
    speed = _speed if scene.laz_lod_auto else 1.0
    return scene.get('laz_lod_applied_budget', scene.laz_lod_budget) * 1_000_000 * speed


def track_frames():
    """Draw callback: collect the frame rate while the user moves the view."""
    space, region = bpy.context.space_data, bpy.context.region
    if region is None or space is None or space.region_3d is None:
        return
    now = time.perf_counter()
    matrix = space.region_3d.perspective_matrix.copy()
    before = _drawn.get(region.as_pointer())
    _drawn[region.as_pointer()] = (now, matrix)
    if before is not None and before[1] != matrix and now - before[0] < 0.6:
        _frames.append(now - before[0])


def adapt_speed():
    """Fit the viewport budget to this computer after each movement.

    The quick quarter of the frames counts, because slow mouse movement also
    produces long intervals between frames on a fast computer.
    """
    global _speed
    if len(_frames) < 8:
        return
    frame = float(np.quantile(np.fromiter(_frames, dtype=np.float64), 0.25))
    _frames.clear()
    if frame > SLOW_FRAME:
        _speed = max(MIN_SPEED, _speed * max(0.4, GOOD_FRAME / frame))
    elif frame < FAST_FRAME and _speed < 1.0:
        _speed = min(1.0, _speed * 1.3)
    lod_trace.event("SPEED frame_ms=%.1f factor=%.2f", frame * 1000, _speed)


def start_tracking():
    global _draw_handle
    if _draw_handle is None and not bpy.app.background:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(track_frames, (), 'WINDOW', 'POST_PIXEL')


def stop_tracking():
    global _draw_handle
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
        _draw_handle = None


def show_all(scene):
    """LOD off: Geometry Nodes filters the source mesh by a plain percentage."""
    percent = {'view': scene.laz_display_percent / 100, 'render': scene.laz_render_percent / 100}
    for obj, mod, helper in list(cloud_entries(scene)):
        lod_proxy.ensure_nodes(mod.node_group)
        _, counts = cell_data(helper)
        ones = np.ones(len(counts), dtype=np.float32)
        changed = False
        for mode, share in percent.items():
            quota = np.rint(counts * share).astype(np.int32)
            previous = np.empty(len(counts), dtype=np.int32)
            helper.data.attributes[f'laz_lod_quota_{mode}'].data.foreach_get('value', previous)
            scale = np.empty(len(counts), dtype=np.float32)
            helper.data.attributes[f'laz_lod_scale_{mode}'].data.foreach_get('value', scale)
            if not np.array_equal(quota, previous) or not np.array_equal(scale, ones):
                set_attribute(helper.data, f'laz_lod_quota_{mode}', 'INT', quota)
                set_attribute(helper.data, f'laz_lod_scale_{mode}', 'FLOAT', ones)
                changed = True
        if changed:
            helper.data.update()
            helper.update_tag()
        lod_proxy.set_enabled(obj, mod, False)
        proxy = getattr(mod.properties.inputs, lod_proxy.socket_id(mod.node_group)).value
        if proxy is not None:
            lod_proxy.release(proxy)


def camera_projection(scene, camera, depsgraph=None):
    if camera is None or camera.data.type == 'PANO':
        return None
    if depsgraph is None:
        depsgraph = bpy.context.evaluated_depsgraph_get()
    render = scene.render
    projection = camera.calc_matrix_camera(depsgraph, x=render.resolution_x, y=render.resolution_y,
                                           scale_x=render.pixel_aspect_x, scale_y=render.pixel_aspect_y)
    return np.asarray(projection @ camera.matrix_world.inverted_safe(), dtype=np.float64)


def viewport_projection(scene, space):
    if space is None:
        return None
    if space.region_3d.view_perspective == 'CAMERA':
        return camera_projection(scene, space.camera or scene.camera)
    return np.asarray(space.region_3d.perspective_matrix, dtype=np.float64)


def viewport_pixel_size(scene, space):
    """Size of the actual 3D window region, excluding editor chrome."""
    if space is None or bpy.app.background:
        return None
    for window in bpy.context.window_manager.windows:
        if window.scene == scene:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D' and area.spaces.active == space:
                    region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                    if region is not None and region.width > 0 and region.height > 0:
                        return region.width, region.height
    return None


def render_pixel_size(scene):
    render = scene.render
    return (max(1, render.resolution_x * render.resolution_percentage // 100),
            max(1, render.resolution_y * render.resolution_percentage // 100))


def projected_pixel_area(centers, matrix, projection, pixel_size):
    """Conservative projected footprint of each local 32 m LOD cell.

    Bound the projected cell using its clip-space center and transformed
    half-extents, then clip the rectangle to the image. No per-point projection
    or screen-sized buffers are necessary. Both camera types are supported.
    """
    if projection is None or pixel_size is None or not len(centers):
        return np.zeros(len(centers), dtype=np.float64)
    width, height = pixel_size
    # Only horizontal, vertical and homogeneous depth coordinates are needed.
    transform = (projection @ matrix)[[0, 1, 3]]
    clip_centers = centers @ transform[:, :3].T + transform[:, 3]
    extent = np.abs(transform[:, :3]).sum(axis=1) * (CELL_SIZE * 0.5)
    if extent[2] < 1e-12:
        # In an orthographic view the projected half-extents are constant,
        # so each cell requires only its projected center and two extents.
        w = transform[2, 3]
        if w <= 1e-8:
            return np.zeros(len(centers), dtype=np.float64)
        xy = clip_centers[:, :2] / w
        lo = np.clip(xy - extent[:2] / w, -1.0, 1.0)
        hi = np.clip(xy + extent[:2] / w, -1.0, 1.0)
        span = (hi - lo) * (width * 0.5, height * 0.5)
        return span[:, 0] * span[:, 1]
    # Bound x/w and y/w without projecting all eight corners. Treating the
    # clip-space component ranges independently is conservative even when
    # a cell is rotated or its nearer and farther corners have different w.
    min_w = clip_centers[:, 2] - extent[2]
    max_w = clip_centers[:, 2] + extent[2]
    visible = max_w > 1e-8
    crosses_eye = visible & (min_w <= 1e-8)
    near_w = np.maximum(min_w[:, None], 1e-8)
    far_w = np.maximum(max_w[:, None], 1e-8)
    min_xy = clip_centers[:, :2] - extent[:2]
    max_xy = clip_centers[:, :2] + extent[:2]
    lo = np.clip(min_xy / np.where(min_xy < 0, near_w, far_w), -1.0, 1.0)
    hi = np.clip(max_xy / np.where(max_xy > 0, near_w, far_w), -1.0, 1.0)
    span = (hi - lo) * (width * 0.5, height * 0.5)
    pixels = span[:, 0] * span[:, 1]
    pixels[~visible] = 0.0
    # A cell crossing the perspective eye may occupy much of the image.
    pixels[crosses_eye] = width * height
    return pixels


def inside_frame(world, radius, projection):
    if projection is None:
        return np.ones(len(world), dtype=bool)
    # Conservative sphere/frustum tests. A margin avoids thinning cells just
    # outside the image while the user is moving the view.
    margin = 1.15
    r0, r1, r2, r3 = projection
    planes = np.array((margin*r3+r0, margin*r3-r0, margin*r3+r1, margin*r3-r1,
                       r3+r2, r3-r2))
    signed = world @ planes[:, :3].T + planes[:, 3]
    return np.all(signed >= -radius * np.linalg.norm(planes[:, :3], axis=1), axis=1)


def viewport_context(scene):
    if bpy.app.background:
        return None, scene.view_layers[0] if scene.view_layers else None, None, None
    candidates = []
    for window in bpy.context.window_manager.windows:
        if window.scene != scene:
            continue
        for area in window.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            space = area.spaces.active
            rv = space.region_3d
            if rv is None:
                continue
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None or region.width <= 0 or region.height <= 0:
                continue
            if rv.view_perspective == 'CAMERA' and (space.camera or scene.camera):
                eye = (space.camera or scene.camera).matrix_world.translation.copy()
            elif rv.view_perspective == 'ORTHO':
                eye = rv.view_location + rv.view_rotation @ Vector((0, 0, rv.view_distance))
            else:
                eye = rv.view_matrix.inverted_safe().translation.copy()
            size = (region.width, region.height)
            candidates.append((size[0] * size[1], eye, window.view_layer, space, size))
    if not candidates:
        return None, None, None, None
    _, eye, layer, space, size = max(candidates, key=lambda item: item[0])
    return eye, layer, space, size


def viewport_eye(scene):
    eye, layer, space, _ = viewport_context(scene)
    return eye, layer, space


def render_objects(scene):
    visible = set()
    def walk(layer_collection):
        collection = layer_collection.collection
        if layer_collection.exclude or collection.hide_render:
            return
        visible.update(obj.as_pointer() for obj in collection.objects if not obj.hide_render)
        for child in layer_collection.children:
            walk(child)
    for layer in scene.view_layers:
        if layer.use:
            walk(layer.layer_collection)
    return visible


def update(scene, mode, eye=None, layer=None, space=None, depsgraph=None, projection=None, defer=False,
           pixel_size=None):
    if scene.library:
        return (0, []) if defer else 0
    lod_trace.event("PLAN BEGIN mode=%s frame=%d deferred=%s", mode, scene.frame_current, defer)
    entries = list(cloud_entries(scene))
    if not entries:
        lod_trace.event("PLAN END mode=%s empty", mode)
        return (0, []) if defer else 0
    visible = render_objects(scene) if mode == 'render' else None
    records = []
    visible_counts = []
    distances = []
    frames = []
    screen_areas = []
    seen_proxies = set()
    diameter = scene.get('laz_lod_applied_diameter', scene.laz_point_diameter)
    quality = max(1.0, float(scene.get('laz_lod_applied_distance', scene.laz_lod_distance)))
    debug = lod_debug.enabled()
    if pixel_size is None:
        pixel_size = render_pixel_size(scene) if mode == 'render' else viewport_pixel_size(scene, space)
    # A camera view can be zoomed inside the viewport. The camera frustum
    # still determines visibility, while the actual viewport matrix determines
    # the number of pixels available to display a cell.
    screen_projection = (np.asarray(space.region_3d.perspective_matrix, dtype=np.float64)
                         if mode == 'view' and space is not None and space.region_3d.view_perspective == 'CAMERA'
                         else projection)
    use_screen_density = (SCREEN_POINTS_PER_PIXEL > 0 and screen_projection is not None and pixel_size is not None)
    for obj, mod, helper in entries:
        centers, counts = cell_data(helper)
        proxy = None
        if mode == 'view':
            lod_proxy.ensure_nodes(mod.node_group)
            proxy = lod_proxy.ensure(obj, mod, helper_collection(scene))
            if proxy.as_pointer() in seen_proxies:
                proxy = lod_proxy.duplicate(obj, mod, proxy, helper_collection(scene))
            seen_proxies.add(proxy.as_pointer())
        if mode == 'render':
            show = obj.as_pointer() in visible and mod.show_render
        else:
            show = mod.show_viewport and (obj.visible_get(view_layer=layer, viewport=space)
                                          if layer else not obj.hide_viewport)
        records.append((obj, helper, proxy, counts, show))
        if not show:
            continue
        if eye is None:
            dist = np.zeros(len(counts), dtype=np.float64)
            in_frame = np.ones(len(counts), dtype=bool)
            if use_screen_density:
                screen_areas.append(np.zeros(len(counts), dtype=np.float64))
        else:
            evaluated = obj.evaluated_get(depsgraph) if depsgraph is not None else obj
            matrix = np.asarray(evaluated.matrix_world, dtype=np.float64)
            world = centers @ matrix[:3, :3].T + matrix[:3, 3]
            half_diagonal = CELL_SIZE * math.sqrt(3) * 0.5 * np.linalg.norm(matrix[:3, :3], axis=0).max()
            dist = np.maximum(0, np.linalg.norm(world - np.asarray(eye), axis=1) - half_diagonal)
            in_frame = inside_frame(world, half_diagonal, projection)
            if use_screen_density:
                # The full-quality region already requests every original
                # point. Only visible cells beyond it need a pixel footprint.
                needs_screen = in_frame & (dist > quality)
                if np.all(needs_screen):
                    pixels = projected_pixel_area(centers, matrix, screen_projection, pixel_size)
                else:
                    pixels = np.zeros(len(counts), dtype=np.float64)
                    pixels[needs_screen] = projected_pixel_area(centers[needs_screen], matrix, screen_projection, pixel_size)
                screen_areas.append(pixels)
        visible_counts.append(counts)
        distances.append(dist)
        frames.append(in_frame)
    if visible_counts:
        quotas, scales = allocate(np.concatenate(visible_counts), np.concatenate(distances),
                                 quality,
                                 view_budget(scene) if mode == 'view' else
                                 scene.get('laz_lod_applied_budget', scene.laz_lod_budget) * 1_000_000,
                                 np.concatenate(frames),
                                 scene.get('laz_lod_applied_strength', scene.laz_lod_strength),
                                 quantize=(mode == 'view'),
                                 screen_pixels=np.concatenate(screen_areas) if use_screen_density else None)
        if mode == 'view':
            held = []
            for _, helper, proxy, counts, show in records:
                if show:
                    before = np.zeros(len(counts), dtype=np.int32)
                    if proxy.get('laz_lod_ready'):
                        helper.data.attributes['laz_lod_quota_view'].data.foreach_get('value', before)
                    held.append(before)
            all_counts = np.concatenate(visible_counts)
            kept = keep_similar(quotas, np.concatenate(held), all_counts, view_budget(scene))
            if kept is not quotas:
                quotas = kept
                strength = float(np.clip(scene.get('laz_lod_applied_strength', scene.laz_lod_strength), 0, 1))
                coverage = np.sqrt(all_counts / np.maximum(quotas, 1)).clip(1.0, 12.0)
                scales = (1.0 + strength * (coverage - 1.0)).astype(np.float32)
    else:
        quotas, scales = np.empty(0, dtype=np.int32), np.empty(0, dtype=np.float32)
    start = 0
    changes = []
    for obj, helper, proxy, counts, show in records:
        if not show:
            q = np.zeros(len(counts), dtype=np.int32)
            s = np.ones(len(counts), dtype=np.float32)
        else:
            stop = start + len(counts)
            q, s = quotas[start:stop], scales[start:stop]
            start = stop
        data = helper.data
        previous = np.empty(len(counts), dtype=np.int32)
        previous_scale = np.empty(len(counts), dtype=np.float32)
        data.attributes[f'laz_lod_quota_{mode}'].data.foreach_get('value', previous)
        data.attributes[f'laz_lod_scale_{mode}'].data.foreach_get('value', previous_scale)
        different = not np.array_equal(q, previous) or not np.array_equal(s, previous_scale)
        proxy_changed = proxy is not None and (different or not proxy.get('laz_lod_ready')
                         or len(proxy.data.points) != int(q.sum()) or proxy.get('laz_lod_diameter') != diameter
                         or bool(proxy.get('laz_lod_debug', False)) != debug)
        if different or proxy_changed:
            changes.append((obj, helper, proxy, counts, q, s, diameter, different, proxy_changed, debug))
    total = int(quotas.sum(dtype=np.int64))
    lod_trace.event("PLAN END mode=%s points=%d objects=%d changes=%d", mode, total, len(entries), len(changes))
    if defer:
        # Apply reductions first, then increases. Even a partially published
        # viewport cache remains within the shared point budget.
        changes.sort(key=lambda c: int(c[4].sum()) - len(c[2].data.points))
        return total, changes
    for change in changes:
        apply_change(change, mode)
    if mode == 'render' and changes and depsgraph is not None:
        lod_trace.event("DEPSGRAPH UPDATE BEGIN mode=%s frame=%d", mode, scene.frame_current)
        depsgraph.update()
        lod_trace.event("DEPSGRAPH UPDATE END mode=%s frame=%d", mode, scene.frame_current)
    return total


def apply_change(change, mode, points=None):
    obj, helper, proxy, counts, quota, scale, diameter, different, proxy_changed, debug = change
    # Undo or deletion can invalidate RNA references between viewport slices.
    try:
        uid = obj.session_uid
        matching = next((m for m in obj.modifiers if m.type == 'NODES' and m.node_group
                         and m.node_group.name == GROUP_NAME), None)
        if matching is None or getattr(matching.properties.inputs, socket_id(matching.node_group)).value != helper:
            raise ReferenceError('LOD helper changed')
        if proxy is not None and getattr(matching.properties.inputs, lod_proxy.socket_id(matching.node_group)).value != proxy:
            raise ReferenceError('LOD proxy changed')
        helper.session_uid
        if proxy is not None:
            proxy.session_uid
    except ReferenceError as exc:
        lod_trace.event("STALE PLAN discarded mode=%s reason=%s", mode, exc)
        raise
    lod_trace.event("CHANGE BEGIN mode=%s source=%s points=%d proxy_change=%s", mode, uid, int(quota.sum()), proxy_changed)
    if proxy_changed:
        if points is None:
            lod_proxy.update(obj, proxy, counts, quota, scale, diameter, debug)
        else:
            lod_proxy.publish(obj, proxy, points, diameter, debug)
    if proxy is not None:
        lod_proxy.set_enabled(obj, matching, True)
    if different:
        data = helper.data
        set_attribute(data, f'laz_lod_quota_{mode}', 'INT', quota)
        set_attribute(data, f'laz_lod_scale_{mode}', 'FLOAT', scale)
        if mode == 'render':
            data.update()
            helper.update_tag()
            lod_trace.tagged("render quota", uid)
    lod_trace.event("CHANGE END mode=%s source=%s", mode, uid)


def refresh(scene):
    global _speed
    if scene.get('laz_lod_applied_budget') != scene.laz_lod_budget:
        _speed = 1.0  # Try the newly requested budget before limiting it again.
    scene['laz_lod_applied_enabled'] = scene.laz_lod_enabled
    scene['laz_lod_applied_budget'] = scene.laz_lod_budget
    scene['laz_lod_applied_distance'] = scene.laz_lod_distance
    scene['laz_lod_applied_strength'] = scene.laz_lod_strength
    scene['laz_lod_applied_diameter'] = scene.laz_point_diameter
    cancel_view_job(scene.as_pointer())
    if not scene.laz_lod_enabled:
        show_all(scene)
    elif not rendering():
        eye, layer, space, pixel_size = viewport_context(scene)
        # The first display must be complete, or millions of source points would
        # be drawn meanwhile. Later changes are prepared in the background.
        if not bpy.app.background and not proxies_ready(scene):
            update(scene, 'view', eye, layer, space, projection=viewport_projection(scene, space), pixel_size=pixel_size)
        camera = scene.camera
        update(scene, 'render', camera.matrix_world.translation if camera else eye,
               projection=camera_projection(scene, camera))
    _last_view.pop(scene.as_pointer(), None)
    _view_motion.pop(scene.as_pointer(), None)
    _applied[scene.as_pointer()] = _applied.get(scene.as_pointer(), 0) + 1


def proxies_ready(scene):
    for obj, mod, helper in cloud_entries(scene):
        proxy = (getattr(mod.properties.inputs, lod_proxy.socket_id(mod.node_group)).value
                 if mod.node_group.nodes.get('LAZ_ViewportProxy') is not None else None)
        if proxy is None or not proxy.get('laz_lod_ready'):
            return False
    return True


def cancel_view_job(key):
    job = _view_jobs.pop(key, None)
    if job is not None:
        job.cancel.set()


def cancel_view_jobs():
    for key in list(_view_jobs):
        cancel_view_job(key)


class ViewJob:
    """One viewport refresh; NumPy work runs on a thread, Blender data on the main one."""
    AHEAD = 2

    def __init__(self, state, changes):
        self.state = state
        self.pending = deque(changes)
        self.futures = deque()
        self.cancel = threading.Event()

    def step(self):
        """Publish what is ready. Returns True when the refresh is complete."""
        started = time.monotonic()
        while self.pending:
            while len(self.futures) < min(self.AHEAD, len(self.pending)):
                obj, _, _, counts, quota, scale, diameter, _, proxy_changed, debug = self.pending[len(self.futures)]
                self.futures.append(lod_proxy.submit(obj.data, counts, quota, scale, diameter, debug, cancel=self.cancel)
                                    if proxy_changed else None)
            future = self.futures[0]
            if future is not None and not future.done():
                return False
            apply_change(self.pending[0], 'view', future.result() if future is not None else None)
            self.pending.popleft()
            self.futures.popleft()
            if time.monotonic() - started >= VIEW_UPDATE_SLICE:
                break
        return not self.pending


def set_debug_colors(active):
    lod_debug.set_enabled(bpy.data.node_groups.get(GROUP_NAME), active)
    lod_debug.set_view_shading(active)
    # Rebuild the viewport cache with the current quotas and original geometry.
    # Leave pending manual LOD settings untouched.
    cancel_view_jobs()
    _last_view.clear()


def update_viewports():
    if _rendering or bpy.app.is_job_running('RENDER'):
        return 0.25
    lod_trace.heartbeat(bpy.context.mode, len(_view_jobs))
    if bpy.context.mode != 'OBJECT':
        if _view_jobs:
            lod_trace.event("VIEW JOB CANCEL mode=%s", bpy.context.mode)
        cancel_view_jobs()
        _last_view.clear()
        _view_motion.clear()
        return 0.25
    now = time.monotonic()
    moving = False
    for scene in bpy.data.scenes:
        if not enabled(scene):
            continue
        eye, layer, space, pixel_size = viewport_context(scene)
        if eye is None:
            continue
        # Detect orbit, pan, zoom and changes to the camera frame, even when
        # the camera position stays constant. Keep the existing cache during motion.
        motion_projection = np.asarray(space.region_3d.perspective_matrix, dtype=np.float64)
        view = (tuple(round(v, 4) for v in eye),
                tuple(np.round(motion_projection.ravel(), 5)), pixel_size)
        key = scene.as_pointer()
        motion = _view_motion.get(key)
        if motion is None or motion[0] != view:
            _view_motion[key] = (view, now)
            cancel_view_job(key)
            moving = True
            continue
        if now - motion[1] < VIEW_IDLE:
            moving = True
            continue
        entries = list(cloud_entries(scene))
        if not entries:
            cancel_view_job(key)
            continue
        if scene.laz_lod_auto:
            adapt_speed()
        signature = tuple((obj.session_uid, obj.data.session_uid, helper.session_uid,
                           getattr(mod.properties.inputs, lod_proxy.socket_id(mod.node_group)).value.session_uid
                           if mod.node_group.nodes.get("LAZ_ViewportProxy") is not None
                           and getattr(mod.properties.inputs, lod_proxy.socket_id(mod.node_group)).value is not None else 0,
                           obj.visible_get(view_layer=layer, viewport=space), mod.show_viewport,
                           tuple(round(v, 3) for row in obj.matrix_world for v in row))
                          for obj, mod, helper in entries)
        state = (view, signature, _applied.get(key, 0), view_budget(scene))
        job = _view_jobs.get(key)
        if job is not None and job.state != state:
            cancel_view_job(key)
            job = None
        if job is None and _last_view.get(key) != state:
            _, changes = update(scene, 'view', eye, layer, space,
                                projection=viewport_projection(scene, space), defer=True, pixel_size=pixel_size)
            job = _view_jobs[key] = ViewJob(state, changes)
            _last_view.pop(key, None)
        if job is not None and job.step():
            _last_view[key] = state
            _view_jobs.pop(key, None)
    return 0.01 if _view_jobs else 0.05 if moving else 0.1


def timer():
    global _timer_failed
    try:
        interval = update_viewports()
        _timer_failed = False
        return interval
    except Exception:
        if not _timer_failed:
            logging.getLogger(__name__).exception('LAZ viewport LOD update failed')
        _timer_failed = True
        cancel_view_jobs()
        _last_view.clear()
        return 1.0


def rendering():
    return _rendering or bpy.app.is_job_running('RENDER')


def render_safe():
    # The asynchronous render operator locks the interface before starting its
    # worker. Background and synchronous renders have no concurrent UI graph.
    return (bpy.app.background or not bpy.app.is_job_running('RENDER')
            or bpy.context.window_manager.is_interface_locked)


def render_begin(scene):
    global _rendering, _render_frame
    _rendering = True
    _render_frame = None
    if not render_safe():
        lod_trace.event("RENDER LOD FROZEN frame=%d reason=interface unlocked", scene.frame_current)
        return False
    # render_pre runs before the render engine evaluates the output frame.
    # Wait for that graph; the camera and objects may still be animated.
    _render_frame = (scene.session_uid, scene.frame_current, float(scene.frame_subframe))
    lod_trace.event("RENDER BEGIN frame=%d subframe=%.4f", scene.frame_current, scene.frame_subframe)
    return True


def render_end(_scene):
    global _rendering, _render_frame
    _rendering = False
    _render_frame = None
    lod_trace.event("RENDER END")


def frame_changed(scene, depsgraph=None):
    global _render_frame
    if _render_frame is None or depsgraph is None or depsgraph.mode != 'RENDER':
        return
    if _render_frame != (scene.session_uid, scene.frame_current, float(scene.frame_subframe)):
        return
    # Consume the request before touching any data: Cycles evaluates shutter
    # subframes and may revisit the same output frame. The sampled topology
    # must stay stable for the whole exposure, including motion blur.
    _render_frame = None
    if not render_safe():
        return
    if not enabled(scene):
        return
    lod_trace.event("RENDER FRAME frame=%d", scene.frame_current)
    camera = scene.camera
    if camera:
        camera = camera.evaluated_get(depsgraph)
    update(scene, 'render', camera.matrix_world.translation if camera else None,
           depsgraph=depsgraph, projection=camera_projection(scene, camera, depsgraph))


def cancel_jobs(reason):
    lod_trace.event("CANCEL JOBS reason=%s pending=%d", reason, len(_view_jobs))
    cancel_view_jobs()
    _last_view.clear()
    _view_motion.clear()


def reset(keep_points=False):
    """Undo keeps the sorted points: they belong to source meshes, which do not change."""
    global _timer_failed
    lod_trace.event("RESET BEGIN")
    cancel_view_jobs()
    _cache.clear()
    _last_view.clear()
    _view_motion.clear()
    _drawn.clear()
    _frames.clear()
    if keep_points:
        lod_proxy.prune()
    else:
        lod_proxy.reset()
    _timer_failed = False
    render_end(None)
    lod_trace.event("RESET END")
