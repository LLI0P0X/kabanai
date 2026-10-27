"""The event types the `projects` module owns (docs/09: `events.py` per module).

`MODULE` is the name the bus checks against `events.types.EVENT_OWNERS`, and
`EMITS` is this module's half of that registration: a module that emits a type
owned elsewhere is a programming defect the bus refuses, and a type listed here
that the module never emits is dead contract a test catches.
"""

from __future__ import annotations

MODULE = "projects"

EMITS = frozenset(
    {
        "workspace.created",
        "project.created",
        "project.settings_updated",
    }
)
