"""KiCad's Python module, loaded when it is first used: what needs no board works without KiCad too."""
from __future__ import annotations

from typing import Any


class _Later:
    """Stands for a module that is imported when something of it is first asked for, and only then can be missing."""

    def __getattr__(self, name: str) -> Any:
        """Return what the module calls name, and keep it: the next time nothing is looked up."""
        import pcbnew
        value = getattr(pcbnew, name)
        setattr(self, name, value)
        return value


pcbnew: Any = _Later()
