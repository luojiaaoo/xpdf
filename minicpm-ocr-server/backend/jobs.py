import json
import logging
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from api_input import ApiError, iter_pages

RETENTION = 24 * 60 * 60
MAX_ACTIVE = 2
LOG = logging.getLogger(__name__)


class DocumentJobs:
    def __init__(self, directory, pipeline):
        self.path = directory / "jobs.sqlite3"
        self.pipeline = pipeline
        self.stopping = threading.Event()
        with self._database() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, created REAL NOT NULL,
                    status TEXT NOT NULL, source BLOB NOT NULL, is_pdf INTEGER NOT NULL,
                    total INTEGER NOT NULL, options TEXT NOT NULL, error TEXT
                );
                CREATE TABLE IF NOT EXISTS pages (
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    page_index INTEGER NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY (job_id, page_index)
                );
            """)
            self._expire(db)
            pending = db.execute("SELECT id FROM jobs WHERE status='Running' ORDER BY created").fetchall()
        self.executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE, thread_name_prefix="document-job")
        for row in pending:
            self.executor.submit(self._run, row["id"])

    @contextmanager
    def _database(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def _expire(self, db):
        db.execute("DELETE FROM jobs WHERE created <= ?", (time.time() - RETENTION,))

    def submit(self, kind, source, is_pdf, total, options):
        job_id = f"ocr_{uuid.uuid4()}"
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            active = db.execute("SELECT COUNT(*) FROM jobs WHERE status='Running'").fetchone()[0]
            if active >= MAX_ACTIVE:
                raise ApiError(429, "imageParseTooManyActiveJobs", "rate_limit_error")
            db.execute("INSERT INTO jobs VALUES (?, ?, ?, 'Running', ?, ?, 0, ?, NULL)",
                       (job_id, kind, time.time(), source, is_pdf, json.dumps({"total": total, **options})))
        self.executor.submit(self._run, job_id)
        return {"id": job_id, "status": "Running", "pages_done": 0, "pages_total": 0}

    def get(self, kind, job_id, cancel=False):
        with self._database() as db:
            db.execute("BEGIN IMMEDIATE" if cancel else "BEGIN")
            row = db.execute("SELECT status,total,error FROM jobs WHERE id=? AND kind=? AND created>?",
                             (job_id, kind, time.time() - RETENTION)).fetchone()
            if row is None:
                raise ApiError(404, "imageParseJobNotFound", "not_found_error")
            status = row["status"]
            if cancel and status == "Running":
                db.execute("UPDATE jobs SET status='Cancelled' WHERE id=?", (job_id,))
                status = "Cancelled"
            pages = [json.loads(page[0]) for page in db.execute(
                "SELECT result FROM pages WHERE job_id=? ORDER BY page_index", (job_id,))]
        result = {"id": job_id, "status": status, "pages_done": len(pages), "pages_total": row["total"], "pages": pages}
        if row["error"]:
            result["error"] = row["error"]
        if kind == "document":
            markdown = "\n\n".join(page["choices"][0]["message"]["content"] for page in pages).strip()
            if markdown:
                result["markdown"] = markdown
        return result

    def _running(self, db, job_id):
        return db.execute("SELECT 1 FROM jobs WHERE id=? AND status='Running' AND created>?",
                          (job_id, time.time() - RETENTION)).fetchone() is not None

    def _run(self, job_id):
        try:
            with self._database() as db:
                db.execute("BEGIN IMMEDIATE")
                if self.stopping.is_set() or not self._running(db, job_id):
                    return
                job = db.execute("SELECT kind,source,is_pdf,options FROM jobs WHERE id=?", (job_id,)).fetchone()
                options = json.loads(job["options"])
                db.execute("UPDATE jobs SET total=? WHERE id=?", (options.pop("total"), job_id))
                first = db.execute("SELECT COALESCE(MAX(page_index) + 1, 0) FROM pages WHERE job_id=?",
                                   (job_id,)).fetchone()[0]

            for index, image in iter_pages(job["source"], job["is_pdf"], first):
                with self._database() as db:
                    if self.stopping.is_set() or not self._running(db, job_id):
                        return
                result = self.pipeline.parse(job["kind"], image, index, options)
                with self._database() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if not self._running(db, job_id):
                        return
                    db.execute("INSERT INTO pages VALUES (?, ?, ?)", (job_id, index, json.dumps(result)))
            with self._database() as db:
                if not self.stopping.is_set():
                    db.execute("UPDATE jobs SET status='Success' WHERE id=? AND status='Running'", (job_id,))
        except Exception:
            LOG.exception("Document job %s failed", job_id)
            with self._database() as db:
                if not self.stopping.is_set():
                    db.execute("UPDATE jobs SET status='Failed', error='imageParseInvalidResult' "
                               "WHERE id=? AND status='Running'", (job_id,))

    def close(self):
        self.stopping.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
