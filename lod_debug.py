# SPDX-License-Identifier: GPL-3.0-or-later
"""Developer visualization of the actual fraction of samples retained by LOD."""
import bpy
import numpy as np

RENDER_SWITCH = 'LAZ_DebugRenderColors'
MATERIAL_SWITCH = 'LAZ_DebugMaterial'
MAX_LEVEL = 6.0  # 1/64 of the original density is the red endpoint.
_view_shading = {}


def enabled():
    wm = getattr(bpy.context, 'window_manager', None)
    return bool(getattr(wm, 'laz_lod_debug', False))


def colors(counts, quotas):
    """Linear RGBA per cell. Green=100%, yellow=12.5%, red=1.56% or less."""
    loss = np.clip(np.log2(np.maximum(counts, 1) / np.maximum(quotas, 1)) / MAX_LEVEL, 0, 1)
    rgba = np.ones((len(counts), 4), dtype=np.float32)
    rgba[:, 0] = np.minimum(1, 2 * loss)
    rgba[:, 1] = np.minimum(1, 2 * (1 - loss))
    rgba[:, 2] = 0
    return rgba


def material():
    mat = bpy.data.materials.get('LAZ_LOD_Debug')
    if mat is not None:
        return mat
    mat = bpy.data.materials.new('LAZ_LOD_Debug')
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()
    attr = nodes.new('ShaderNodeAttribute')
    attr.attribute_name = 'Col'
    attr.location = (-400, 0)
    emission = nodes.new('ShaderNodeEmission')
    output = nodes.new('ShaderNodeOutputMaterial')
    output.location = (220, 0)
    links.new(attr.outputs['Color'], emission.inputs['Color'])
    links.new(emission.outputs['Emission'], output.inputs['Surface'])
    return mat


def ensure_nodes(group):
    """Add debug-only render color and material branches on demand."""
    if group.library or group.nodes.get(RENDER_SWITCH) is not None:
        return
    nodes, links = group.nodes, group.links
    viewport = next(n for n in nodes if n.label == 'Viewport cache / render LOD')
    render_geometry = viewport.inputs['False'].links[0].from_socket
    compare = next(n for n in nodes if n.bl_idname == 'FunctionNodeCompare'
                   and n.operation == 'LESS_THAN' and n.data_type == 'INT')
    quota = compare.inputs['B'].links[0].from_socket
    render_sample = quota.node.inputs['False'].links[0].from_node

    count_attr = nodes.new('GeometryNodeInputNamedAttribute')
    count_attr.data_type = 'INT'
    count_attr.inputs['Name'].default_value = 'laz_lod_count'
    count_attr.location = (-900, -1740)
    count = nodes.new('GeometryNodeSampleIndex')
    count.data_type = 'INT'
    count.domain = 'POINT'
    count.location = (-650, -1740)
    links.new(render_sample.inputs['Geometry'].links[0].from_socket, count.inputs['Geometry'])
    links.new(render_sample.inputs['Index'].links[0].from_socket, count.inputs['Index'])
    links.new(count_attr.outputs['Attribute'], count.inputs['Value'])

    safe_quota = nodes.new('ShaderNodeMath')
    safe_quota.operation = 'MAXIMUM'
    safe_quota.inputs[1].default_value = 1.0
    safe_quota.location = (-420, -1740)
    links.new(quota, safe_quota.inputs[0])
    ratio = nodes.new('ShaderNodeMath')
    ratio.operation = 'DIVIDE'
    ratio.location = (-200, -1740)
    links.new(count.outputs['Value'], ratio.inputs[0])
    links.new(safe_quota.outputs[0], ratio.inputs[1])
    logarithm = nodes.new('ShaderNodeMath')
    logarithm.operation = 'LOGARITHM'
    logarithm.inputs[1].default_value = 2.0
    logarithm.location = (20, -1740)
    links.new(ratio.outputs[0], logarithm.inputs[0])
    level = nodes.new('ShaderNodeMath')
    level.operation = 'DIVIDE'
    level.inputs[1].default_value = MAX_LEVEL
    level.use_clamp = True
    level.location = (220, -1740)
    links.new(logarithm.outputs[0], level.inputs[0])
    ramp = nodes.new('ShaderNodeValToRGB')
    ramp.location = (420, -1740)
    ramp.color_ramp.interpolation = 'LINEAR'
    ramp.color_ramp.elements[0].color = (0, 1, 0, 1)
    ramp.color_ramp.elements[1].color = (1, 0, 0, 1)
    ramp.color_ramp.elements.new(0.5).color = (1, 1, 0, 1)
    links.new(level.outputs[0], ramp.inputs['Fac'])
    store = nodes.new('GeometryNodeStoreNamedAttribute')
    store.data_type = 'FLOAT_COLOR'
    store.domain = 'POINT'
    store.inputs['Name'].default_value = 'Col'
    store.location = (720, -1500)
    links.new(render_geometry, store.inputs['Geometry'])
    links.new(ramp.outputs['Color'], store.inputs['Value'])
    render_switch = nodes.new('GeometryNodeSwitch')
    render_switch.name = RENDER_SWITCH
    render_switch.label = 'Developer LOD colors (render)'
    render_switch.input_type = 'GEOMETRY'
    render_switch.location = (950, -1500)
    links.new(render_geometry, render_switch.inputs['False'])
    links.new(store.outputs['Geometry'], render_switch.inputs['True'])
    links.new(render_switch.outputs[0], viewport.inputs['False'])

    setmat = next(n for n in nodes if n.bl_idname == 'GeometryNodeSetMaterial')
    original_mat = setmat.inputs['Material'].links[0].from_socket
    material_switch = nodes.new('GeometryNodeSwitch')
    material_switch.name = MATERIAL_SWITCH
    material_switch.label = 'Developer LOD material'
    material_switch.input_type = 'MATERIAL'
    material_switch.location = (100, -730)
    material_switch.inputs['True'].default_value = material()
    links.new(original_mat, material_switch.inputs['False'])
    links.new(material_switch.outputs[0], setmat.inputs['Material'])


def set_enabled(group, active):
    if group is None or group.library:
        return
    if active:
        ensure_nodes(group)
    for name in (RENDER_SWITCH, MATERIAL_SWITCH):
        node = group.nodes.get(name)
        if node is not None and node.inputs['Switch'].default_value != active:
            node.inputs['Switch'].default_value = active


def set_view_shading(active):
    # Workbench does not display per-point colors on Blender point clouds.
    # Use Material Preview while debugging and restore the previous shading.
    if active:
        if bpy.app.background:
            return
        # Also cover inactive View3D spaces, e.g. when the user has switched
        # that editor to the Python Console to enable debug colors.
        for screen in bpy.data.screens:
            for area in screen.areas:
                for space in area.spaces:
                    if space.type != 'VIEW_3D':
                        continue
                    if space.shading.type in {'SOLID', 'WIREFRAME'}:
                        if space.as_pointer() not in _view_shading:
                            _view_shading[space.as_pointer()] = (space, space.shading.type)
                        space.shading.type = 'MATERIAL'
                        area.tag_redraw()
    else:
        for space, previous in _view_shading.values():
            try:
                if space.shading.type == 'MATERIAL':
                    space.shading.type = previous
            except ReferenceError:
                pass
        _view_shading.clear()
