# SPDX-License-Identifier: GPL-3.0-or-later
"""Expose visible LAZ LOD samples to Blender's native Measure tool."""
import logging
import bpy
from bpy.app.handlers import persistent
from . import lod_trace

TOGGLE = 'LAZ_MeasureSnap'
HELPER_GROUP = 'LAZ_MeasureSnap_Helper_v1'
HELPER_COLLECTION = 'LAZ Measure Snap (internal)'
HELPER_TAG = 'laz_measure_source'
SOURCE_SOCKET = 'LAZ cloud'
ACTIVE_SOCKET = 'Enable snap points'
LOD_GROUP = 'LAZ_Points_LOD_v3'
_owner = object()
_running = False
_suspended = False
_resume_after_save = False


def ensure_nodes(group):
    """Remove the old mesh branch from the displayed cloud's node group."""
    if group.library or group.nodes.get(TOGGLE) is None:
        return
    output = next((node for node in group.nodes
                   if node.bl_idname == 'NodeGroupOutput' and node.is_active_output), None)
    if output is None:
        return
    switch = next((node for node in group.nodes
                   if node.bl_idname == 'GeometryNodeSwitch'
                   and node.label == 'Expose snap vertices only during measurement'), None)
    if switch is None:
        return
    original = switch.inputs['False'].links[0].from_socket if switch.inputs['False'].is_linked else None
    if original is not None:
        for link in list(output.inputs['Geometry'].links):
            group.links.remove(link)
        group.links.new(original, output.inputs['Geometry'])
    candidates = [switch]
    for node in group.nodes:
        if node.name == TOGGLE or node.label == 'Measurement vertices from visible LAZ samples':
            candidates.append(node)
        elif node.bl_idname == 'GeometryNodeJoinGeometry' and node.location.y < -100:
            candidates.append(node)
    for node in candidates:
        if node.name in group.nodes:
            group.nodes.remove(node)


def helper_group():
    group = bpy.data.node_groups.get(HELPER_GROUP)
    if group is not None:
        return group
    group = bpy.data.node_groups.new(HELPER_GROUP, 'GeometryNodeTree')
    group.interface.new_socket(name=SOURCE_SOCKET, in_out='INPUT', socket_type='NodeSocketObject')
    group.interface.new_socket(name=ACTIVE_SOCKET, in_out='INPUT', socket_type='NodeSocketBool')
    group.interface.new_socket(name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nodes, links = group.nodes, group.links
    inp = nodes.new('NodeGroupInput')
    inp.location = (-500, 60)
    info = nodes.new('GeometryNodeObjectInfo')
    info.location = (-260, 100)
    info.transform_space = 'ORIGINAL'
    info.inputs['As Instance'].default_value = False
    links.new(inp.outputs[SOURCE_SOCKET], info.inputs['Object'])
    verts = nodes.new('GeometryNodePointsToVertices')
    verts.location = (-20, 100)
    links.new(info.outputs['Geometry'], verts.inputs['Points'])
    switch = nodes.new('GeometryNodeSwitch')
    switch.input_type = 'GEOMETRY'
    switch.location = (220, 100)
    links.new(inp.outputs[ACTIVE_SOCKET], switch.inputs['Switch'])
    links.new(verts.outputs['Mesh'], switch.inputs['True'])
    out = nodes.new('NodeGroupOutput')
    out.location = (460, 100)
    links.new(switch.outputs['Output'], out.inputs['Geometry'])
    return group


def input_id(group, name):
    return next(item.identifier for item in group.interface.items_tree
                if item.item_type == 'SOCKET' and item.in_out == 'INPUT' and item.name == name)


def set_input(modifier, name, value):
    identifier = input_id(modifier.node_group, name)
    getattr(modifier.properties.inputs, identifier).value = value


def collection_for(scene):
    for collection in scene.collection.children:
        if collection.get('laz_measure_helpers'):
            return collection
    collection = bpy.data.collections.new(HELPER_COLLECTION)
    collection['laz_measure_helpers'] = True
    collection.hide_render = True
    scene.collection.children.link(collection)
    return collection


def source_modifier(obj, group):
    return next((mod for mod in obj.modifiers
                 if mod.type == 'NODES' and mod.node_group == group), None)


def create_helper(source, scene):
    mesh = bpy.data.meshes.new(source.name + ' measure snap base')
    helper = bpy.data.objects.new(source.name + ' measure snap', mesh)
    try:
        collection_for(scene).objects.link(helper)
        helper[HELPER_TAG] = source
        helper.display_type = 'WIRE'
        helper.hide_render = True
        helper.hide_select = True
        helper.matrix_world = source.matrix_world.copy()
        modifier = helper.modifiers.new('LAZ Measure snap vertices', 'NODES')
        modifier.node_group = helper_group()
        set_input(modifier, SOURCE_SOCKET, source)
        set_input(modifier, ACTIVE_SOCKET, True)
        helper.update_tag()
    except Exception:
        remove_helper(helper)
        raise
    return helper


def remove_helper(helper):
    data = helper.data
    bpy.data.objects.remove(helper, do_unlink=True)
    if data and data.users == 0:
        bpy.data.meshes.remove(data)


def remove_helpers():
    for helper in list(bpy.data.objects):
        if HELPER_TAG in helper:
            remove_helper(helper)
    for collection in list(bpy.data.collections):
        if collection.get('laz_measure_helpers') and not collection.objects and not collection.children:
            bpy.data.collections.remove(collection)
    group_data = bpy.data.node_groups.get(HELPER_GROUP)
    if group_data is not None and group_data.users == 0:
        bpy.data.node_groups.remove(group_data)


def measurement_windows():
    if bpy.app.background or bpy.context.window_manager is None:
        return []
    windows = []
    for window in bpy.context.window_manager.windows:
        if window.screen is None or not any(area.type == 'VIEW_3D' for area in window.screen.areas):
            continue
        with bpy.context.temp_override(window=window):
            tool = window.workspace.tools.from_space_view3d_mode(bpy.context.mode, create=False)
        if tool is not None and tool.idname == 'builtin.measure':
            windows.append(window)
    return windows


def active_tool():
    return bool(measurement_windows())


def update_helpers(windows):
    """Called exclusively while a native Measure tool is selected."""
    group = bpy.data.node_groups.get(LOD_GROUP)
    active_sources = {}
    if group is not None:
        for window in windows:
            for source in window.scene.objects:
                modifier = source_modifier(source, group)
                if (modifier is not None and modifier.show_viewport
                        and source.visible_get(view_layer=window.view_layer)):
                    active_sources.setdefault(source, set()).add(window.scene)
    helpers = {}
    for helper in list(bpy.data.objects):
        if HELPER_TAG not in helper:
            continue
        source = helper.get(HELPER_TAG)
        if source not in active_sources or source in helpers:
            remove_helper(helper)
            continue
        helpers[source] = helper
    created = 0
    collections = {}
    for source, scenes in active_sources.items():
        helper = helpers.get(source)
        if helper is None:
            helper = create_helper(source, next(iter(scenes)))
            created += 1
        if helper.matrix_world != source.matrix_world:
            helper.matrix_world = source.matrix_world.copy()
        required_collections = set()
        for scene in scenes:
            collection = collections.get(scene)
            if collection is None:
                collection = collections[scene] = collection_for(scene)
            if collection not in helper.users_collection:
                collection.objects.link(helper)
            required_collections.add(collection)
        for collection in list(helper.users_collection):
            if collection.get('laz_measure_helpers') and collection not in required_collections:
                collection.objects.unlink(helper)
    if created:
        lod_trace.event('MEASURE SNAP ON clouds=%d', created)


def stop_active():
    global _running
    if _running:
        _running = False
        remove_helpers()
        lod_trace.event('MEASURE SNAP OFF')


def active_tick():
    # This timer does not exist when Measure is inactive. The LOD timer never
    # calls it. Geometry Nodes tracks the cached points automatically.
    if not _running or _suspended:
        return None
    try:
        windows = measurement_windows()
        if not windows:
            stop_active()
            return None
        if not bpy.app.is_job_running('RENDER'):
            update_helpers(windows)
    except Exception:
        logging.getLogger(__name__).exception('LAZ Measure update failed')
        stop_active()
        return None
    return 0.15


def check_tool():
    global _running
    if _suspended:
        return None
    windows = measurement_windows()
    if windows:
        if not _running:
            _running = True
            try:
                if not bpy.app.is_job_running('RENDER'):
                    update_helpers(windows)
            except Exception:
                logging.getLogger(__name__).exception('LAZ Measure activation failed')
                stop_active()
                return None
        if not bpy.app.timers.is_registered(active_tick):
            bpy.app.timers.register(active_tick, first_interval=0.15)
    else:
        stop_active()
        if bpy.app.timers.is_registered(active_tick):
            bpy.app.timers.unregister(active_tick)
    return None


def tool_changed():
    # The message bus calls this on tool/workspace changes, never on orbit,
    # zoom or LOD updates. Coalesce notices into a single main-thread action.
    if not _suspended and not bpy.app.timers.is_registered(check_tool):
        bpy.app.timers.register(check_tool, first_interval=0.0)


def subscribe():
    bpy.msgbus.clear_by_owner(_owner)
    if not bpy.app.background:
        for key in ((bpy.types.WorkSpace, 'tools'), (bpy.types.Window, 'workspace'),
                    (bpy.types.Window, 'screen'), (bpy.types.Window, 'scene'),
                    (bpy.types.Object, 'mode')):
            bpy.msgbus.subscribe_rna(key=key, owner=_owner, args=(), notify=tool_changed)


def cancel_timers():
    for callback in (check_tool, active_tick, initialize):
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)


def initialize():
    global _suspended, _running
    _suspended = False
    _running = False
    # Migrate files saved by the earlier Measure implementation. The LOD
    # collection has no reason to become visible in the new implementation.
    if bpy.data.node_groups.get(HELPER_GROUP) is not None:
        remove_helpers()
    for collection in bpy.data.collections:
        if collection.get('laz_lod_helpers') and not collection.hide_viewport:
            collection.hide_viewport = True
    subscribe()
    tool_changed()
    return None


@persistent
def before_load(_filepath):
    global _suspended, _running
    _suspended = True
    _running = False
    bpy.msgbus.clear_by_owner(_owner)
    cancel_timers()


@persistent
def after_load(_filepath):
    if not bpy.app.timers.is_registered(initialize):
        bpy.app.timers.register(initialize, first_interval=0.0)


@persistent
def after_undo(_scene):
    global _running
    # Undo can restore transient objects from an older state. Recreate only
    # if Measure is still selected; discard references to the undone state.
    if _running or bpy.data.node_groups.get(HELPER_GROUP) is not None:
        cancel_timers()
        _running = False
        remove_helpers()
    tool_changed()


@persistent
def before_save(_filepath):
    global _suspended, _resume_after_save
    _resume_after_save = _running
    if _running:
        _suspended = True
        cancel_timers()
        stop_active()


@persistent
def after_save(_filepath):
    global _suspended, _resume_after_save
    if _resume_after_save:
        _suspended = False
        _resume_after_save = False
        tool_changed()


def handler_pairs():
    handlers = bpy.app.handlers
    pairs = [(handlers.load_pre, before_load), (handlers.load_post, after_load),
             (handlers.undo_post, after_undo), (handlers.redo_post, after_undo),
             (handlers.save_pre, before_save), (handlers.save_post, after_save)]
    if hasattr(handlers, 'save_post_fail'):
        pairs.append((handlers.save_post_fail, after_save))
    if hasattr(handlers, 'load_post_fail'):
        pairs.append((handlers.load_post_fail, after_load))
    return pairs


def register():
    for handlers, callback in handler_pairs():
        handlers.append(callback)
    bpy.app.timers.register(initialize, first_interval=0.0)


def shutdown():
    global _suspended
    _suspended = True
    bpy.msgbus.clear_by_owner(_owner)
    cancel_timers()
    stop_active()
    for handlers, callback in handler_pairs():
        if callback in handlers:
            handlers.remove(callback)
