"""Listen for SIGTERM the way bin/service does, for one test."""
import signal

from workstation import stop


def listen_for_stop(test) -> None:
    test.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
    stop.listen()
