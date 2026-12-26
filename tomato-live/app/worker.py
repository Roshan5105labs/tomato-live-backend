import logging
import time
from app.db import init_db
from app.dispatch import process_one

def main():
    logging.basicConfig(level=logging.INFO)
    for attempt in range(30):
        try:
            init_db()
            break
        except Exception:
            if attempt == 29:
                raise
            time.sleep(2)
    logging.info("Dispatch worker started")
    while True:
        try:
            if not process_one():
                time.sleep(0.2)
        except Exception:
            logging.exception("Dispatch transaction rolled back; job will retry")
            time.sleep(1)

if __name__ == "__main__":
    main()
