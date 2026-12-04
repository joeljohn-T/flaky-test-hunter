"""Worker entrypoint: apply the schema, then process jobs from the queue."""
import logging

import redis
from rq import Queue, Worker

from . import config, db

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs full URLs at INFO, including pre-signed artifact download URLs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    db.migrate()
    conn = redis.Redis.from_url(config.REDIS_URL)
    Worker([Queue(config.QUEUE_NAME, connection=conn)], connection=conn).work(with_scheduler=True)
