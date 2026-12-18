# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender UI and main-thread coordination for update checks and installation."""
import queue
import shutil
import threading
from pathlib import Path
import bpy
from bpy.types import Operator
from .branding import RELEASE, UPDATE_FEED_URL
from .translations import polish_locale
from .update_service import (available_update, download_package, read_preferences,
                             write_preferences)

_events = queue.Queue()
_current = None
_busy = False
_installing = False
_preferences = None
_active = False
_feed = UPDATE_FEED_URL

def tr(en, pl):
    return pl if polish_locale() else en

def configure(user_dir):
    global _preferences, _active
    _preferences = Path(user_dir) / "update_preferences.json"
    _active = True
    if not bpy.app.background and not bpy.app.timers.is_registered(startup_check):
        bpy.app.timers.register(startup_check, first_interval=2.0, persistent=True)

def shutdown():
    global _active, _current, _busy, _installing
    _active = False
    _current = None
    _busy = False
    _installing = False
    for callback in (startup_check, poll_events):
        if bpy.app.timers.is_registered(callback):
            bpy.app.timers.unregister(callback)
    while not _events.empty():
        try:
            kind, value, _manual = _events.get_nowait()
            if kind == "download" and value:
                shutil.rmtree(Path(value).parent, ignore_errors=True)
        except queue.Empty:
            break

def preferences():
    return read_preferences(_preferences)

def save_preferences(data):
    try:
        write_preferences(_preferences, data)
    except OSError as exc:
        print("Ctrl+Space update preferences:", exc)

def startup_check():
    if _active and not preferences().get("never"):
        start_check(False)
    return None

def start_check(manual):
    global _busy
    if not _active or _busy or not bpy.app.online_access:
        return
    _busy = True
    feed = _feed
    events = _events
    def worker():
        try:
            events.put(("check", available_update(feed, RELEASE), manual))
        except Exception as exc:
            print("Ctrl+Space update check unavailable:", exc)
            events.put(("check_failed", None, manual))
    threading.Thread(target=worker, daemon=True).start()
    if not bpy.app.timers.is_registered(poll_events):
        bpy.app.timers.register(poll_events, first_interval=0.2, persistent=True)

def start_download(update):
    global _busy, _installing
    if _busy or not bpy.app.online_access:
        return
    _busy = True
    _installing = True
    events = _events
    def worker():
        try:
            events.put(("download", str(download_package(update)), True))
        except Exception as exc:
            print("Ctrl+Space update download:", exc)
            events.put(("download", None, True))
    threading.Thread(target=worker, daemon=True).start()
    if not bpy.app.timers.is_registered(poll_events):
        bpy.app.timers.register(poll_events, first_interval=0.2, persistent=True)

def poll_events():
    global _busy, _current, _installing
    if not _active:
        return None
    try:
        kind, value, manual = _events.get_nowait()
    except queue.Empty:
        return 0.2 if _busy else None
    _busy = False
    if kind == "check":
        if value:
            _current = value
            prefs = preferences()
            if manual or prefs.get("skip") != value["version"]:
                windows = bpy.context.window_manager.windows
                if windows:
                    window = bpy.context.window or windows[0]
                    with bpy.context.temp_override(window=window):
                        bpy.ops.laz.update_available('INVOKE_DEFAULT')
        elif manual:
            windows = bpy.context.window_manager.windows
            if windows:
                def draw_current(menu, _context):
                    menu.layout.label(text=tr("The importer is up to date", "Importer jest aktualny"))
                with bpy.context.temp_override(window=windows[0]):
                    bpy.context.window_manager.popup_menu(draw_current, title=tr("Updates", "Aktualizacje"), icon='INFO')
    elif kind == "check_failed":
        pass
    elif kind == "download":
        _installing = False
        if value:
            archive = Path(value)
            try:
                # Install into the repository that currently owns this extension.
                repo = __package__.split(".")[1]
                result = bpy.ops.extensions.package_install_files(
                    'EXEC_DEFAULT', filepath=str(archive), repo=repo, enable_on_install=True)
                if 'FINISHED' not in result:
                    print("Ctrl+Space update installation was cancelled")
            except Exception as exc:
                print("Ctrl+Space update installation:", exc)
            finally:
                shutil.rmtree(archive.parent, ignore_errors=True)
    return None

class LAZ_OT_check_updates(Operator):
    bl_idname = "laz.check_updates"
    bl_label = "Check for updates"

    def invoke(self, context, _event):
        if not bpy.app.online_access and not bpy.app.online_access_override:
            return context.window_manager.invoke_props_dialog(self, width=450)
        return self.execute(context)

    def draw(self, _context):
        self.layout.label(text=tr("Allow Blender online access to check for updates?",
                                  "Zezwolić Blenderowi na dostęp do internetu?"))

    def execute(self, context):
        if not bpy.app.online_access and not bpy.app.online_access_override:
            context.preferences.system.use_online_access = True
        start_check(True)
        return {'FINISHED'}

class LAZ_OT_update_available(Operator):
    bl_idname = "laz.update_available"
    bl_label = "Importer update"

    def invoke(self, context, _event):
        if _current is None:
            return {'CANCELLED'}
        return context.window_manager.invoke_popup(self, width=460)

    def draw(self, _context):
        layout = self.layout
        if not _current:
            return
        layout.label(text=tr("New version: ", "Nowa wersja: ") + _current["version"], icon='INFO')
        notes = _current.get("notes", {})
        note = notes.get("pl" if polish_locale() else "en") or tr(
            "See the release notes for changes.", "Opis zmian znajdziesz w wydaniu.")
        # Blender labels do not wrap automatically.
        import textwrap
        for line in textwrap.wrap(note, width=55):
            layout.label(text=line)
        layout.separator()
        layout.operator_context = 'INVOKE_DEFAULT'
        layout.operator("laz.update_action", text=tr("Update now", "Aktualizuj"),
                        icon='IMPORT').action = 'UPDATE'
        row = layout.row(align=True)
        row.operator("laz.update_action", text=tr("Skip version", "Pomiń wersję")).action = 'SKIP'
        row.operator("laz.update_action", text=tr("Never show again", "Nie pokazuj więcej")).action = 'NEVER'

    def execute(self, _context):
        return {'FINISHED'}

class LAZ_OT_update_action(Operator):
    bl_idname = "laz.update_action"
    bl_label = "Update action"
    action: bpy.props.EnumProperty(items=[
        ('UPDATE', "Update", ""), ('SKIP', "Skip", ""), ('NEVER', "Never", "")])

    def execute(self, _context):
        if not _current:
            return {'CANCELLED'}
        if self.action == 'UPDATE':
            start_download(dict(_current))
        else:
            prefs = preferences()
            if self.action == 'SKIP':
                prefs["skip"] = _current["version"]
            else:
                prefs["never"] = True
            save_preferences(prefs)
        return {'FINISHED'}

CLASSES = (LAZ_OT_check_updates, LAZ_OT_update_available, LAZ_OT_update_action)

