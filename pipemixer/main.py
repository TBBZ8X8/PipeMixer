import signal
import sys
import time

from pipemixer.midi.midi_engine import MidiEngine

try:
    from importlib.metadata import version as _version
    __version__ = _version("pipemixer")
except Exception:
    __version__ = "0.5.10"


def _line_buffered_logs() -> None:
    """Under systemd stdout is a pipe and Python block-buffers it, so log lines
    would only appear when the buffer fills or the process exits cleanly."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except Exception:
            pass


def main() -> None:
    _line_buffered_logs()
    if len(sys.argv) > 1 and sys.argv[1] in ("--version", "-v"):
        print(f"PipeMixer v{__version__}")
        return

    print("Starting PipeMixer")

    midi = MidiEngine(num_channels=8)

    def _shutdown(sig, frame):
        print("\nStopping PipeMixer")
        midi.pw.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGINT,  _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    while True:
        time.sleep(1)


if __name__ == "__main__":
    main()
