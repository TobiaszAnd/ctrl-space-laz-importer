# SPDX-License-Identifier: GPL-3.0-or-later
"""Flushed breadcrumbs for correlating native Blender crashes with LAZ changes."""
import logging
import time
from itertools import count

_logger = logging.getLogger(__name__)
_sequence = count(1)
_pending = None
_last_heartbeat = 0.0


def event(message, *args):
    sequence = next(_sequence)
    _logger.info('LOD TRACE #%06d %s', sequence, message % args if args else message)
    return sequence


def tagged(operation, uid):
    global _pending
    _pending = event('DEPSGRAPH TAG operation=%s uid=%s', operation, uid)


def graph_post(scene, depsgraph):
    global _pending
    if _pending is not None:
        event('DEPSGRAPH POST through=#%06d frame=%d mode=%s', _pending, scene.frame_current, depsgraph.mode)
        _pending = None


def heartbeat(mode, jobs):
    global _last_heartbeat
    now = time.monotonic()
    if now - _last_heartbeat >= 15:
        event('HEARTBEAT mode=%s jobs=%d pending_graph=%s', mode, jobs, _pending)
        _last_heartbeat = now
