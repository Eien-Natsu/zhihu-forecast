import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Self

from .domain import Analysis, Post


class Store:
    def __init__(self, path: str, *, read_only: bool = False):
        self.read_only = read_only
        if read_only:
            self.db = sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True
            )
        else:
            self.db = sqlite3.connect(path)

    def __enter__(self) -> Self:
        if self.read_only:
            return self
        try:
            with self.db:
                self.db.execute(
                    """
                    CREATE TABLE IF NOT EXISTS analyses (
                        source_key TEXT NOT NULL,
                        revision TEXT NOT NULL,
                        status TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        PRIMARY KEY (source_key, revision)
                    )
                    """
                )
        except sqlite3.Error:
            self.db.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.db.close()

    def contains(self, post: Post) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM analyses WHERE source_key = ? AND revision = ?",
                (post.key, post.revision),
            ).fetchone()
            is not None
        )

    def save(self, analysis: Analysis) -> bool:
        with self.db:
            result = self.db.execute(
                """
                INSERT INTO analyses (source_key, revision, status, payload) VALUES (?, ?, ?, ?)
                ON CONFLICT (source_key, revision) DO NOTHING
                """,
                (
                    analysis.post.key,
                    analysis.post.revision,
                    analysis.extraction.status,
                    analysis.model_dump_json(),
                ),
            )
        return result.rowcount == 1

    def records(self, status: str | None) -> Iterator[str]:
        if status is None:
            cursor = self.db.execute("SELECT payload FROM analyses ORDER BY rowid")
        else:
            cursor = self.db.execute(
                "SELECT payload FROM analyses WHERE status = ? ORDER BY rowid",
                (status,),
            )
        for (payload,) in cursor:
            yield payload
