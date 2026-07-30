from threading import Thread

from index_tree.infrastructure.search.incremental_bm25 import IncrementalBM25


def test_incremental_bm25_can_close_from_a_worker_thread(tmp_path):
    index = IncrementalBM25(tmp_path / "index.sqlite3", k1=1.2, b=0.75)
    errors: list[BaseException] = []

    def close() -> None:
        try:
            index.close()
        except BaseException as exc:
            errors.append(exc)

    worker = Thread(target=close)
    worker.start()
    worker.join()

    assert errors == []
