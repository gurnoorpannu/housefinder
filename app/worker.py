"""The background worker: python -m app.worker. Stop and restart it at any time."""
import signal
import time

from app import calls, db, events

running = True


def stop(*_) -> None:
    global running
    running = False


def main() -> None:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print("Worker started.", flush=True)
    while running:
        try:
            busy = events.work_once() | calls.work_once()     # "|" runs both every time
        except Exception as e:                  # for example, the database is restarting
            print(f"Worker problem, trying again: {type(e).__name__}: {str(e).splitlines()[0][:200]}", flush=True)
            time.sleep(2)
            continue
        if not busy:
            time.sleep(0.5)
    db.close()


if __name__ == "__main__":
    main()
