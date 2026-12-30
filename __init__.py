# SPDX-License-Identifier: GPL-3.0-or-later
# Authors: Tobiasz Chwalibóg, Marcin Ciulkin — Ctrl+Space Architecture

import bpy
import sys
import platform
import os
import gc
import time
import traceback
import tempfile
import shutil
import logging
import sqlite3
from datetime import datetime
from uuid import uuid4
from pathlib import Path
from bpy.app.handlers import persistent
import bpy.utils.previews
from .branding import (
    ABOUT_NAME, AUTHORS, DISPLAY_NAME, ISSUES_URL, RELEASE, RELEASES_URL,
    SOCIAL_LINKS, SUPPORT_URL, UPDATE_FEED_URL,
)
from .diagnostics import ImportFailure, SessionDiagnostics
from .support_prompt import is_support_milestone, record_successful_import
from .translations import TRANSLATIONS, polish_locale
from . import update_ui, geoportal_ui, lod
from bpy.types import Operator, Panel, OperatorFileListElement
from bpy.props import IntProperty, FloatProperty, BoolProperty, StringProperty, CollectionProperty, EnumProperty
from bpy_extras.io_utils import ImportHelper

ROOT = Path(__file__).resolve().parent
USER_DIR = Path(bpy.utils.extension_path_user(__package__))
LOG_DIR = USER_DIR / 'logs'
SESSION_ID = datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '_' + uuid4().hex[:6]
LOG_FILE = LOG_DIR / ('laz_importer_' + SESSION_ID + '.log')
ORIGIN_KEYS = ('laz_global_origin_x', 'laz_global_origin_y', 'laz_global_origin_z')
CLASSES = {
    0: "Created, never classified",
    1: "Unclassified",
    2: "Ground",
    3: "Low vegetation",
    4: "Medium vegetation",
    5: "High vegetation",
    6: "Building",
    7: "Low noise",
    8: "Reserved (8)",
    9: "Water",
    10: "Rail",
    11: "Road surface",
    12: "Reserved (12)",
    13: "Wire – guard",
    14: "Wire – conductor",
    15: "Transmission tower",
    16: "Wire connector",
    17: "Bridge deck",
    18: "High noise",
    19: "Overhead structure",
    20: "Ignored ground",
    21: "Snow",
}

_logger = logging.getLogger(__name__)
_last_import_failure = None
_support_prompt_count = None
_diagnostics = SessionDiagnostics(LOG_DIR / f'laz_report_{SESSION_ID}.txt')

def class_label(cid):
    translate = bpy.app.translations.pgettext_iface
    name = CLASSES.get(cid)
    return translate(name) if name is not None else translate('Class %d') % cid


def log(msg, *args):
    try:
        if not _logger.handlers:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            _logger.setLevel(logging.INFO)
            handler = logging.FileHandler(str(LOG_FILE), mode='a', encoding='utf-8')
            handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
            _logger.addHandler(handler)
        _logger.info(msg, *args)
        for h in _logger.handlers:
            h.flush()
    except Exception as exc:
        print('[LAZ LOG]', msg, args, str(exc))

def diagnostic_environment():
    return (
        f"- Extension: {RELEASE}\n"
        f"- Blender: {bpy.app.version_string}\n"
        f"- System: {platform.system()} {platform.release()} ({platform.machine()})"
    )


def save_diagnostic_report():
    try:
        _diagnostics.save(diagnostic_environment())
    except OSError as exc:
        log('Could not write diagnostic report: %s', exc)


def prepare_error_report(operation, exc):
    _diagnostics.failure(operation, exc)
    save_diagnostic_report()


def deps():
    import numpy as np
    import laspy
    import lazrs  # Backend LAZ dostarczany razem z rozszerzeniem.
    return np, laspy


def available_memory():
    try:
        if os.name == 'nt':
            import ctypes
            from ctypes import wintypes
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [('dwLength', wintypes.DWORD), ('dwMemoryLoad', wintypes.DWORD),
                            ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                            ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                            ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                            ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            status = MEMORYSTATUSEX()
            status.dwLength = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullAvailPhys)
        elif sys.platform.startswith('linux'):
            with open('/proc/meminfo', encoding='ascii') as f:
                for line in f:
                    if line.startswith('MemAvailable:'):
                        return int(line.split()[1]) * 1024
    except Exception as exc:
        log('Unable to read available memory: %s', exc)
    return None

def material():
    mat = bpy.data.materials.get('LAZ_Col') or bpy.data.materials.new('LAZ_Col')
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    # Nie kasuj sieci przy kazdym nowym pliku: wszystkie obiekty dziela ten material.
    attr = nodes.get('LAZ_Attribute')
    if attr is None:
        nodes.clear()
        attr = nodes.new('ShaderNodeAttribute')
        attr.name = 'LAZ_Attribute'
        attr.attribute_name = 'Col'
        attr.location = (-500, 0)
        hue = nodes.new('ShaderNodeHueSaturation'); hue.name = 'LAZ_HueSat'; hue.location = (-270, 0)
        bright = nodes.new('ShaderNodeBrightContrast'); bright.name = 'LAZ_BrightContrast'; bright.location = (-30, 0)
        emission = nodes.new('ShaderNodeEmission'); emission.location = (190, 0)
        out = nodes.new('ShaderNodeOutputMaterial'); out.location = (400, 0)
        links = mat.node_tree.links
        links.new(attr.outputs['Color'], hue.inputs['Color'])
        links.new(hue.outputs['Color'], bright.inputs['Color'])
        links.new(bright.outputs['Color'], emission.inputs['Color'])
        links.new(emission.outputs['Emission'], out.inputs['Surface'])
    return mat


def ensure_point_lighting(ng, mat):
    nodes, links = ng.nodes, ng.links
    if nodes.get('LAZ_LightMode') is not None:
        return
    setmat = next((node for node in nodes if node.bl_idname == 'GeometryNodeSetMaterial'), None)
    if setmat is None or ng.library:
        return

    lit = mat.copy()
    lit.name = 'LAZ_Col_Oswietlenie'
    shader = lit.node_tree.nodes
    output = next(node for node in shader if node.bl_idname == 'ShaderNodeOutputMaterial'
                  and node.is_active_output)
    diffuse = shader.new('ShaderNodeBsdfDiffuse')
    diffuse.location = (190, 0)
    lit.node_tree.links.new(shader['LAZ_BrightContrast'].outputs['Color'], diffuse.inputs['Color'])
    lit.node_tree.links.new(diffuse.outputs['BSDF'], output.inputs['Surface'])
    for node in list(shader):
        if node.bl_idname == 'ShaderNodeEmission':
            shader.remove(node)

    viewport = nodes.new('GeometryNodeIsViewport')
    viewport.location = (-450, -470)
    mode = nodes.new('GeometryNodeSwitch')
    mode.input_type = 'BOOLEAN'
    mode.name = 'LAZ_LightMode'
    mode.label = 'Viewport / render'
    mode.location = (-240, -470)
    choice = nodes.new('GeometryNodeSwitch')
    choice.input_type = 'MATERIAL'
    choice.location = (-20, -470)
    choice.inputs['False'].default_value = mat
    choice.inputs['True'].default_value = lit
    links.new(viewport.outputs[0], mode.inputs['Switch'])
    links.new(mode.outputs[0], choice.inputs['Switch'])
    links.new(choice.outputs[0], setmat.inputs['Material'])


def point_nodes(mat, diameter=None):
    ng = bpy.data.node_groups.get(lod.GROUP_NAME)
    if ng is not None:
        lod.lod_proxy.ensure_nodes(ng)
        lod.measure_snap.ensure_nodes(ng)
        lod.lod_debug.set_enabled(ng, lod.lod_debug.enabled())
        return ng
    ng = bpy.data.node_groups.new(lod.GROUP_NAME, 'GeometryNodeTree')
    ng.interface.new_socket(name='Geometry', in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name=lod.HELPER_SOCKET, in_out='INPUT', socket_type='NodeSocketObject')
    ng.interface.new_socket(name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    nodes, links = ng.nodes, ng.links
    inp = nodes.new('NodeGroupInput'); inp.location = (-1120, 0)
    mesh_pts = nodes.new('GeometryNodeMeshToPoints'); mesh_pts.mode = 'VERTICES'
    mesh_pts.name = 'LAZ_MeshToPoints'; mesh_pts.location = (70, 0)
    setmat = nodes.new('GeometryNodeSetMaterial'); setmat.location = (300, 0)
    setmat.inputs['Material'].default_value = mat
    out = nodes.new('NodeGroupOutput'); out.location = (520, 0)
    links.new(inp.outputs['Geometry'], mesh_pts.inputs['Mesh'])
    links.new(mesh_pts.outputs['Points'], setmat.inputs['Geometry'])
    links.new(setmat.outputs['Geometry'], out.inputs['Geometry'])
    lod.add_selection(ng, inp, mesh_pts)
    lod.lod_proxy.ensure_nodes(ng)
    ensure_point_lighting(ng, mat)
    lod.measure_snap.ensure_nodes(ng)
    lod.lod_debug.set_enabled(ng, lod.lod_debug.enabled())
    old = bpy.data.node_groups.get('LAZ_Points_GLOBAL_v16')
    if old and old.nodes.get('LAZ_LightMode'):
        for mode in ('True', 'False'):
            ng.nodes['LAZ_LightMode'].inputs[mode].default_value = old.nodes['LAZ_LightMode'].inputs[mode].default_value
    return ng


def apply_global_controls(scene):
    # Upgrade legacy imported meshes without replacing their vertices or colors.
    common_ng = None
    for obj in list(scene.objects):
        if obj.type != 'MESH' or 'source_laz' not in obj or 'classification' not in obj:
            continue
        if obj.library or obj.data.library:
            continue
        if common_ng is None:
            common_ng = point_nodes(material())
        for mod in obj.modifiers:
            if mod.type == 'NODES' and (mod.node_group is None or mod.node_group.name.startswith('LAZ_Points_')):
                if mod.node_group != common_ng:
                    mod.node_group = common_ng
                lod.ensure_cells(scene, obj, mod)
                break
        cid = int(obj.get('classification', -1))
        for col in obj.users_collection:
            if col.get('laz_class_id', None) is None and col.name.startswith('%03d_' % cid):
                col['laz_class_id'] = cid
    if common_ng is not None and not lod.rendering() and not scene.render.use_lock_interface:
        # Blender must lock the interface before starting its render worker.
        scene.render.use_lock_interface = True
    ng = bpy.data.node_groups.get(lod.GROUP_NAME)
    if ng is not None and not ng.library:
        ng.nodes['LAZ_BaseRadius'].inputs[0].default_value = scene.laz_point_diameter / 2.0
    mat = bpy.data.materials.get('LAZ_Col')
    materials = [mat]
    if ng is not None:
        mode = ng.nodes.get('LAZ_LightMode')
        if mode is not None and mode.outputs[0].links:
            choice = mode.outputs[0].links[0].to_node
            materials.append(choice.inputs['True'].default_value)
    for mat in materials:
        if mat is None or not mat.use_nodes:
            continue
        hue = mat.node_tree.nodes.get('LAZ_HueSat')
        bc = mat.node_tree.nodes.get('LAZ_BrightContrast')
        if hue is not None:
            hue.inputs['Saturation'].default_value = scene.laz_saturation
        if bc is not None:
            bc.inputs['Bright'].default_value = scene.laz_brightness
            bc.inputs['Contrast'].default_value = scene.laz_contrast
    for coll in bpy.data.collections:
        if 'laz_class_id' not in coll:
            continue
        cid = int(coll['laz_class_id'])
        prop = 'laz_class_%02d' % cid
        show = getattr(scene, prop, True) if cid <= 31 else scene.laz_show_other
        coll.hide_viewport = not show
        coll.hide_render = not show
    lod.refresh(scene)


# Odroczona aktualizacja uruchamiana w glownym watku Blendera.
# Nigdy nie dotykamy bpy.data z watku pomocniczego.
_LAZ_PENDING = {}  # scene.as_pointer(): (deadline, changes)
_LAZ_TIMER_INTERVAL = 0.12


def laz_update_timer():
    if lod.rendering():
        return 0.25
    try:
        now = time.monotonic()
        waiting = False
        for ptr, pending in list(_LAZ_PENDING.items()):
            deadline, revision = pending
            if now < deadline:
                waiting = True
                continue
            scene = next((s for s in bpy.data.scenes if s.as_pointer() == ptr), None)
            # Odraczaj przy recznym trybie i usun osierocone sceny.
            if scene is None or scene.laz_refresh_mode == 'MANUAL':
                _LAZ_PENDING.pop(ptr, None)
                continue
            # Usuń przed wykonaniem: kolejna zmiana z callbacku utworzy nowe zlecenie.
            _LAZ_PENDING.pop(ptr, None)
            try:
                apply_global_controls(scene)
                log('GLOBAL APPLY auto revision=%d scene=%s', revision, scene.name)
            except Exception as exc:
                prepare_error_report('Automatic refresh', exc)
                log('GLOBAL APPLY ERROR: %s\n%s', exc, traceback.format_exc())
        return _LAZ_TIMER_INTERVAL if waiting or _LAZ_PENDING else None
    except Exception as exc:
        prepare_error_report('Refresh timer', exc)
        log('TIMER ERROR %s\n%s', exc, traceback.format_exc())
        return None


def on_global_change(self, context):
    scene = self if isinstance(self, bpy.types.Scene) else (context.scene if context else None)
    if scene is None:
        return
    ptr = scene.as_pointer()
    revision = _LAZ_PENDING.get(ptr, (0, 0))[1] + 1
    if scene.laz_refresh_mode == 'MANUAL':
        _LAZ_PENDING.pop(ptr, None)
        # Jedynie ustaw flage, nie aktualizuj geometrii.
        scene['laz_pending_manual'] = True
        return
    _LAZ_PENDING[ptr] = (time.monotonic() + 0.4, revision)
    scene['laz_pending_manual'] = False
    if not bpy.app.timers.is_registered(laz_update_timer):
        bpy.app.timers.register(laz_update_timer, first_interval=_LAZ_TIMER_INTERVAL)


@persistent
def apply_pending_render_controls(scene):
    ptr = scene.as_pointer()
    if scene.laz_refresh_mode != 'MANUAL' and ptr in _LAZ_PENDING:
        apply_global_controls(scene)
        _LAZ_PENDING.pop(ptr, None)


def on_refresh_mode_change(self, context):
    # Samo przelaczenie trybu nie wykonuje kosztownej aktualizacji.
    _LAZ_PENDING.pop(self.as_pointer(), None)
    if self.laz_refresh_mode == 'MANUAL':
        self['laz_pending_manual'] = True
    elif self.get('laz_pending_manual', False):
        on_global_change(self, context)


class LAZ_OT_apply_controls(Operator):
    bl_idname = 'laz.apply_controls'
    bl_label = 'Apply LAZ settings'
    bl_description = 'Apply settings to all LAZ clouds once'

    def execute(self, context):
        scene = context.scene
        _LAZ_PENDING.pop(scene.as_pointer(), None)
        try:
            apply_global_controls(scene)
            scene['laz_pending_manual'] = False
            log('GLOBAL APPLY manual scene=%s', scene.name)
            self.report({'INFO'}, 'LAZ settings applied')
            return {'FINISHED'}
        except Exception as exc:
            prepare_error_report('Manual refresh', exc)
            log('GLOBAL APPLY manual ERROR %s\n%s', exc, traceback.format_exc())
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

def laz_parent_collection(scene):
    for child in scene.collection.children:
        if child.get('laz_imports_root'):
            return child
    parent = bpy.data.collections.new('LAZ')
    parent['laz_imports_root'] = True
    scene.collection.children.link(parent)
    return parent


def migrate_laz_collections():
    for scene in bpy.data.scenes:
        if scene.library:
            continue
        root = scene.collection
        legacy = [child for child in root.children if child.get('source_laz')]
        if not legacy:
            continue
        parent = laz_parent_collection(scene)
        for collection in legacy:
            if collection.name not in parent.children:
                parent.children.link(collection)
            root.children.unlink(collection)
        log('LAZ collections migrated: scene=%s count=%d', scene.name, len(legacy))


def upgrade_laz_data():
    migrate_laz_collections()
    for scene in bpy.data.scenes:
        if not scene.library:
            apply_global_controls(scene)


@persistent
def laz_before_load(_filepath):
    lod.cancel_jobs("load")
    lod.lod_debug.set_view_shading(False)


@persistent
def laz_before_undo(_scene):
    lod.cancel_jobs("undo/redo pre")


@persistent
def laz_after_undo(_scene):
    lod.reset(keep_points=True)
    lod.lod_debug.set_enabled(bpy.data.node_groups.get(lod.GROUP_NAME), lod.lod_debug.enabled())


@persistent
def laz_graph_post(scene, depsgraph):
    lod.lod_trace.graph_post(scene, depsgraph)


@persistent
def migrate_laz_on_load(_filepath):
    lod.reset()
    upgrade_laz_data()
    if lod.lod_debug.enabled():
        lod.lod_debug.set_view_shading(True)


@persistent
def laz_debug_before_save(_filepath):
    if lod.lod_debug.enabled():
        lod.lod_debug.set_view_shading(False)


@persistent
def laz_debug_after_save(_filepath):
    if lod.lod_debug.enabled():
        lod.lod_debug.set_view_shading(True)


@persistent
def laz_render_begin(scene):
    if lod.render_begin(scene):
        apply_pending_render_controls(scene)


@persistent
def laz_render_end(scene):
    lod.render_end(scene)


@persistent
def laz_render_frame(scene, depsgraph=None):
    lod.frame_changed(scene, depsgraph)


def clean_collection(coll):
    if not coll:
        return
    for obj in list(coll.all_objects):
        mesh = obj.data if obj.type == 'MESH' else None
        lod.remove_cells(obj)
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    for child in list(coll.children):
        bpy.data.collections.remove(child)
    bpy.data.collections.remove(coll)

def frame_imported_bounds(context, imported_bounds):
    """Kadruj tylko pliki z biezacego importu; bez enumerowania vertexow."""
    from mathutils import Vector
    from math import radians, tan
    mins = [min(b[0][i] for b in imported_bounds) for i in range(3)]
    maxs = [max(b[1][i] for b in imported_bounds) for i in range(3)]
    center = Vector(tuple((mins[i] + maxs[i]) * .5 for i in range(3)))
    dims = [maxs[i] - mins[i] for i in range(3)]
    radius = max(1.0, (sum(v*v for v in dims)**0.5) * 0.5)
    changed = 0
    # Dotyczy widoku w edytorze 3D, NIE przesuwa obiektu Camera sceny.
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            space = area.spaces.active
            rv3d = space.region_3d
            if rv3d is None:
                continue
            # Margines i uwzglednienie soczewki oraz proporcji okna.
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            aspect = (region.width / max(1, region.height)) if region else 1.0
            vfov_half = radians(39.6) * 0.5  # dla typowej soczewki 50 mm
            lens = max(1.0, float(space.lens))
            vfov_half = __import__('math').atan(18.0 / lens)
            if aspect < 1.0:
                vfov_half = __import__('math').atan(tan(vfov_half) * aspect)
            distance = max(2.0, radius * 1.3 / max(0.05, __import__('math').sin(vfov_half)))
            space.region_3d.view_perspective = 'PERSP'
            rv3d.view_location = center
            rv3d.view_distance = distance
            # clip_end musi miescic cala chmure rowniez przy dalszym obracaniu widoku.
            space.clip_end = max(1000.0, distance + 4.0 * radius)
            # Duzy stosunek clip_end/clip_start szkodzi precyzji depth buffer.
            space.clip_start = max(0.01, min(0.10, space.clip_end / 200000.0))
            area.tag_redraw()
            changed += 1
            log('FRAME area=%s center=%s diameter=%s distance=%.2f clip=%.3f..%.2f',
                area.as_pointer(), tuple(center), dims, distance, space.clip_start, space.clip_end)
    log('FRAME completed files=%d views=%d', len(imported_bounds), changed)


class LAZ_OT_import(Operator, ImportHelper):
    bl_idname = 'import_scene.laz_auto'
    bl_label = 'Geoportal Point Cloud'
    bl_description = 'Import Geoportal point clouds in LAS or LAZ format'
    bl_options = {'REGISTER'}  # UNDO przy milionach punktow zwieksza zuzycie RAM
    filename_ext = '.laz'
    files: CollectionProperty(type=OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    filter_glob: StringProperty(default='*.laz;*.las', options={'HIDDEN'})
    batch_size: IntProperty(name='Points per read batch', default=250000, min=10000, max=2000000,
                            description='Read batches do not create extra objects')
    diameter: FloatProperty(name='Point diameter [m]', default=0.2, min=0.001, max=2.0, precision=3)
    allow_duplicate: BoolProperty(name='Allow reimporting the same file', default=False)
    geoportal_crs: StringProperty(default='', options={'HIDDEN', 'SKIP_SAVE'})
    geoportal_height_crs: StringProperty(default='', options={'HIDDEN', 'SKIP_SAVE'})
    temp_folder: StringProperty(name='Cache folder (empty = system default)', default='', subtype='DIR_PATH')

    def execute(self, context):
        global _last_import_failure, _support_prompt_count
        _last_import_failure = None
        # ImportHelper: zaznaczenie wielu plikow jest w self.files.
        paths = ([Path(self.directory) / item.name for item in self.files]
                 if len(self.files) else [Path(self.filepath)])
        paths = [p.resolve() for p in paths if p.suffix.lower() in ('.las', '.laz')]
        if not paths:
            self.report({'ERROR'}, 'No LAS/LAZ files selected')
            return {'CANCELLED'}
        _diagnostics.record(f'Import started: {len(paths)} file(s), read batch size {self.batch_size}')
        save_diagnostic_report()
        log('=== START BATCH %s files=%d names=%s ===', RELEASE, len(paths), [str(p) for p in paths])
        success, errors, imported = 0, [], []
        for ix, path in enumerate(paths, 1):
            log('FILE START %d/%d %s RAM=%s', ix, len(paths), path, available_memory())
            result = self._import_one(context, path)
            if result:
                success += 1
                imported.append(result)
            else:
                errors.append(path.name)
            log('FILE END %d/%d %s RAM=%s', ix, len(paths), path, available_memory())
        try:
            apply_global_controls(context.scene)
        except Exception as exc:
            prepare_error_report('Apply settings after import', exc)
            log('Global UI apply failure: %s\n%s', exc, traceback.format_exc())
        if imported:
            try:
                frame_imported_bounds(context, imported)
            except Exception as exc:
                prepare_error_report('Frame imported cloud', exc)
                log('FRAMING ERROR %s\n%s', exc, traceback.format_exc())
        log('=== END BATCH success=%d error=%d ===', success, len(errors))
        _diagnostics.record(f'Import finished: {success} of {len(paths)} file(s) imported')
        save_diagnostic_report()
        if errors:
            _last_import_failure = (success, len(paths))
            self.report({'WARNING'}, bpy.app.translations.pgettext_rpt('LAZ: imported %d/%d; failed: %s. Log: %s') % (
                success, len(paths), ', '.join(errors[:3]), LOG_FILE.name))
        else:
            self.report({'INFO'}, bpy.app.translations.pgettext_rpt('Imported %d file(s) and framed the result in the 3D view') % success)
        if success and SUPPORT_URL and not bpy.app.background and context.window:
            try:
                import_count = record_successful_import(USER_DIR / 'support.sqlite3')
                if is_support_milestone(import_count):
                    _support_prompt_count = import_count
                    if not bpy.app.timers.is_registered(show_support_prompt):
                        bpy.app.timers.register(show_support_prompt, first_interval=0.2)
            except (OSError, sqlite3.Error) as exc:
                log('Could not save the support prompt counter: %s', exc)
        return {'FINISHED'} if success else {'CANCELLED'}

    def _import_one(self, context, path):
        path = Path(path).resolve()
        coll = None
        tempdir = None
        total = 0
        started = time.perf_counter()
        log('=== START import %s === file=%s blender=%s batch=%d', RELEASE, path, bpy.app.version_string, self.batch_size)
        try:
            if not path.is_file():
                raise FileNotFoundError(str(path))
            scene = context.scene
            if not self.allow_duplicate:
                for existing in scene.collection.children_recursive:
                    if str(existing.get('source_laz', '')) == str(path):
                        raise ImportFailure('already imported', 'This file is already in the scene. Remove it or allow reimporting.')
            np, laspy = deps()
            with laspy.open(str(path)) as reader:
                header = reader.header
                point_count = int(header.point_count)
                if point_count <= 0:
                    raise ImportFailure('empty point cloud', 'The LAS/LAZ file contains no points')
                first = not all(k in scene for k in ORIGIN_KEYS)
                height_crs = self.geoportal_height_crs or 'PL-EVRF2007-NH'
                if self.geoportal_crs:
                    if height_crs not in {'PL-EVRF2007-NH','PL-KRON86-NH'}:
                        raise ImportFailure('unsupported vertical datum','Unsupported Geoportal vertical datum')
                    if not first:
                        scene_crs = scene.get('laz_geoportal_crs')
                        # Earlier beta releases only browsed EVRF2007 data.
                        scene_height = scene.get('laz_geoportal_height_crs','PL-EVRF2007-NH' if scene_crs else '')
                        if scene_crs != self.geoportal_crs or scene_height != height_crs:
                            raise ImportFailure('coordinate system mismatch','The scan and scene use different or unknown horizontal/vertical coordinate systems')
                if first:
                    origin = (float((header.mins[0] + header.maxs[0]) * 0.5),
                              float((header.mins[1] + header.maxs[1]) * 0.5),
                              float(header.mins[2]))
                else:
                    origin = tuple(float(scene[k]) for k in ORIGIN_KEYS)
                has_rgb = {'red','green','blue'}.issubset(set(header.point_format.dimension_names))
                log('HEADER points=%d bytes=%d origin=%s first=%s has_rgb=%s RAM=%s',
                    point_count, path.stat().st_size, origin, first, has_rgb, available_memory())

                # Przebieg 1: dokladne zliczenie klas i charakterystyki RGB.
                counts = {}
                max_rgb = 0
                rgb_div257 = True
                scanned = 0
                for chunk in reader.chunk_iterator(self.batch_size):
                    cls, count = np.unique(np.asarray(chunk.classification), return_counts=True)
                    for c, n in zip(cls, count):
                        counts[int(c)] = counts.get(int(c), 0) + int(n)
                    if has_rgb:
                        for channel in (chunk.red, chunk.green, chunk.blue):
                            a = np.asarray(channel)
                            if len(a):
                                max_rgb = max(max_rgb, int(a.max()))
                                rgb_div257 = rgb_div257 and bool(np.all((a % 257) == 0))
                    scanned += len(chunk)
                if scanned != point_count or sum(counts.values()) != point_count:
                    raise ImportFailure('point count mismatch', 'LAS/LAZ point and class counts do not match')
                # Dane RGB w 8 bitach lub 16 bitach o wartosciach x257 daja sie
                # przechowac w BYTE_COLOR bez utraty wartosci kanalow.
                byte_color = not has_rgb or max_rgb <= 255 or rgb_div257
                divisor = (255.0 if max_rgb <= 255 else 65535.0) if has_rgb else 1.0
                log('PASS1 classes=%s points=%d max_rgb=%d divisible_257=%s Col=%s elapsed=%.1fs',
                    counts, scanned, max_rgb, rgb_div257,
                    'BYTE_COLOR' if byte_color else 'FLOAT_COLOR', time.perf_counter()-started)
                needed_disk = point_count * (12 + 16)
                base_dir = Path(bpy.path.abspath(self.temp_folder)).expanduser() if self.temp_folder.strip() else Path(tempfile.gettempdir())
                base_dir.mkdir(parents=True, exist_ok=True)
                free_disk = shutil.disk_usage(base_dir).free
                log('CACHE dir=%s estimated_bytes=%d disk_free=%d', base_dir, needed_disk, free_disk)
                if free_disk < needed_disk * 1.2:
                    raise ImportFailure('insufficient cache space',
                                       'Not enough space on the cache drive. About %.1f GB required' % (needed_disk*1.2/1e9))
                tempdir = Path(tempfile.mkdtemp(prefix='blender_laz_', dir=str(base_dir)))
                # Cache jest plikiem mapowanym na dysku, a nie pelna tablica w RAM.
                arrays = {}
                for cid, n in sorted(counts.items()):
                    xyz = np.memmap(str(tempdir / ('class_%03d_xyz.bin' % cid)), mode='w+', dtype=np.float32, shape=(n,3))
                    rgba = np.memmap(str(tempdir / ('class_%03d_rgba.bin' % cid)), mode='w+', dtype=np.float32, shape=(n,4))
                    arrays[cid] = (xyz, rgba)
                offsets = {cid:0 for cid in counts}
                # Przebieg 2: wypelnienie docelowych, juz zaalokowanych tablic.
                with laspy.open(str(path)) as reader2:
                    for bi, chunk in enumerate(reader2.chunk_iterator(self.batch_size), 1):
                        cls = np.asarray(chunk.classification)
                        x, y, z = np.asarray(chunk.x), np.asarray(chunk.y), np.asarray(chunk.z)
                        if has_rgb:
                            r, g, b = np.asarray(chunk.red), np.asarray(chunk.green), np.asarray(chunk.blue)
                        for cid_raw in np.unique(cls):
                            cid = int(cid_raw)
                            idx = np.flatnonzero(cls == cid_raw)
                            n = len(idx)
                            a, c = arrays[cid]
                            start_pos, stop_pos = offsets[cid], offsets[cid] + n
                            a[start_pos:stop_pos,0] = x[idx] - origin[0]
                            a[start_pos:stop_pos,1] = y[idx] - origin[1]
                            a[start_pos:stop_pos,2] = z[idx] - origin[2]
                            c[start_pos:stop_pos,:] = 1.0
                            if has_rgb:
                                c[start_pos:stop_pos,0] = r[idx] / divisor
                                c[start_pos:stop_pos,1] = g[idx] / divisor
                                c[start_pos:stop_pos,2] = b[idx] / divisor
                            offsets[cid] = stop_pos
                        if bi % 10 == 0:
                            log('PASS2 batch=%d staged=%d/%d RAM=%s', bi, sum(offsets.values()), point_count, available_memory())
                        del chunk, cls, x, y, z
                        if has_rgb:
                            del r, g, b
                # Usun referencje do widokow tablic, wazne przy czyszczeniu mmap w Windows.
                try:
                    del a, c, idx
                except NameError:
                    pass
                if offsets != counts:
                    raise ImportFailure('cache count mismatch',
                                       'Cache counts do not match the class totals: %s != %s' % (offsets, counts))
                for xyz, rgba in arrays.values():
                    xyz.flush(); rgba.flush()
                log('PASS2 complete points=%d elapsed=%.1fs RAM=%s', sum(offsets.values()), time.perf_counter()-started, available_memory())

                # Jeden obiekt na klase. Nie tworzymy obiektow z kolejnych partii.
                coll = bpy.data.collections.new(path.stem + '_LAZ')
                coll['source_laz'] = str(path)
                coll['origin_x'], coll['origin_y'], coll['origin_z'] = origin
                mat = material()
                ng = point_nodes(mat)
                for cid, n in sorted(counts.items()):
                    cname = '%03d_%s' % (cid, class_label(cid).replace(' ', '_'))
                    cc = bpy.data.collections.new(cname)
                    cc['laz_class_id'] = int(cid)
                    coll.children.link(cc)
                    name = path.stem + '_' + cname
                    mesh = bpy.data.meshes.new(name)
                    mesh.vertices.add(n)
                    xyz, rgba = arrays[cid]
                    log('CREATE begin class=%d n=%d RAM=%s', cid, n, available_memory())
                    mesh.vertices.foreach_set('co', xyz.reshape(-1))
                    color_type = 'BYTE_COLOR' if byte_color else 'FLOAT_COLOR'
                    ca = mesh.color_attributes.new(name='Col', type=color_type, domain='POINT')
                    ca.data.foreach_set('color', rgba.reshape(-1))
                    mesh.color_attributes.active_color = ca
                    mesh.materials.append(mat)
                    mesh.update()
                    obj = bpy.data.objects.new(name, mesh)
                    cc.objects.link(obj)
                    obj['source_laz'] = str(path)
                    obj['classification'] = cid
                    obj['point_count'] = n
                    obj['geodetic_origin_x'] = origin[0]
                    obj['geodetic_origin_y'] = origin[1]
                    obj['geodetic_origin_z'] = origin[2]
                    mod = obj.modifiers.new('LAZ - punkty %.3fm' % self.diameter, 'NODES')
                    mod.node_group = ng
                    lod.ensure_cells(scene, obj, mod)
                    total += n
                    log('CREATE done class=%d n=%d total=%d RAM=%s elapsed=%.1fs',
                        cid, n, total, available_memory(), time.perf_counter()-started)
                    del xyz, rgba, mesh, ca, obj
                    gc.collect()
                if first:
                    for key, val in zip(ORIGIN_KEYS, origin):
                        scene[key] = val
                    scene['laz_global_crs'] = (self.geoportal_crs or 'PL-1992') + ' / ' + height_crs + ' (bez reprojekcji)'
                if self.geoportal_crs:
                    scene['laz_geoportal_crs'] = self.geoportal_crs
                    scene['laz_geoportal_height_crs'] = height_crs
                    coll['laz_geoportal_crs'] = self.geoportal_crs
                    coll['laz_geoportal_height_crs'] = height_crs
                coll['point_count'] = total
                for i, axis in enumerate(('x','y','z')):
                    coll['laz_min_' + axis] = float(header.mins[i] - origin[i])
                    coll['laz_max_' + axis] = float(header.maxs[i] - origin[i])
                coll['classification_summary'] = ', '.join('%d:%d' % v for v in sorted(counts.items()))
                laz_parent_collection(scene).children.link(coll)
                _diagnostics.record(f'Imported cloud: {total} points, {len(counts)} classes')
                log('SUCCESS total=%d classes=%d objects=%d seconds=%.1f RAM=%s',
                    total, len(counts), len(counts), time.perf_counter()-started, available_memory())
            return (tuple(float(header.mins[i] - origin[i]) for i in range(3)),
                    tuple(float(header.maxs[i] - origin[i]) for i in range(3)))
        except Exception as exc:
            prepare_error_report('Import file', exc)
            log('ERROR total=%d message=%s\n%s', total, exc, traceback.format_exc())
            try:
                clean_collection(coll)
            except Exception as cleanup_exc:
                log('ERROR cleanup=%s', cleanup_exc)
            return False
        finally:
            # Zwolnienie map pamieci przed usunieciem plikow tymczasowych.
            try:
                if 'arrays' in locals():
                    arrays.clear()
                gc.collect()
                if tempdir:
                    shutil.rmtree(tempdir, ignore_errors=False)
                    log('CACHE removed=%s', tempdir)
            except Exception as cleanup_exc:
                log('CACHE cleanup warning=%s folder=%s', cleanup_exc, tempdir)

class LAZ_OT_log(Operator):
    bl_idname = 'laz.open_logs'
    bl_label = 'Open log folder'
    def execute(self, context):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.path_open(filepath=str(LOG_DIR))
        return {'FINISHED'}

# Nowe, jednoznaczne bl_idname paneli: Blender nie odziedziczy starego
# stanu rozwijania/rysowania LAZ_PT_panel z v1.6/v1.7.

class LAZ_PT_main_v22(Panel):
    bl_label = DISPLAY_NAME
    bl_idname = 'LAZ_PT_main_v22'
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'LAZ'

    def draw(self, context):
        layout = self.layout
        if geoportal_ui.draw_panel(layout, context):
            return
        row = layout.row(align=True)
        row.operator(LAZ_OT_import.bl_idname, text='Import LAS / LAZ', icon='IMPORT')
        row.operator(LAZ_OT_log.bl_idname, text='', icon='TEXT')
        if _diagnostics.failure_seen:
            report_row = layout.row()
            report_row.operator_context = 'INVOKE_DEFAULT'
            report_row.operator('laz.report_issue', icon='URL')
        try:
            scene = context.scene
            display = layout.box()
            display.label(text='Point display and LOD', icon='SHADING_RENDERED')
            display.prop(scene, 'laz_lod_enabled', text='Level of detail (LOD)')
            if scene.laz_lod_enabled:
                display.prop(scene, 'laz_lod_budget', text='Point budget [M]', slider=True)
                display.prop(scene, 'laz_lod_auto', text='Match this computer')
                display.prop(scene, 'laz_lod_distance', text='Full quality [m]', slider=True)
                display.prop(scene, 'laz_lod_strength', text='LOD point scaling', slider=True)
                display.prop(context.window_manager, 'laz_lod_debug', text='LOD debug colors')
                if context.window_manager.laz_lod_debug:
                    display.label(text='Green 100% · Yellow 12.5%')
                    display.label(text='Red 1.6% or less')
            else:
                display.prop(scene, 'laz_display_percent', text='Viewport [%]', slider=True)
                display.prop(scene, 'laz_render_percent', text='Render [%]', slider=True)
            ng = bpy.data.node_groups.get(lod.GROUP_NAME)
            lighting = ng.nodes.get('LAZ_LightMode') if ng is not None else None
            if lighting is None:
                display.label(text='Shading controls appear after import')
            else:
                display.prop(lighting.inputs['True'], 'default_value', text='Viewport shading')
                display.prop(lighting.inputs['False'], 'default_value', text='Render shading')
            col = layout.column(align=True)
            col.label(text='All tiles', icon='GEOMETRY_NODES')
            refresh = layout.box()
            refresh.label(text='Viewport refresh', icon='FILE_REFRESH')
            refresh.prop(scene, 'laz_refresh_mode', text='Mode')
            if scene.laz_refresh_mode == 'MANUAL':
                refresh.operator('laz.apply_controls', text='Apply', icon='CHECKMARK')
                if scene.get('laz_pending_manual', False):
                    refresh.label(text='Settings pending')
            else:
                refresh.label(text='Automatic: 0.4 s after a change')
            col.prop(scene, 'laz_point_diameter', text='Diameter [m]', slider=True)
            box = layout.box()
            box.label(text='RGB color (Col attribute)', icon='MATERIAL')
            box.prop(scene, 'laz_brightness', text='Brightness', slider=True)
            box.prop(scene, 'laz_contrast', text='Contrast', slider=True)
            box.prop(scene, 'laz_saturation', text='Saturation', slider=True)
            box = layout.box()
            box.label(text='Classes across all tiles', icon='OUTLINER_COLLECTION')
            # Klasy są odczytywane tylko z metadanych kolekcji, nigdy z vertexow.
            present = sorted({int(c['laz_class_id']) for c in bpy.data.collections
                              if 'laz_class_id' in c})
            if not present:
                box.label(text='Import a LAS or LAZ file to see its classes')
            for cid in present:
                prop = ('laz_class_%02d' % cid) if cid <= 31 else 'laz_show_other'
                box.prop(scene, prop, text='%03d %s' % (cid, class_label(cid)))
            layout.label(text=bpy.app.translations.pgettext_iface('Session log: ') + LOG_FILE.name[:24], icon='TEXT')
        except Exception as exc:
            prepare_error_report('Draw LAZ panel', exc)
            log('DRAW %s ERROR: %s\n%s', RELEASE, str(exc).split(' -  enum ')[0], traceback.format_exc(limit=4).split(' -  enum ')[0])
            layout.label(text='Panel error. See the session log', icon='ERROR')
            layout.operator('laz.repair_panel', text='Repair settings', icon='FILE_REFRESH')


class LAZ_OT_repair_panel(Operator):
    bl_idname = 'laz.repair_panel'
    bl_label = 'Repair LAZ panel settings'
    def execute(self, context):
        ensure_scene_properties()
        apply_global_controls(context.scene)
        self.report({'INFO'}, 'LAZ panel settings repaired')
        return {'FINISHED'}


_brand_icons = None


class LAZ_OT_dismiss_support(Operator):
    bl_idname = 'laz.dismiss_support'
    bl_label = 'Not now'
    bl_options = {'INTERNAL'}

    def execute(self, context):
        return {'FINISHED'}


def show_support_prompt():
    global _support_prompt_count
    if _support_prompt_count is None:
        return None
    if bpy.context.window is None:
        return 0.2

    import_count = _support_prompt_count
    _support_prompt_count = None
    translate = bpy.app.translations.pgettext_iface

    def draw_popup(self, context):
        self.layout.label(text=translate('Total successful imports: %d') % import_count)
        self.layout.label(text='If the importer saved you time, you can support its development.')
        actions = self.layout.row(align=True)
        actions.operator('wm.url_open', text='BuyCoffee.to', icon='HEART').url = SUPPORT_URL
        actions.operator(LAZ_OT_dismiss_support.bl_idname, text='Not now')

    bpy.context.window_manager.popup_menu(
        draw_popup, title=translate('Support the importer'), icon='HEART')
    return None


class LAZ_OT_report_issue(Operator):
    bl_idname = 'laz.report_issue'
    bl_label = 'Report a bug'
    bl_description = 'Open a GitHub issue draft with basic diagnostic information'

    include_log: BoolProperty(
        name='Include the latest session log',
        description='Add recent diagnostic events without project names or local paths',
        default=True,
        options={'SKIP_SAVE'},
    )

    def invoke(self, context, event):
        save_diagnostic_report()
        return context.window_manager.invoke_props_dialog(self, width=360)

    def draw(self, context):
        self.layout.prop(self, 'include_log')
        if _diagnostics.report_path.is_file():
            self.layout.operator('wm.path_open', text='Open diagnostic report',
                                 icon='TEXT').filepath = str(_diagnostics.report_path)

    def execute(self, context):
        diagnostics = diagnostic_environment()
        if _last_import_failure is not None:
            successful, total = _last_import_failure
            diagnostics += f"\n- Last import batch: {successful} of {total} file(s) imported"
        body = (
            "## What happened? / Co się stało?\n\n"
            "## Steps to reproduce / Jak odtworzyć?\n\n"
            "## Expected result / Oczekiwany wynik\n\n"
            "## Environment / Środowisko\n" + diagnostics
        )
        save_diagnostic_report()
        url = _diagnostics.issue_url(ISSUES_URL, body, self.include_log)
        return bpy.ops.wm.url_open(url=url)


class LAZ_PT_about(Panel):
    bl_label = 'About and support'
    bl_idname = 'LAZ_PT_about'
    bl_parent_id = LAZ_PT_main_v22.bl_idname
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'LAZ'
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return not geoportal_ui.map_active(context)

    def draw(self, context):
        layout = self.layout
        logo = _brand_icons.get('logo') if _brand_icons is not None else None
        if logo is not None:
            layout.template_icon(icon_value=logo.icon_id, scale=4.0)
        layout.label(text=ABOUT_NAME)
        for author in AUTHORS:
            layout.label(text=author)
        layout.label(text=bpy.app.translations.pgettext_iface('Version %s') % RELEASE)
        readme = 'README_PL.md' if polish_locale() else 'README.md'
        technical = layout.box()
        technical.label(text='Technical help')
        technical.operator_context = 'INVOKE_DEFAULT'
        technical.operator('wm.path_open', text='Open README', icon='TEXT').filepath = str(ROOT / readme)
        technical.operator(LAZ_OT_report_issue.bl_idname, icon='URL')
        technical.operator(update_ui.LAZ_OT_check_updates.bl_idname, icon='FILE_REFRESH')

        social = layout.box()
        social.label(text='Social media')
        for label, url in SOCIAL_LINKS:
            social.operator('wm.url_open', text=label, icon='URL').url = url

        if SUPPORT_URL:
            support = layout.box()
            support.label(text='Support the importer')
            support.operator('wm.url_open', text='Buy us a coffee', icon='HEART').url = SUPPORT_URL


_CLASSES = (
    LAZ_OT_import, LAZ_OT_log, LAZ_OT_apply_controls, LAZ_OT_repair_panel,
    LAZ_OT_report_issue, *update_ui.CLASSES, LAZ_OT_dismiss_support,
    LAZ_PT_main_v22, LAZ_PT_about,
)

def menu_func(self, context):
    self.layout.operator(LAZ_OT_import.bl_idname, text=LAZ_OT_import.bl_label)


def on_lod_debug_change(self, context):
    lod.set_debug_colors(self.laz_lod_debug)


def ensure_scene_properties():
    if not hasattr(bpy.types.WindowManager, 'laz_lod_debug'):
        bpy.types.WindowManager.laz_lod_debug = BoolProperty(
            name='LOD debug colors', default=False, options={'SKIP_SAVE'},
            description='Developer view of retained point density in the viewport and render. Green is LOD0, yellow is one eighth, red is one sixty-fourth or less',
            update=on_lod_debug_change)
    bpy.types.Scene.laz_refresh_mode = EnumProperty(
        name='Refresh',
        items=[('DELAY', 'Delayed (0.4 s)', 'Update once after the last change'),
               ('MANUAL', 'Manual', 'Changes take effect when you click Apply')],
        default='DELAY', update=on_refresh_mode_change)
    bpy.types.Scene.laz_lod_enabled = BoolProperty(
        name='Level of detail (LOD)', default=True,
        description='Show fewer points in distant places for smoother work. When off, every point is displayed, limited only by the percentages below',
        update=on_global_change)
    bpy.types.Scene.laz_lod_auto = BoolProperty(
        name='Match this computer', default=True,
        description='Lower the viewport point budget when moving the view is not smooth, and raise it again when it is. Renders always use the full budget',
        update=on_global_change)
    bpy.types.Scene.laz_display_percent = FloatProperty(
        name='Points in the 3D viewport [%]', default=100.0, min=1.0, max=100.0,
        description='Changes point display without removing any data', update=on_global_change)
    bpy.types.Scene.laz_render_percent = FloatProperty(
        name='Points in the render [%]', default=100.0, min=0.0, max=100.0,
        description='0% hides the cloud in the render and keeps the full cloud in the scene',
        get=lambda scene: scene.get('laz_render_percent', 100.0),
        set=lambda scene, value: scene.__setitem__('laz_render_percent', value),
        update=on_global_change)
    bpy.types.Scene.laz_lod_budget = FloatProperty(
        name='Point budget [M]', default=5.0, min=0.01, max=200.0, soft_max=20.0, precision=2,
        description='Maximum millions of visible points shared by all LAZ clouds in the viewport or render; this limit also applies inside the full-quality distance',
        update=on_global_change)
    bpy.types.Scene.laz_lod_distance = FloatProperty(
        name='Full quality [m]', default=150.0, min=1.0, max=100000.0, soft_max=1500.0, precision=0,
        description='Distance from the viewport or render camera within which the original point density is preserved if the point budget permits',
        update=on_global_change)
    bpy.types.Scene.laz_lod_strength = FloatProperty(
        name='LOD point scaling', default=0.35, min=0.0, max=1.0, precision=2,
        description='How much reduced LOD density enlarges points: 0 keeps the base diameter, 1 gives full coverage compensation',
        update=on_global_change)
    bpy.types.Scene.laz_point_diameter = FloatProperty(
        name='Point diameter [m]', default=0.2, min=0.005, max=1.5, precision=3,
        update=on_global_change)
    bpy.types.Scene.laz_brightness = FloatProperty(
        name='Brightness', default=0.0, min=-1.0, max=1.0, update=on_global_change)
    bpy.types.Scene.laz_contrast = FloatProperty(
        name='Contrast', default=0.0, min=-1.0, max=1.0, update=on_global_change)
    bpy.types.Scene.laz_saturation = FloatProperty(
        name='Saturation', default=1.0, min=0.0, max=2.0, update=on_global_change)
    bpy.types.Scene.laz_show_other = BoolProperty(name='Other classes', default=True, update=on_global_change)
    for cid in range(32):
        setattr(bpy.types.Scene, 'laz_class_%02d' % cid,
                BoolProperty(name='Class', default=cid != 12, update=on_global_change))

def register():
    global _brand_icons
    # Blender may retain this entry when an extension is reinstalled in the same session.
    bpy.app.translations.unregister(__package__)
    bpy.app.translations.register(__package__, TRANSLATIONS)
    _brand_icons = bpy.utils.previews.new()
    try:
        _brand_icons.load('logo', str(ROOT / 'assets' / 'ctrl-space-logo.png'), 'IMAGE')
    except (OSError, RuntimeError) as exc:
        log('Could not load the logo: %s', exc)
    ensure_scene_properties()
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.TOPBAR_MT_file_import.append(menu_func)
    bpy.app.handlers.load_post.append(migrate_laz_on_load)
    bpy.app.handlers.load_pre.append(laz_before_load)
    bpy.app.handlers.save_pre.append(laz_debug_before_save)
    bpy.app.handlers.save_post.append(laz_debug_after_save)
    if hasattr(bpy.app.handlers, 'save_post_fail'):
        bpy.app.handlers.save_post_fail.append(laz_debug_after_save)
    bpy.app.handlers.undo_pre.append(laz_before_undo)
    bpy.app.handlers.redo_pre.append(laz_before_undo)
    bpy.app.handlers.undo_post.append(laz_after_undo)
    bpy.app.handlers.redo_post.append(laz_after_undo)
    bpy.app.handlers.depsgraph_update_post.append(laz_graph_post)
    bpy.app.handlers.render_pre.append(laz_render_begin)
    bpy.app.handlers.render_complete.append(laz_render_end)
    bpy.app.handlers.render_cancel.append(laz_render_end)
    bpy.app.handlers.frame_change_post.append(laz_render_frame)
    bpy.app.timers.register(lod.timer, first_interval=0.25, persistent=True)
    bpy.app.timers.register(upgrade_laz_data)
    lod.start_tracking()
    lod.measure_snap.register()
    geoportal_ui.register(USER_DIR)
    update_ui.configure(USER_DIR)
    _diagnostics.record('Extension enabled')
    log('REGISTER plugin version=%s Blender=%s session=%s panel=%s props=%s', RELEASE, bpy.app.version_string, SESSION_ID, LAZ_PT_main_v22.bl_idname, [x for x in ('laz_lod_budget','laz_lod_distance','laz_lod_strength','laz_point_diameter','laz_brightness','laz_contrast','laz_saturation') if hasattr(bpy.types.Scene,x)])

def unregister():
    global _brand_icons, _support_prompt_count
    geoportal_ui.unregister()
    update_ui.shutdown()
    _support_prompt_count = None
    bpy.app.translations.unregister(__package__)
    if _brand_icons is not None:
        bpy.utils.previews.remove(_brand_icons)
        _brand_icons = None
    bpy.app.handlers.load_post.remove(migrate_laz_on_load)
    bpy.app.handlers.load_pre.remove(laz_before_load)
    bpy.app.handlers.save_pre.remove(laz_debug_before_save)
    bpy.app.handlers.save_post.remove(laz_debug_after_save)
    if hasattr(bpy.app.handlers, 'save_post_fail'):
        bpy.app.handlers.save_post_fail.remove(laz_debug_after_save)
    bpy.app.handlers.undo_pre.remove(laz_before_undo)
    bpy.app.handlers.redo_pre.remove(laz_before_undo)
    bpy.app.handlers.undo_post.remove(laz_after_undo)
    bpy.app.handlers.redo_post.remove(laz_after_undo)
    bpy.app.handlers.depsgraph_update_post.remove(laz_graph_post)
    bpy.app.handlers.render_pre.remove(laz_render_begin)
    bpy.app.handlers.render_complete.remove(laz_render_end)
    bpy.app.handlers.render_cancel.remove(laz_render_end)
    bpy.app.handlers.frame_change_post.remove(laz_render_frame)
    if bpy.app.timers.is_registered(lod.timer):
        bpy.app.timers.unregister(lod.timer)
    lod.lod_debug.set_view_shading(False)
    lod.lod_debug.set_enabled(bpy.data.node_groups.get(lod.GROUP_NAME), False)
    lod.stop_tracking()
    lod.measure_snap.shutdown()
    lod.reset()
    if bpy.app.timers.is_registered(upgrade_laz_data):
        bpy.app.timers.unregister(upgrade_laz_data)
    _LAZ_PENDING.clear()
    if bpy.app.timers.is_registered(show_support_prompt):
        bpy.app.timers.unregister(show_support_prompt)
    if bpy.app.timers.is_registered(laz_update_timer):
        bpy.app.timers.unregister(laz_update_timer)
    bpy.types.TOPBAR_MT_file_import.remove(menu_func)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
    for name in ['laz_refresh_mode', 'laz_lod_enabled', 'laz_lod_auto', 'laz_display_percent', 'laz_render_percent', 'laz_lod_budget','laz_lod_distance','laz_lod_strength','laz_point_diameter','laz_brightness',
                 'laz_contrast','laz_saturation','laz_show_other'] + [
                 'laz_class_%02d' % i for i in range(32)]:
        if hasattr(bpy.types.Scene, name):
            delattr(bpy.types.Scene, name)
    if hasattr(bpy.types.WindowManager, 'laz_lod_debug'):
        del bpy.types.WindowManager.laz_lod_debug
    for handler in _logger.handlers[:]:
        _logger.removeHandler(handler)
        handler.close()
