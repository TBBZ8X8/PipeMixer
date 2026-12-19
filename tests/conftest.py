"""Stub hardware/audio libraries that may be missing on CI machines."""
import sys
import types

for name in ("rtmidi", "pulsectl"):
    try:
        __import__(name)
    except Exception:
        sys.modules[name] = types.ModuleType(name)
