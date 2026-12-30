# SPDX-License-Identifier: GPL-3.0-or-later
"""Interactive map in the existing 3D viewport with a native sidebar."""
import math
import re
import tempfile
from collections import deque
import threading
import time
from pathlib import Path
import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector
from mathutils.geometry import tessellate_polygon
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, EnumProperty, StringProperty, IntProperty
from . import geoportal_clip as clipping
from . import geoportal_service as service
from .translations import polish_locale
from .update_service import read_preferences, write_preferences

_active = None
_cache = None
_settings = {}
DEFAULT_VIEW = ((500000, 480000), 1000)
_year_items = {}
_download_job = None
_download_notice = ""

def polish_interface():
    return bpy.context.preferences.view.use_translate_interface and polish_locale()


def tr(pl,en):
    return pl if polish_interface() else en


def status_text(value):
    return tr(*value) if isinstance(value,tuple) else value

def save_settings(**changes):
    _settings.update(changes)
    try:
        write_preferences(_cache/'settings.json',_settings)
    except OSError as exc:
        print('Geoportal settings:',exc)


def saved_view():
    try:
        e,n,scale = map(float,_settings['view'])
    except (KeyError,TypeError,ValueError):
        return DEFAULT_VIEW
    return ((e,n),scale) if all(map(math.isfinite,(e,n,scale))) and scale>0 else DEFAULT_VIEW


def cloud_folder():
    chosen = _settings.get('folder')
    return Path(chosen) if chosen and isinstance(chosen,str) else _cache/'clouds'


def cached_cloud_names():
    try:
        return {p.name for p in cloud_folder().glob('*.la[sz]')}
    except OSError:
        return set()


def get_folder(_wm):
    chosen = _settings.get('folder')
    return chosen if isinstance(chosen,str) else ''


def set_folder(_wm,value):
    if value.strip():
        path = Path(bpy.path.abspath(value.strip())).expanduser()
        if not path.is_absolute():
            return
        value = str(path)
    save_settings(folder=value.strip())
    if _active:
        _active.cached_names = cached_cloud_names()
        _active.sizes.clear()


def mode_changed(_wm,_context):
    if _active and not _download_job:
        _active.selected.clear()
        _active.clip = None
        _active.clip_pending = False
        _active.status = _active.select_hint()


def address_changed(wm, context):
    if _active and wm.laz_map_address.strip():
        _active.search_future = service.POOL.submit(service.search, wm.laz_map_address.strip())
        _active.status = ('Wyszukiwanie…','Searching…')


def year_items(self,context):
    years = sorted(_active.available_years(self),reverse=True) if _active else []
    # Keep an explicitly selected year as a filter when panning outside its
    # coverage; mark it unavailable instead of adding years from old views.
    value = getattr(self,'laz_map_requested_year','AUTO')
    unavailable = value if value.isdigit() and value not in years else ''
    key = (polish_interface(),tuple(years),unavailable)
    if key not in _year_items:
        items = [('AUTO',tr('Najnowszy rocznik','Latest year'),'',0),
                 ('ALL',tr('Wszystkie roczniki','All years'),'',1)]
        items.extend((y,y,'',int(y)) for y in years if y.isdigit())
        if unavailable:
            items.append((unavailable,unavailable+tr(' (brak w widoku)',' (not in view)'),'',int(unavailable)))
        _year_items[key] = items
    return _year_items[key]


def year_changed(wm,context):
    year = wm.laz_map_year
    if year:
        wm.laz_map_requested_year = year


def redraw_viewports():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                for region in area.regions:
                    if region.type=='UI':
                        region.tag_redraw()


def open_ring(points):
    ring = []
    for point in points:
        if not ring or point!=ring[-1]:
            ring.append(point)
    if len(ring)>1 and ring[0]==ring[-1]:
        ring.pop()
    return ring


def stroke_triangles(points,width,closed=False):
    """Build opaque screen-space strokes with overlapping square end caps."""
    ring = open_ring(points) if closed else points
    if len(ring)<2:
        return []
    vertices = []
    pairs = zip(ring,ring[1:]+ring[:1]) if closed else zip(ring,ring[1:])
    for (ax,ay),(bx,by) in pairs:
        dx,dy = bx-ax,by-ay
        length = math.hypot(dx,dy)
        if length<1e-6:
            continue
        tx,ty = dx/length*width/2,dy/length*width/2
        nx,ny = -ty,tx
        a = (ax-tx+nx,ay-ty+ny)
        b = (ax-tx-nx,ay-ty-ny)
        c = (bx+tx-nx,by+ty-ny)
        d = (bx+tx+nx,by+ty+ny)
        vertices.extend((a,b,c,a,c,d))
    return vertices


class EmptyClip(Exception):
    """None of the tiles has points inside the selected area."""


class DownloadJob:
    """A download belongs to its target scene, not to the map operator."""
    def __init__(self, context, tiles, scale, sizes, clip=None):
        self.scene_uid = context.scene.session_uid
        self.window_id = context.window.as_pointer()
        self.area_id = context.area.as_pointer()
        self.tiles = tuple(tiles)
        self.scale = scale
        self.clip = clip
        self.keep_full = bool(_settings.get('keep_full'))
        self.folder = cloud_folder()
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.sizes = [sizes.get(tile.id) for tile in tiles]
        self.counts = [0]*len(tiles)
        self.current_index = 0
        self.finished = 0
        self.samples = deque([(time.monotonic(),0)])
        self.size_futures = {}
        self.size_checked = set()
        self.status = (f'Pobieranie 1/{len(tiles)}',f'Downloading 1/{len(tiles)}')
        self.future = service.DOWNLOAD_POOL.submit(self.run)

    def update_progress(self,index,count,total):
        with self.lock:
            now = time.monotonic()
            if count<self.counts[index]:
                # A rejected HTTP range can restart as a single stream.
                # Reset speed samples instead of showing a negative speed.
                self.samples.clear()
                self.samples.append((now,sum(self.counts)-self.counts[index]+count))
            self.counts[index] = count
            if total>0:
                self.sizes[index] = total
            transferred = sum(self.counts)
            if transferred!=self.samples[-1][1]:
                self.samples.append((now,transferred))
            while len(self.samples)>2 and self.samples[1][0]<now-6:
                self.samples.popleft()

    def refresh_sizes(self):
        # Called with the metrics lock held. HEAD requests are non-blocking
        # and limited to three outstanding jobs to preserve map navigation.
        for index,future in list(self.size_futures.items()):
            if future.done():
                try:
                    value = future.result()
                    if self.sizes[index] is None:
                        self.sizes[index] = value
                except Exception:
                    pass
                del self.size_futures[index]
        if self.cancel.is_set():
            return
        for index in range(self.current_index+1,len(self.tiles)):
            if len(self.size_futures)>=3:
                break
            if self.sizes[index] is None and index not in self.size_checked:
                self.size_checked.add(index)
                self.size_futures[index] = service.POOL.submit(service.remote_size,self.tiles[index],self.folder)

    def metrics(self):
        with self.lock:
            self.refresh_sizes()
            now = time.monotonic()
            transferred = sum(self.counts)
            known_total = all(size is not None for size in self.sizes)
            total = sum(self.sizes) if known_total else None
            if self.finished == len(self.tiles):
                fraction = 1.0
            elif total:
                fraction = transferred/total
            else:
                size = self.sizes[self.current_index]
                current = min(1,self.counts[self.current_index]/size) if size else 0
                fraction = (self.finished+current)/len(self.tiles)
            cutoff = now-6
            while len(self.samples)>1 and self.samples[1][0]<cutoff:
                self.samples.popleft()
            old_time,old_count = self.samples[0]
            elapsed = now-old_time
            speed = max(0,(transferred-old_count)/elapsed) if elapsed>=.5 else 0
            if now-self.samples[-1][0]>6:
                speed = 0
            remaining = None
            if known_total:
                remaining = max(0,total-transferred)
            elif self.sizes[self.current_index]:
                remaining = max(0,self.sizes[self.current_index]-self.counts[self.current_index])
            eta = remaining/speed if remaining is not None and speed>0 else None
            return max(0,min(1,fraction)),speed,eta,known_total

    @property
    def progress(self):
        return self.metrics()[0]

    def run(self):
        paths = []
        for i,tile in enumerate(self.tiles):
            if self.cancel.is_set():
                raise InterruptedError()
            with self.lock:
                self.current_index = i
                self.refresh_sizes()
                size_hint = self.sizes[i]
            self.status = (f'Pobieranie {i+1}/{len(self.tiles)}',f'Downloading {i+1}/{len(self.tiles)}')
            def progress(count,total):
                self.update_progress(i,count,total)
            path = self.fetch(tile,i,progress,size_hint)
            if path:
                paths.append(path)
            with self.lock:
                self.sizes[i] = self.counts[i]
                self.finished = i+1
        if self.cancel.is_set():
            raise InterruptedError()
        if not paths:
            raise EmptyClip()
        return paths

    def fetch(self,tile,index,progress,size_hint):
        if not self.clip:
            return service.download(tile,self.folder,self.cancel,progress,size_hint=size_hint)
        target = self.folder/clipping.clip_name(tile.path_name,self.clip)
        if target.exists():
            return target
        # Geoportal files have no spatial index, so the server cannot send only
        # the points in the area. Fetch the tile, crop it and drop the original.
        had_full = (self.folder/tile.path_name).exists()
        full = service.download(tile,self.folder,self.cancel,progress,size_hint=size_hint)
        try:
            number = f'{index+1}/{len(self.tiles)}'
            self.status = ('Przycinanie '+number,'Cropping '+number)
            return target if clipping.clip_file(full,target,self.clip,tile.crs,self.cancel) else None
        finally:
            if not had_full and not self.keep_full:
                try:
                    full.unlink(missing_ok=True)
                except OSError as exc:
                    print('Geoportal: whole tile not removed:',exc)


def format_speed(speed):
    if speed<=0:
        return '—'
    return f'{speed/1e6:.2f} MB/s' if speed>=1e6 else f'{speed/1e3:.0f} KB/s'


def format_eta(seconds):
    if seconds is None:
        return '—'
    seconds = max(0,math.ceil(seconds))
    hours,remainder = divmod(seconds,3600)
    minutes,seconds = divmod(remainder,60)
    if hours:
        return f'{hours:d}:{minutes:02d}:{seconds:02d}'
    return f'{minutes:02d}:{seconds:02d}'


def complete_job(message):
    global _download_job, _download_notice
    _download_job = None
    _download_notice = message
    if _active:
        _active.cached_names = cached_cloud_names()
        _active.area.tag_redraw()
    redraw_viewports()


def download_timer():
    job = _download_job
    if job is None:
        return None
    redraw_viewports()
    if not bpy.app.online_access:
        job.cancel.set()
    if not job.future.done():
        return .15
    try:
        paths = job.future.result()
        if job.cancel.is_set():
            raise InterruptedError()
    except InterruptedError:
        complete_job(('Pobieranie anulowane','Download cancelled'))
        return None
    except EmptyClip:
        complete_job(('Brak punktów w wycinku','No points in the selected area'))
        return None
    except Exception as exc:
        print('Geoportal download:',exc)
        complete_job(('Błąd pobierania — ponów','Download failed — retry'))
        return None

    # Import only into the scene in which the user initiated the operation.
    target_scene = next((scene for scene in bpy.data.scenes if scene.session_uid==job.scene_uid),None)
    if target_scene is None:
        complete_job(('Pliki pobrane. Scena już nie istnieje.','Downloaded. Original scene no longer exists.'))
        return None
    windows = [window for window in bpy.context.window_manager.windows if window.scene == target_scene]
    windows.sort(key=lambda window:window.as_pointer()!=job.window_id)
    for window in windows:
        areas = [area for area in window.screen.areas if area.type=='VIEW_3D']
        areas.sort(key=lambda area:area.as_pointer()!=job.area_id)
        for area in areas:
            region = next((r for r in area.regions if r.type=='WINDOW'),None)
            if region:
                break
        else:
            continue
        break
    else:
        job.status = ('Pobrano. Otwórz widok 3D sceny.','Downloaded. Open the original 3D view.')
        return .25

    job.status = ('Import do sceny…','Importing into scene…')
    try:
        if _active and _active.scene_id == target_scene.as_pointer():
            _active.finish(bpy.context)
        with bpy.context.temp_override(window=window,area=area,region=region):
            result = bpy.ops.import_scene.laz_auto('EXEC_DEFAULT',directory=str(paths[0].parent),
                files=[{'name':p.name} for p in paths],geoportal_crs=job.tiles[0].crs,
                geoportal_height_crs=job.tiles[0].height_crs)
        if 'FINISHED' not in result:
            raise RuntimeError('LAZ importer cancelled')
        centers = [job.clip[:2],job.clip[2:]] if job.clip else [tile.center for tile in job.tiles]
        center = [sum(p[i] for p in centers)/len(centers) for i in (0,1)]
        scale = min(10,max(.35,job.scale))
        target_scene['laz_map_center'] = target_scene['laz_import_center'] = center
        target_scene['laz_map_scale'] = scale
        save_settings(view=[*center,scale])
        complete_job(('Import zakończony','Import complete'))
    except Exception as exc:
        print('Geoportal import:',exc)
        complete_job(('Błąd importu — pliki zachowane','Import failed — files cached'))
    return None


def start_download(context, tiles, scale, sizes, clip=None):
    global _download_job, _download_notice
    _download_notice = ''
    _download_job = DownloadJob(context,tiles,scale,sizes,clip)
    if not bpy.app.timers.is_registered(download_timer):
        bpy.app.timers.register(download_timer,first_interval=.1)


def draw_download(layout, in_map=False):
    job = _download_job
    if job is None:
        if _download_notice:
            layout.label(text=status_text(_download_notice),icon='INFO')
        return
    box = layout.box()
    box.label(text=tr('Anulowanie…','Cancelling…') if job.cancel.is_set() else status_text(job.status),icon='TIME')
    fraction,speed,eta,whole_job = job.metrics()
    box.progress(factor=fraction,type='BAR',text=f'{fraction:.0%}')
    if not job.future.done():
        box.label(text=tr('Prędkość: ','Speed: ')+format_speed(speed))
        eta_label = tr('Pozostało: ','Remaining: ') if whole_job else tr('Pozostało (plik): ','Remaining (file): ')
        box.label(text=eta_label+format_eta(eta))
    if in_map:
        box.label(text=tr('Możesz wrócić do widoku sceny.','You can return to the 3D view.'))
        box.label(text=tr('Pobieranie będzie kontynuowane.','Download will continue.'))
    else:
        box.label(text=tr('Pobieranie w tle.','Downloading in background.'))
    row = box.row()
    row.enabled = not job.cancel.is_set()
    row.operator('laz.map_action',text=tr('Anuluj pobieranie','Cancel download'),icon='CANCEL').action='CANCEL'


@persistent
def cancel_for_file_load(_dummy):
    global _download_job, _download_notice
    if _download_job:
        _download_job.cancel.set()
        _download_job = None
    _download_notice = ''
    if bpy.app.timers.is_registered(download_timer):
        bpy.app.timers.unregister(download_timer)
    if _active:
        _active.finish(bpy.context)


class LAZ_OT_open_cloud_folder(bpy.types.Operator):
    bl_idname = 'laz.open_cloud_folder'
    bl_label = 'Open downloaded LAZ folder'
    bl_description = 'Open the local folder containing LAZ files downloaded from Geoportal'

    def execute(self, context):
        folder = cloud_folder()
        try:
            folder.mkdir(parents=True,exist_ok=True)
            return bpy.ops.wm.path_open(filepath=str(folder))
        except Exception as exc:
            self.report({'ERROR'},str(exc))
            return {'CANCELLED'}


def draw_folder(layout, context):
    row = layout.row()
    row.enabled = _download_job is None
    row.prop(context.window_manager,'laz_map_folder',text=tr('Zapis','Save to'),
             placeholder=tr('Folder domyślny','Default folder'))


def draw_panel(layout, context):
    s = _active
    if not s or context.area.as_pointer() != s.area_id:
        row = layout.row(align=True)
        row.operator('laz.geoportal', text=tr('Wróć do mapy Geoportalu','Back to Geoportal map') if 'laz_map_center' in context.scene
                     else tr('Pobierz z Geoportalu','Get from Geoportal'), icon='WORLD')
        row.operator('laz.open_cloud_folder',text='',icon='FILE_FOLDER')
        draw_folder(layout,context)
        if _download_job or _download_notice:
            draw_download(layout)
        return False
    wm = context.window_manager
    row = layout.row(align=True)
    row.operator('laz.map_action', text=tr('Wróć do sceny','Back to scene'), icon='LOOP_BACK').action='CLOSE'
    row.operator('laz.map_action', text='', icon='FILE_REFRESH').action='REFRESH'
    row.operator('laz.open_cloud_folder',text='',icon='FILE_FOLDER')
    row = layout.row(align=True)
    row.prop(wm,'laz_map_address', text='', icon='VIEWZOOM')
    row.operator('laz.map_action', text='', icon='VIEWZOOM').action='SEARCH'
    for i, result in enumerate(s.results[:8]):
        op = layout.operator('laz.map_action', text=result[0][:70], icon='PINNED')
        op.action='RESULT'
        op.index=i
    if 'laz_import_center' in context.scene:
        layout.operator('laz.map_action',text=tr('Pokaż ostatni import','Show last import'),icon='RECOVER_LAST').action='LAST'
    layout.prop(wm,'laz_map_ortho', text=tr('Ortofotomapa','Aerial imagery'), toggle=True)
    box = layout.box()
    box.label(text=tr('Wybór skanu','Scan selection'))
    box.prop(wm,'laz_map_year', text=tr('Rok','Year'))
    box.prop(wm,'laz_map_density', text=tr('Gęstość','Density'))
    box.prop(wm,'laz_map_height',text=tr('Układ H','Datum'))
    if wm.laz_map_year == 'ALL':
        row = box.row(align=True)
        row.prop(wm,'laz_map_start', text=tr('Od','From'))
        row.prop(wm,'laz_map_end', text=tr('Do','To'))
        box.prop(wm,'laz_map_highest', text=tr('Preferuj gęstszy','Prefer denser'))
    if s.tiles:
        years = sorted(s.available_years(wm))
        year_text = ' · '.join(years) if 0<len(years)<=4 else f'{years[0]}–{years[-1]} ({len(years)})' if years else '—'
        box.label(text=tr('Dostępne: ','Available: ')+year_text)
        if not s.visible:
            box.label(text=tr('Brak skanów dla filtrów','No scans match filters'),icon='INFO')
    box.prop(wm,'laz_map_help', text=tr('Jak wybrać skan?','How to choose a scan?'),
             icon='TRIA_DOWN' if wm.laz_map_help else 'TRIA_RIGHT', emboss=False)
    if wm.laz_map_help:
        for pl,en in [
            ('4 pkt/m² — teren i krajobraz','4 pts/m² — terrain'),
            ('8 pkt/m² — ogólna zabudowa','8 pts/m² — general buildings'),
            ('12–20 pkt/m² — dachy i detale','12–20 pts/m² — roof detail'),
            ('Gęstość ≠ dokładność pomiaru','Density ≠ measurement accuracy'),
            ('Elewacje mogą być niepełne','Facades may be incomplete'),
            ('RGB zależy od pliku','RGB depends on the file'),
            ('Zachowaj jeden układ wysokościowy','Use one vertical datum per scene')]:
            box.label(text=tr(pl,en))
    box = layout.box()
    selected = list(s.selected.values())
    row = box.row(align=True)
    row.enabled = _download_job is None
    row.prop_enum(wm,'laz_map_mode','TILES',text=tr('Całe arkusze','Whole tiles'))
    row.prop_enum(wm,'laz_map_mode','AREA',text=tr('Wycinek','Area'))
    box.label(text=tr('Zaznaczone arkusze','Selected tiles') + f' ({len(selected)})', icon='RESTRICT_SELECT_OFF')
    if s.clip:
        width,height = s.clip[2]-s.clip[0],s.clip[3]-s.clip[1]
        box.label(text=tr('Wycinek: ','Area: ')+f'{width:.0f} × {height:.0f} m',icon='SELECT_SET')
    if selected:
        area = width*height if s.clip else sum(t.area for t in selected)
        points = area*max(t.density for t in selected) if s.clip else sum(t.area*t.density for t in selected)
        box.label(text=f'{area/1e6:.2f} km²  ·  ~{points/1e6:.1f} '+tr('mln (nom.)','M (nom.)'))
        sizes=[s.sizes.get(t.id) for t in selected]
        if all(isinstance(v,int) for v in sizes):
            box.label(text=tr('Do pobrania: ','Download: ')+f'{sum(sizes)/1e6:.0f} MB')
        else:
            box.label(text=tr('Rozmiar: sprawdzanie…','Size: checking…') if any(t.id not in s.sizes for t in selected) else tr('Rozmiar: brak danych','Size: unavailable'))
        box.label(text=tr('Dysk (szacunek): ','Disk estimate: ') + f'{points*28/1e9:.2f} GB+')
        years=' · '.join(sorted({t.year for t in selected}))
        densities={t.density for t in selected}
        unit = tr('pkt/m²','pts/m²')
        box.label(text=years + (' · '+f'{next(iter(densities)):g} {unit}' if len(densities)==1 else ''))
        heights = sorted({t.height_crs for t in selected})
        box.label(text=' · '.join(heights))
        if s.clip:
            if s.clip_partial:
                box.label(text=tr('Skany nie pokrywają całego wycinka','Scans cover only part of the area'),icon='INFO')
            box.label(text=tr('Arkusze zostaną pobrane i przycięte','Tiles are downloaded, then cropped'))
            row = box.row()
            row.enabled = _download_job is None
            row.prop(wm,'laz_map_keep_full',text=tr('Zachowaj też całe arkusze','Keep whole tiles too'))
        if any(s.has_crop(t) for t in selected):
            box.label(text=tr('Fragment tych arkuszy jest już w scenie','Part of these tiles is already in the scene'),icon='INFO')
        if points > 30e6:
            box.label(text=tr('Duża chmura — sprawdź RAM','Large cloud — check RAM'), icon='ERROR')
        if len({t.year for t in selected}) > 1:
            box.prop(wm,'laz_map_mix', text=tr('Łącz różne roczniki','Mix scan years'))
    if selected or s.clip:
        row = box.row(align=True)
        row.operator('laz.map_action', text=tr('Wyczyść','Clear'), icon='X').action='CLEAR'
        row.operator('laz.map_action', text=tr('Pokaż','Frame'), icon='ZOOM_SELECTED').action='FRAME'
    draw_folder(box,context)
    if _download_job:
        draw_download(box,in_map=True)
    else:
        if _download_notice:
            box.label(text=status_text(_download_notice),icon='INFO')
        if s.status and not (selected and s.status == s.select_hint()):
            box.label(text=status_text(s.status), icon='INFO')
        reason = s.block_reason(context)
        if reason and selected:
            box.label(text=reason, icon='ERROR')
        row = box.row()
        row.enabled = bool(selected) and not reason
        row.scale_y = 1.4
        row.operator('laz.map_action', text=tr('Pobierz i importuj','Download & import'), icon='IMPORT').action='IMPORT'
    if s.hover:
        t = s.hover
        box = layout.box()
        box.label(text=t.name, icon='INFO')
        box.label(text=f'{t.date}  ·  {t.density:g} '+tr('pkt/m²','pts/m²'))
        box.label(text=tr('Błąd wys.: ','Vertical error: ')+ (t.error+' m' if t.error else '—'))
        box.label(text=t.crs or tr('Nieznany układ','Unknown CRS'))
        box.label(text=t.height_crs)
    return True


class LAZ_OT_map_action(bpy.types.Operator):
    bl_idname = 'laz.map_action'
    bl_label = 'Geoportal'
    action: StringProperty(options={'SKIP_SAVE'})
    index: IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        s = _active
        if self.action == 'CANCEL':
            if not _download_job:
                return {'CANCELLED'}
            _download_job.cancel.set()
            redraw_viewports()
            return {'FINISHED'}
        if not s:
            return {'CANCELLED'}
        wm = context.window_manager
        if self.action == 'CLOSE':
            s.close_requested = True
        elif self.action == 'SEARCH' and wm.laz_map_address.strip() and not s.search_future:
            s.search_future = service.POOL.submit(service.search, wm.laz_map_address.strip())
            s.status = ('Wyszukiwanie…','Searching…')
        elif self.action == 'RESULT' and self.index < len(s.results):
            s.go_to(s.results[self.index])
        elif self.action == 'REFRESH':
            if (not s.layer_names or s.layer_errors) and not s.layer_future:
                s.layer_future = service.POOL.submit(service.layers)
            if s.clip and not _download_job:
                s.selected.clear()
                s.clip_pending = True
            s.schedule()
        elif self.action == 'CLEAR' and not _download_job:
            s.clear_selection()
        elif self.action == 'LAST' and 'laz_import_center' in context.scene:
            s.center = tuple(context.scene['laz_import_center'])
            s.scale = min(s.scale,5)
            s.schedule()
        elif self.action == 'FRAME' and (s.selected or s.clip):
            vertices = [s.clip[:2],s.clip[2:]] if s.clip else [p for t in s.selected.values() for p in t.polygon]
            e,n = zip(*vertices)
            s.center = ((min(e)+max(e))/2,(min(n)+max(n))/2)
            s.scale = max(.35, max((max(e)-min(e))/max(1,s.width), (max(n)-min(n))/max(1,s.height))*1.25)
            s.schedule()
        elif self.action == 'IMPORT':
            reason = s.block_reason(context)
            if reason:
                self.report({'WARNING'}, reason)
                return {'CANCELLED'}
            folder = cloud_folder()
            try:
                folder.mkdir(parents=True,exist_ok=True)
                with tempfile.TemporaryFile(dir=folder):
                    pass
            except OSError:
                self.report({'ERROR'}, tr('Nie można zapisać w folderze: ','Cannot write to folder: ')+str(folder))
                return {'CANCELLED'}
            start_download(context,list(s.selected.values()),s.scale,s.sizes,s.clip)
        context.area.tag_redraw()
        return {'FINISHED'}


class LAZ_OT_geoportal(bpy.types.Operator):
    bl_idname = 'laz.geoportal'
    bl_label = 'Geoportal map'
    bl_description = 'Browse and download Geoportal LiDAR scans in the 3D viewport'

    def invoke(self, context, event):
        global _active
        if _active:
            self.report({'WARNING'}, tr('Mapa jest już otwarta','Map already open'))
            return {'CANCELLED'}
        if not bpy.app.online_access:
            self.report({'WARNING'}, tr('Włącz dostęp do internetu w Preferencje > System > Sieć',
                                        'Enable Online Access in Preferences > System > Network'))
            return {'CANCELLED'}
        self.area_id = context.area.as_pointer()
        self.window = context.window
        self.wm = context.window_manager
        self.area = context.area
        self.scene_id = context.scene.as_pointer()
        self.space = context.space_data
        self.space_flags = {name:getattr(self.space,name) for name in
                            ('show_region_toolbar','show_region_ui','show_region_header','show_region_tool_header','show_gizmo') if hasattr(self.space,name)}
        for name in self.space_flags:
            setattr(self.space,name,name=='show_region_ui')
        _active = self
        self.center, self.scale = saved_view()
        continuing_download = _download_job and _download_job.scene_uid==context.scene.session_uid
        if 'laz_map_center' in context.scene:
            self.center = tuple(context.scene['laz_map_center'])
            self.scale = context.scene.get('laz_map_scale', 5)
        self.width = self.height = 1
        self.tiles, self.visible, self.results = [], [], []
        self.years = set()
        self.selected = {tile.id:tile for tile in _download_job.tiles} if continuing_download else {}
        # The area is kept in map coordinates (PL-1992), so it survives pan and zoom.
        self.clip = _download_job.clip if continuing_download else None
        self.clip_pending = self.clip_partial = self.catalogue_failed = False
        if continuing_download:
            context.window_manager.laz_map_mode = 'AREA' if self.clip else 'TILES'
        self.sizes = {}
        self.size_futures = {}
        self.hover = None
        self.status = ''
        self.images = []
        self.image_bounds = None
        self.map_topographic = False
        self.image_shader = None
        self.map_failed = False
        self.tiles_bounds = None
        self.close_requested = False
        self.pan = self.drag = None
        self.cursor = (0,0)
        self.map_future = self.search_future = None
        self.layer_future = service.POOL.submit(service.layers)
        self.layer_names = []
        self.layer_errors = []
        self.tile_futures = []
        self.filters = None
        self.ortho = context.window_manager.laz_map_ortho
        # Compare names: they contain a hash of the URL, and the folder can change.
        self.installed_names = {re.split(r'[\\/]',str(c.get('source_laz','')))[-1]
                                for c in context.scene.collection.children_recursive}
        self.cached_names = cached_cloud_names()
        self.scene_crs = context.scene.get('laz_geoportal_crs','')
        self.scene_height_crs = context.scene.get('laz_geoportal_height_crs',service.EVRF if self.scene_crs else '')
        self.unknown_crs = 'laz_global_origin_x' in context.scene and not self.scene_crs
        self.timer = context.window_manager.event_timer_add(.06, window=context.window)
        self.handle = bpy.types.SpaceView3D.draw_handler_add(self.draw_map, (), 'WINDOW', 'POST_PIXEL')
        self.deadline = 0
        context.window_manager.modal_handler_add(self)
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def schedule(self):
        self.deadline = time.monotonic()+.22
        self.hover = None
        self.tiles = []
        self.visible = []
        self.years.clear()
        self.tiles_bounds = None
        self.map_failed = False
        self.status = ('Wczytywanie mapy…','Loading map…')
        for future in self.tile_futures:
            future.cancel()
        self.tile_futures.clear()
        if self.map_future:
            self.map_future.cancel()
            self.map_future = None

    def bounds(self):
        e,n = self.center
        w,h = self.width*self.scale/2,self.height*self.scale/2
        return (e-w,n-h,e+w,n+h)

    def pixel(self, p):
        return ((p[0]-self.center[0])/self.scale+self.width/2,
                (p[1]-self.center[1])/self.scale+self.height/2)

    def world(self,x,y):
        return (self.center[0]+(x-self.width/2)*self.scale,
                self.center[1]+(y-self.height/2)*self.scale)

    def go_to(self,result):
        self.center = result[1:]
        self.scale = max(1.5, 5500/max(1,self.width))
        self.results = []
        self.schedule()

    def select_hint(self):
        if self.wm.laz_map_mode=='AREA':
            return ('Narysuj prostokąt na mapie','Draw a rectangle on the map')
        return ('Zaznacz arkusze na mapie','Select tiles on the map')

    def clear_selection(self):
        self.selected.clear()
        self.clip = None
        self.clip_pending = False

    def select_area(self,wm):
        """Choose one consistent survey (year and CRS) that best covers the area."""
        self.selected.clear()
        self.clip_partial = False
        # Complete coverage comes first, then the latest year. The latest year is
        # looked up in the area, because the view can contain newer scans elsewhere.
        pool = self.quality_tiles(wm) if wm.laz_map_year=='AUTO' else self.filtered(wm)
        surveys = {}
        for tile in pool:
            if (tile.overlaps(self.clip) and tile.height_crs in (service.EVRF,service.KRON)
                    and (tile.crs=='PL-1992' or tile.crs.startswith('PL-2000:S'))
                    and (not self.scene_crs or tile.crs==self.scene_crs)
                    and (not self.scene_height_crs or tile.height_crs==self.scene_height_crs)):
                surveys.setdefault((tile.year,tile.crs,tile.height_crs),[]).append(tile)
        e,n,E,N = self.clip
        samples = {(e+(E-e)*(i+.5)/12,n+(N-n)*(j+.5)/12) for i in range(12) for j in range(12)}
        def rank(tiles):
            covered = sum(any(t.contains(p) for t in tiles) for p in samples)
            density,year = max(t.density for t in tiles),tiles[0].year
            order = (density,year) if wm.laz_map_highest and wm.laz_map_year=='ALL' else (year,density)
            return (covered,*order,tiles[0].height_crs==service.EVRF)
        chosen,missing = [],set(samples)
        for tile in sorted(max(surveys.values(),key=rank,default=[]),key=lambda t:(t.density,t.date),reverse=True):
            covered = {p for p in missing if tile.contains(p)}
            # Skip a second scan of the same place, unless it fills a gap.
            if covered or not any(tile.contains(old.center) or old.contains(tile.center) for old in chosen):
                chosen.append(tile)
                missing -= covered
        self.clip_partial = bool(missing)
        # Tiles already in the scene count as coverage but are not imported again.
        self.selected.update((t.id,t) for t in chosen if t.path_name not in self.installed_names)
        if not self.catalogue_failed:
            self.status = self.select_hint() if self.selected else ('Brak nowych skanów w wycinku','No new scans in this area')

    def has_crop(self,tile):
        return any(name.startswith(Path(tile.path_name).stem+'_clip_') for name in self.installed_names)

    def quality_tiles(self,wm):
        density = float(getattr(wm,'laz_map_density','0') or '0')
        height = getattr(wm,'laz_map_height','ANY') or 'ANY'
        return [t for t in self.tiles if t.density>=density and (height=='ANY' or t.height_crs==height)]

    def available_years(self,wm):
        return {t.year for t in self.quality_tiles(wm)}

    def filtered(self,wm):
        year = wm.laz_map_year
        tiles = self.quality_tiles(wm)
        if year == 'AUTO' and tiles:
            year = max(t.year for t in tiles)
        if year == 'ALL':
            tiles = [t for t in tiles if t.year.isdigit() and wm.laz_map_start <= int(t.year) <= wm.laz_map_end]
        else:
            tiles = [t for t in tiles if t.year == year]
        return sorted(tiles,key=lambda t:(t.density,t.date,t.height_crs==service.EVRF) if wm.laz_map_highest and year=='ALL' else (t.date,t.density,t.height_crs==service.EVRF))

    def block_reason(self,context):
        tiles = list(self.selected.values())
        if _download_job:
            return tr('Pobieranie w toku','Download in progress')
        if not tiles:
            return tr('Zaznacz arkusze','Select tiles')
        if not bpy.app.online_access:
            return tr('Dostęp do internetu wyłączony','Online access disabled')
        if self.unknown_crs:
            return tr('Nieznany układ sceny. Użyj nowej sceny.','Unknown scene CRS. Use a new scene.')
        crs = {t.crs for t in tiles}
        if len(crs)>1 or (self.scene_crs and crs and crs != {self.scene_crs}):
            return tr('Różne układy współrzędnych','Different coordinate systems')
        if crs and ('' in crs or any(c != 'PL-1992' and not c.startswith('PL-2000:S') for c in crs)):
            return tr('Nieobsługiwany układ','Unsupported coordinate system')
        heights = {t.height_crs for t in tiles}
        if len(heights)>1 or (self.scene_height_crs and heights!={self.scene_height_crs}):
            return tr('Różne układy wysokościowe','Different vertical datums')
        if not heights.issubset({service.EVRF,service.KRON}):
            return tr('Nieobsługiwany układ wysokościowy','Unsupported vertical datum')
        if len({t.year for t in tiles})>1 and not context.window_manager.laz_map_mix:
            return tr('Potwierdź łączenie roczników','Confirm mixing scan years')
        return ''

    def refresh(self, context):
        wm = context.window_manager
        if not bpy.app.online_access:
            self.status = ('Dostęp do internetu wyłączony','Online access disabled')
            return
        if self.layer_future and self.layer_future.done():
            try:
                self.layer_names,self.layer_errors = self.layer_future.result()
                self.schedule()
            except Exception:
                self.layer_errors = list(service.WFS_SOURCES)
                self.status = ('Brak połączenia WFS','WFS unavailable')
            self.layer_future = None
        filters = (wm.laz_map_year, wm.laz_map_density, wm.laz_map_start, wm.laz_map_end, wm.laz_map_highest, wm.laz_map_height)
        # Keep the old filters during a download, so the selection updates afterwards.
        if filters != self.filters and not _download_job:
            if self.clip:
                self.selected.clear()
                self.clip_pending = True
            elif self.filters is not None and self.tiles:
                old = list(self.selected.values())
                self.selected.clear()
                available = self.filtered(wm)
                for tile in old:
                    matches = [t for t in available if t.contains(tile.center) and t.path_name not in self.installed_names]
                    if matches:
                        t = matches[-1]
                        self.selected[t.id] = t
            self.filters = filters
        if wm.laz_map_ortho != self.ortho:
            self.ortho = wm.laz_map_ortho
            self.schedule()
        if self.deadline is not None and time.monotonic() >= self.deadline and self.width>1 and not self.pan:
            self.deadline = None
            b = self.bounds()
            ratio = min(1, 1500/max(self.width,self.height))
            self.map_future = service.POOL.submit(service.map_image,b,(max(1,int(self.width*ratio)),max(1,int(self.height*ratio))),self.ortho and max(b[2]-b[0],b[3]-b[1])<60000,_cache/'maps')
            self.pending_bounds = b
            self.tiles = []
            if max(b[2]-b[0],b[3]-b[1]) <= 24000:
                self.tile_futures = [service.POOL.submit(service.fetch_source,source,b) for source in self.layer_names]
                self.status = ('Wczytywanie arkuszy…','Loading tiles…') if self.tile_futures else ('Brak połączenia WFS — odśwież','WFS unavailable — refresh')
                if not self.tile_futures:
                    self.tiles_bounds=b
            else:
                self.tiles_bounds = b
                self.status = ('Przybliż, aby zobaczyć arkusze','Zoom in to see tiles')
        if self.map_future and self.map_future.done():
            try:
                raster = self.map_future.result()
                new_images = []
                try:
                    for path,bounds in raster.images:
                        new_image = bpy.data.images.load(str(path),check_existing=False)
                        new_image.colorspace_settings.name = 'sRGB'
                        new_image.alpha_mode = 'STRAIGHT'
                        new_images.append((new_image,bounds))
                except Exception:
                    for image,_ in new_images:
                        bpy.data.images.remove(image)
                    raise
                old_images = self.images
                self.images = new_images
                self.image_bounds = raster.bounds
                self.map_topographic = raster.topographic
                for image,_ in old_images:
                    bpy.data.images.remove(image)
                self.map_failed = raster.partial
                if raster.partial:
                    self.status = ('Część mapy niedostępna — odśwież','Some map tiles unavailable — refresh')
            except Exception as exc:
                print('Geoportal basemap:',exc)
                self.map_failed = True
                self.status = ('Mapa niedostępna — odśwież','Map unavailable — refresh')
            self.map_future = None
        if self.tile_futures and all(f.done() for f in self.tile_futures):
            failed = 0
            for f in self.tile_futures:
                try:
                    self.tiles.extend(f.result())
                except Exception as exc:
                    print('Geoportal WFS:',exc)
                    failed += 1
            self.tile_futures.clear()
            self.tiles_bounds = self.pending_bounds
            self.years = {t.year for t in self.tiles}
            self.catalogue_failed = bool(failed or self.layer_errors)
            if not self.map_failed:
                self.status = (('Część roczników niedostępna — odśwież','Some years unavailable — refresh') if self.catalogue_failed else
                               self.select_hint() if self.tiles else
                               ('Brak danych w tym widoku','No data in this view'))
        self.visible = self.filtered(wm)
        if self.clip_pending and self.tiles and self.tiles_bounds and not _download_job:
            e,n,E,N = self.tiles_bounds
            if e<=self.clip[0] and n<=self.clip[1] and self.clip[2]<=E and self.clip[3]<=N:
                self.clip_pending = False
                self.select_area(wm)
        if not _download_job:
            for key, future in list(self.size_futures.items()):
                if future.done():
                    try:
                        self.sizes[key] = future.result()
                    except Exception:
                        self.sizes[key] = None
                    del self.size_futures[key]
                elif key not in self.selected and future.cancel():
                    del self.size_futures[key]
            if not self.tile_futures and not self.map_future:
                for key,tile in self.selected.items():
                    if key not in self.sizes and key not in self.size_futures and len(self.size_futures)<3:
                        self.size_futures[key]=service.POOL.submit(service.remote_size,tile,cloud_folder())
        if self.search_future and self.search_future.done():
            try:
                self.results = self.search_future.result()
                if len(self.results)==1:
                    self.go_to(self.results[0])
                elif not self.results:
                    self.status = ('Brak wyników','No results')
                else:
                    self.status = ('Wybierz lokalizację','Choose location')
            except Exception as exc:
                print('Geoportal search:',exc)
                self.status = ('Wyszukiwanie niedostępne','Search unavailable')
            self.search_future = None

    def modal(self, context, event):
        if _active is not self:
            return {'FINISHED'}
        if self.close_requested or context.scene.as_pointer()!=self.scene_id or not any(a.as_pointer()==self.area_id for a in self.window.screen.areas) or self.area.type != 'VIEW_3D':
            self.finish(context)
            return {'FINISHED'}
        region = next((r for r in self.area.regions if r.type=='WINDOW'),None)
        if not region:
            self.finish(context)
            return {'CANCELLED'}
        # WINDOW includes the overlapping N panel. The panel is drawn above
        # the map by Blender; its region still receives its normal events.
        if (self.width,self.height)!=(region.width,region.height):
            self.width,self.height=region.width,region.height
            self.schedule()
        if event.type=='TIMER':
            # Animate the indicator while work is pending without forcing
            # constant GPU redraws of an idle map or a large background scene.
            before = (self.filters,self.ortho,self.status)
            pending = bool(self.loading() or self.search_future or self.size_futures)
            self.refresh(context)
            if pending or self.loading() or self.search_future or self.size_futures or before!=(self.filters,self.ortho,self.status):
                self.area.tag_redraw()
            return {'PASS_THROUGH'}
        x,y = event.mouse_x-region.x,event.mouse_y-region.y
        inside = 0<=x<self.width and 0<=y<region.height
        for other in self.area.regions:
            if other.type != 'WINDOW' and other.width>1 and other.height>1:
                if other.x<=event.mouse_x<other.x+other.width and other.y<=event.mouse_y<other.y+other.height:
                    inside=False
                    break
        # The sidebar and other Blender editors retain their normal event handling.
        if event.type=='ESC' and event.value=='PRESS' and inside:
            self.finish(context)
            return {'CANCELLED'}
        if not inside and not self.pan and not self.drag:
            if event.type=='MOUSEMOVE':
                self.hover=None
            return {'PASS_THROUGH'}
        if _download_job and event.type not in {'MOUSEMOVE','MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE','TRACKPADPAN','TRACKPADZOOM'}:
            return {'RUNNING_MODAL'} if inside else {'PASS_THROUGH'}
        area_mode = context.window_manager.laz_map_mode=='AREA'
        if event.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE','TRACKPADZOOM'}:
            before = self.world(x,y)
            if event.type=='TRACKPADZOOM':
                delta = event.mouse_prev_x-event.mouse_x+event.mouse_prev_y-event.mouse_y
                factor = min(2,max(.5,1-delta/300))
            else:
                factor = .75 if event.type=='WHEELUPMOUSE' else 1/.75
            self.scale = min(1800,max(.35,self.scale*factor))
            after = self.world(x,y)
            self.center = tuple(a+b-c for a,b,c in zip(self.center,before,after))
            self.schedule()
        elif event.type=='TRACKPADPAN':
            # Laptops, notably Macs, often have no middle mouse button.
            self.center = (self.center[0]-(event.mouse_x-event.mouse_prev_x)*self.scale,
                           self.center[1]-(event.mouse_y-event.mouse_prev_y)*self.scale)
            self.schedule()
        elif event.type=='MIDDLEMOUSE':
            self.pan = (x,y) if event.value=='PRESS' else None
            if not self.pan:
                self.schedule()
        elif event.type=='MOUSEMOVE':
            self.cursor=(x,y)
            if self.pan:
                self.center = (self.center[0]-(x-self.pan[0])*self.scale,self.center[1]-(y-self.pan[1])*self.scale)
                self.pan=(x,y)
                self.schedule()
            else:
                self.hover = next((t for t in reversed(self.visible) if t.contains(self.world(x,y))),None)
        elif event.type=='LEFTMOUSE':
            if event.value=='PRESS':
                self.drag=(x,y)
                self.cursor=(x,y)
            elif self.drag:
                a,b=self.drag
                self.drag=None
                if area_mode:
                    if abs(x-a)>=5 and abs(y-b)>=5:
                        (e,n),(E,N) = self.world(min(a,x),min(b,y)),self.world(max(a,x),max(b,y))
                        view = self.bounds()
                        self.clip = (max(e,view[0]),max(n,view[1]),min(E,view[2]),min(N,view[3]))
                        self.selected.clear()
                        self.clip_pending = True
                        if not self.tiles and not self.loading():
                            self.status = ('Brak skanów — przybliż lub przesuń mapę','No scans — zoom in or move the map')
                elif math.hypot(x-a,y-b)<5:
                    t=next((t for t in reversed(self.visible) if t.contains(self.world(x,y))),None)
                    if t and t.path_name not in self.installed_names:
                        if t.id in self.selected:
                            del self.selected[t.id]
                        else:
                            for key,old in list(self.selected.items()):
                                if t.contains(old.center) or old.contains(t.center):
                                    del self.selected[key]
                            self.selected[t.id]=t
                else:
                    candidates = [t for t in self.visible if not any(other.contains(t.center) for other in self.visible[self.visible.index(t)+1:])]
                    for t in candidates:
                        px,py=self.pixel(t.center)
                        if min(a,x)<=px<=max(a,x) and min(b,y)<=py<=max(b,y) and t.path_name not in self.installed_names:
                            self.selected[t.id]=t
        elif event.type=='A' and event.value=='PRESS':
            if event.alt:
                self.clear_selection()
            elif not area_mode:
                for t in reversed(self.visible):
                    if t.path_name not in self.installed_names and not any(other.contains(t.center) for other in self.selected.values()):
                        self.selected[t.id]=t
        self.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def finish(self, context):
        global _active
        if _active is not self:
            return
        if (self.center,self.scale)!=DEFAULT_VIEW:
            scene = next((s for s in bpy.data.scenes if s.as_pointer()==self.scene_id),None)
            if scene and scene.is_editable:
                scene['laz_map_center'] = list(self.center)
                scene['laz_map_scale'] = self.scale
            save_settings(view=[*self.center,self.scale])
        self.close_requested = True
        for f in [self.map_future,self.search_future,self.layer_future,*self.tile_futures,*self.size_futures.values()]:
            if f:
                f.cancel()
        bpy.types.SpaceView3D.draw_handler_remove(self.handle,'WINDOW')
        self.wm.event_timer_remove(self.timer)
        for image,_ in self.images:
            bpy.data.images.remove(image)
        self.images.clear()
        try:
            for name,value in self.space_flags.items():
                setattr(self.space,name,value)
            self.area.tag_redraw()
        except ReferenceError:
            pass
        _active=None

    def loading(self):
        map_pending = self.deadline is not None or self.map_future is not None
        tiles_pending = bool(self.layer_future or self.tile_futures)
        if map_pending:
            return tr('Wczytywanie mapy…','Loading map…')
        if tiles_pending:
            return tr('Wczytywanie granic arkuszy…','Loading tile boundaries…')
        return ''

    def draw_map(self):
        context = bpy.context
        if not context.area or context.area.as_pointer()!=self.area_id or not context.region:
            return
        w,h = context.region.width,context.region.height
        if w<2 or h<2:
            return
        shader = gpu.shader.from_builtin('UNIFORM_COLOR')
        projection = Matrix(((2/w,0,0,-1),(0,2/h,0,-1),(0,0,-1,0),(0,0,0,1)))
        texts = []
        def shape(vertices,color):
            if vertices:
                shader.bind()
                shader.uniform_float('color',color)
                batch_for_shader(shader,'TRIS',{'pos':vertices}).draw(shader)

        def rect(x,y,X,Y,color):
            shape([(x,y),(X,y),(X,Y),(x,y),(X,Y),(x,Y)],color)

        def text(x,y,string,size=13):
            texts.append((x,y,string,size))

        def pixel(p):
            return ((p[0]-self.center[0])/self.scale+w/2,
                    (p[1]-self.center[1])/self.scale+h/2)

        def draw_raster():
            if not self.images or not self.image_bounds:
                return
            e,n,E,N = self.image_bounds
            if self.loading() and not .3 <= (E-e)/(w*self.scale) <= 3:
                return
            if self.image_shader is None:
                interface = gpu.types.GPUStageInterfaceInfo('laz_map_uv')
                interface.smooth('VEC2','uv')
                info = gpu.types.GPUShaderCreateInfo()
                info.sampler(0,'FLOAT_2D','mapImage')
                info.vertex_in(0,'VEC2','pos')
                info.vertex_in(1,'VEC2','texCoord')
                info.vertex_out(interface)
                info.fragment_out(0,'VEC4','fragColor')
                info.vertex_source('void main(){ uv=texCoord; gl_Position=vec4(pos,0.0,1.0); }')
                # The official topographic tiles have transparent background.
                # Composite onto a light map colour, keeping the mask opaque
                # so the 3D framebuffer never appears through the map.
                info.fragment_source('void main(){ vec4 c=texture(mapImage,uv); fragColor=vec4(mix(vec3(0.92),c.rgb,c.a),1.0); }')
                self.image_shader = gpu.shader.create_from_info(info)
            for image,(e,n,E,N) in self.images:
                x,y = pixel((e,n))
                X,Y = pixel((E,N))
                a,b,A,B = max(0,x),max(0,y),min(w,X),min(h,Y)
                if A<=a or B<=b:
                    continue
                positions = [(2*px/w-1,2*py/h-1) for px,py in [(a,b),(A,b),(A,B),(a,B)]]
                uvs = [((px-x)/(X-x),(py-y)/(Y-y)) for px,py in [(a,b),(A,b),(A,B),(a,B)]]
                texture = gpu.texture.from_image(image)
                self.image_shader.bind()
                self.image_shader.uniform_sampler('mapImage',texture)
                batch_for_shader(self.image_shader,'TRIS',{'pos':positions,'texCoord':uvs},
                                 indices=((0,1,2),(0,2,3))).draw(self.image_shader)

        def draw_tiles():
            # Fills are rendered first. Triangles make the line thickness
            # independent of Vulkan/OpenGL line rasterization and depth state.
            fills, strokes, highlights = {}, {}, []
            tiles = {**{t.id:t for t in self.visible},**self.selected}
            for tile in tiles.values():
                poly = [pixel(p) for p in tile.polygon]
                if max(p[0] for p in poly)<0 or min(p[0] for p in poly)>w or max(p[1] for p in poly)<0 or min(p[1] for p in poly)>h:
                    continue
                chosen = tile.id in self.selected
                installed = tile.path_name in self.installed_names
                cached = tile.path_name in self.cached_names
                color = (.24,.65,1,1) if chosen else (.22,.8,.42,1) if installed or cached else (.87,.89,.92,1)
                if chosen or installed:
                    fill = (*color[:3],.12 if chosen and self.clip else .38)
                    vectors = [Vector((x,y,0)) for x,y in open_ring(poly)]
                    if len(vectors)>=3:
                        triangles = tessellate_polygon([vectors])
                        for tri in triangles:
                            # Blender 5.2 returns vertex indices; older builds
                            # returned the vectors themselves.
                            points = [vectors[v] if isinstance(v,int) else v for v in tri]
                            fills.setdefault(fill,[]).extend((v.x,v.y) for v in points)
                    px,py = pixel(tile.center)
                    if 0<=px<=w and 0<=py<=h:
                        text(px-16,py,('✓ ' if installed else '')+tile.year)
                priority = 1 if chosen or installed or cached else 0
                strokes.setdefault((priority,color),[]).extend(stroke_triangles(poly,1.8,closed=True))
                if chosen or tile is self.hover:
                    highlights.extend(stroke_triangles(poly,2.4,closed=True))
            for color,vertices in fills.items():
                shape(vertices,color)
            # Draw every dark border and then every light border. Adjacent
            # tiles can share edges without covering one another's outlines.
            borders = []
            for tile in tiles.values():
                poly = [pixel(p) for p in tile.polygon]
                if max(p[0] for p in poly)>=0 and min(p[0] for p in poly)<=w and max(p[1] for p in poly)>=0 and min(p[1] for p in poly)<=h:
                    borders.extend(stroke_triangles(poly,3.4,closed=True))
            shape(borders,(.12,.15,.19,1))
            for (_,color),vertices in sorted(strokes.items()):
                shape(vertices,color)
            shape(highlights,(.8,.91,1,1))

        def draw_spinner(message):
            # Centre the indicator in the unobstructed part of the full map.
            sidebar = next((r for r in context.area.regions if r.type=='UI' and r.width>1),None)
            visible_width = w
            if sidebar and context.region.x<sidebar.x<context.region.x+w:
                visible_width = sidebar.x-context.region.x
            cx,cy = visible_width/2,h/2
            blf.size(0,14)
            bw = max(230,blf.dimensions(0,message)[0]+42)
            rect(cx-bw/2,cy-66,cx+bw/2,cy+54,(.055,.065,.08,.92))
            phase = int(time.monotonic()*15)%12
            for i in range(12):
                angle = math.tau*i/12
                a = (cx+19*math.cos(angle),cy+9+19*math.sin(angle))
                b = (cx+27*math.cos(angle),cy+9+27*math.sin(angle))
                alpha = .18+.82*(1-((phase-i)%12)/12)
                shape(stroke_triangles([a,b],3.5),(.86,.93,1,alpha))
            texts.append((cx-blf.dimensions(0,message)[0]/2,cy-40,message,14))

        old_blend = gpu.state.blend_get()
        old_depth = gpu.state.depth_test_get()
        old_mask = gpu.state.depth_mask_get()
        gpu.state.depth_test_set('NONE')
        gpu.state.depth_mask_set(False)
        gpu.state.face_culling_set('NONE')
        try:
            with gpu.matrix.push_pop(),gpu.matrix.push_pop_projection():
                gpu.matrix.load_matrix(Matrix.Identity(4))
                gpu.matrix.load_projection_matrix(projection)
                gpu.state.blend_set('NONE')
                rect(0,0,w,h,(.92,.92,.92,1) if self.map_topographic and not self.loading() else (.12,.13,.14,1))
                draw_raster()
                gpu.state.blend_set('ALPHA')
                rect(0,0,w,h,(.08,.10,.13,.10))
                pending = self.loading()
                if not pending and not self.map_failed and self.image_bounds==self.tiles_bounds and self.image_bounds:
                    draw_tiles()
                if self.clip:
                    (x,y),(X,Y) = pixel(self.clip[:2]),pixel(self.clip[2:])
                    rect(x,y,X,Y,(.25,.60,1,.30))
                    shape(stroke_triangles([(x,y),(X,y),(X,Y),(x,Y)],2.4,closed=True),(1,.72,.2,1))
                if self.drag:
                    x,y=self.drag
                    X,Y=self.cursor
                    rect(min(x,X),min(y,Y),max(x,X),max(y,Y),(.25,.60,1,.18))
                    shape(stroke_triangles([(x,y),(X,y),(X,Y),(x,Y)],1.5,closed=True),(.3,.7,1,1))
                rect(0,0,w,31,(.09,.10,.11,.95))
                text(10,10,tr('Przeciągnij: narysuj wycinek  •  MMB: przesuń  •  Kółko: zoom  •  Esc: wróć',
                              'Drag: draw area  •  MMB: pan  •  Wheel: zoom  •  Esc: back') if self.wm.laz_map_mode=='AREA' else tr('LPM / przeciągnij: zaznacz  •  MMB: przesuń  •  Kółko: zoom  •  Esc: wróć',
                              'Click / drag: select  •  MMB: pan  •  Wheel: zoom  •  Esc: back'),12)
                rect(0,h-30,w,h,(.09,.10,.11,.95))
                text(190,h-20,'Geoportal  /  LIDAR · '+status_text(self.status),13)
                # Keep the legend and attribution clear of the sidebar.
                sidebar = next((r for r in context.area.regions if r.type=='UI' and r.width>1),None)
                visible_width = sidebar.x-context.region.x if sidebar and context.region.x<sidebar.x<context.region.x+w else w
                text(max(10,visible_width-105),h-20,'© GUGiK',12)
                length=10**math.floor(math.log10(max(1,100*self.scale)))
                rect(8,38,24+max(55,length/self.scale),68,(.09,.10,.11,.80))
                shape(stroke_triangles([(16,45),(16+length/self.scale,45)],1.5),(1,1,1,1))
                text(16,51,f'{length/1000:g} km' if length>=1000 else f'{length:g} m',12)
                if visible_width>420:
                    legend=tr('Niebieski: wybór • zielony: pobrany','Blue: selected • green: downloaded')
                    blf.size(0,12)
                    legend_width=blf.dimensions(0,legend)[0]
                    lx=max(130,visible_width-legend_width-15)
                    rect(lx-7,37,lx+legend_width+7,63,(.09,.10,.11,.80))
                    text(lx,45,legend,12)
                if pending:
                    draw_spinner(pending)
                # BLF can change GPU state. Draw all labels after all geometry.
                for x,y,string,size in texts:
                    blf.size(0,size)
                    blf.color(0,1,1,1,1)
                    blf.position(0,x,y,0)
                    blf.draw(0,string)
        finally:
            gpu.state.depth_mask_set(old_mask)
            gpu.state.depth_test_set(old_depth)
            gpu.state.blend_set(old_blend)


CLASSES=(LAZ_OT_open_cloud_folder,LAZ_OT_map_action,LAZ_OT_geoportal)

def register(folder):
    global _cache, _settings
    _cache=Path(folder)/'geoportal'
    _settings=read_preferences(_cache/'settings.json')
    wm=bpy.types.WindowManager
    wm.laz_map_folder=StringProperty(name='Download folder',subtype='DIR_PATH',get=get_folder,set=set_folder,
        description='Folder for LAZ files downloaded from Geoportal. Leave empty to use the default folder')
    wm.laz_map_mode=EnumProperty(name='Selection mode',items=[
        ('TILES','Whole tiles','Click or drag to select whole map tiles'),
        ('AREA','Area','Draw a rectangle, also across several tiles, and keep only the points inside it')],
        default='TILES',update=mode_changed)
    wm.laz_map_keep_full=BoolProperty(name='Keep whole tiles',
        description='Keep the complete tiles on disk, so that another area can be cropped without downloading them again',
        get=lambda _wm:bool(_settings.get('keep_full')),set=lambda _wm,value:save_settings(keep_full=bool(value)))
    wm.laz_map_address=StringProperty(name='Address',default='',update=address_changed)
    wm.laz_map_requested_year=StringProperty(default='AUTO',options={'HIDDEN','SKIP_SAVE'})
    wm.laz_map_year=EnumProperty(name='Year',items=year_items,update=year_changed)
    wm.laz_map_density=EnumProperty(name='Density',items=[
        ('0','Any',''),('4','4+ pts/m²',''),('8','8+ pts/m²',''),
        ('12','12+ pts/m²',''),('16','16+ pts/m²','')],default='0')
    wm.laz_map_height=EnumProperty(name='Height datum',items=[
        ('ANY','Any datum',''),(service.EVRF,service.EVRF,''),(service.KRON,service.KRON,'')],default='ANY')
    wm.laz_map_start=IntProperty(name='From',default=2010,min=2000,max=2100)
    wm.laz_map_end=IntProperty(name='To',default=2030,min=2000,max=2100)
    wm.laz_map_highest=BoolProperty(default=False)
    wm.laz_map_mix=BoolProperty(default=False)
    wm.laz_map_help=BoolProperty(default=False)
    wm.laz_map_ortho=BoolProperty(default=True)
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_pre.append(cancel_for_file_load)

def unregister():
    cancel_for_file_load(None)
    if cancel_for_file_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(cancel_for_file_load)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    for name in ('address','year','requested_year','density','height','start','end','highest','mix','help','ortho',
                 'folder','mode','keep_full'):
        delattr(bpy.types.WindowManager,'laz_map_'+name)


def map_active(context):
    return bool(_active and context.area and context.area.as_pointer()==_active.area_id)
