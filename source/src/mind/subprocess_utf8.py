"""Windows subprocess text-decoding guard.

Ensure subprocess text mode uses UTF-8 instead of the process code page on
Windows. This avoids background reader-thread UnicodeDecodeError crashes when
child processes emit UTF-8 output with characters outside cp1251/cp866.
"""

from __future__ import annotations

import os


def patch_subprocess_text_encoding() -> None:
    """Monkey-patch subprocess.run/Popen text mode to default to UTF-8.

    Safe to call multiple times; subsequent calls are no-ops.
    """
    if os.name != "nt":
        return

    import subprocess as _sp

    if getattr(_sp, "_koan_utf8_patch_applied", False):
        return

    _orig_run = _sp.run
    _orig_init = _sp.Popen.__init__

    def _utf8_run(*args, **kwargs):
        if kwargs.get("text") or kwargs.get("universal_newlines"):
            kwargs.setdefault("encoding", "utf-8")
            kwargs.setdefault("errors", "replace")
        return _orig_run(*args, **kwargs)

    def _utf8_popen_init(self, *args, **kwargs):
        if kwargs.get("text") or kwargs.get("universal_newlines"):
            kwargs.setdefault("encoding", "utf-8")
            kwargs.setdefault("errors", "replace")
        _orig_init(self, *args, **kwargs)

    _sp.run = _utf8_run
    _sp.Popen.__init__ = _utf8_popen_init
    _sp._koan_utf8_patch_applied = True
