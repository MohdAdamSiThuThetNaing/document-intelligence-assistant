"""Run the job worker as its own process: `python -m app.worker`.

Use this with WORKER_ENABLED=false on the web server to process jobs separately.
"""

import logging
import signal

from app.db import init_schema
from app.jobs import Worker

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    init_schema()
    worker = Worker()
    signal.signal(signal.SIGTERM, lambda *_: worker.stopped.set())
    worker.start()
    try:
        while worker.is_alive():
            worker.join(1)
    except KeyboardInterrupt:
        worker.stop()
