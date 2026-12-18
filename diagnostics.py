# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a shareable diagnostic log from selected events, not the raw session log."""

import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

MAX_ISSUE_URL = 5500


class ImportFailure(RuntimeError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


class SessionDiagnostics:
    def __init__(self, report_path):
        self.report_path = report_path
        self.events = []
        self.failure_seen = False

    def record(self, message):
        self.events.append(f"{datetime.now():%H:%M:%S} {message}")

    def failure(self, operation, error):
        self.failure_seen = True
        item = f"{operation}: {type(error).__name__}"
        if isinstance(error, ImportFailure):
            item += f" ({error.reason})"
        if isinstance(error, OSError) and isinstance(error.errno, int):
            item += f" (errno {error.errno})"

        addon_path = Path(__file__).parent / "__init__.py"
        frames = [
            f"{frame.name}:{frame.lineno}"
            for frame in traceback.extract_tb(error.__traceback__)
            if Path(frame.filename) == addon_path
        ]
        if frames:
            item += f" at {' > '.join(frames)}"
        self.record(item)

    def save(self, environment):
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(
            "LAZ Importer diagnostic report\n" + environment + "\n\n"
            + "\n".join(self.events) + "\n",
            encoding="utf-8",
        )

    def issue_url(self, url, body, include_log):
        def draft(content):
            return f"{url}?{urlencode({'title': '[Bug] ', 'body': content})}"

        if not include_log or not self.events:
            return draft(body)

        heading = "\n\n## Session log / Log sesji\n\n"
        excerpt = []
        for event in reversed(self.events):
            candidate = [event, *excerpt]
            omitted = len(candidate) < len(self.events)
            note = "... earlier events omitted ...\n" if omitted else ""
            section = heading + "    " + "\n    ".join((note + "\n".join(candidate)).splitlines())
            if len(draft(body + section)) > MAX_ISSUE_URL:
                break
            excerpt = candidate

        omitted = len(excerpt) < len(self.events)
        note = "... earlier events omitted ...\n" if omitted else ""
        section = heading + "    " + "\n    ".join((note + "\n".join(excerpt)).splitlines())
        return draft(body + section)
