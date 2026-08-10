from pathlib import Path

from index_tree.infrastructure.search.incremental_bm25 import IncrementalBM25


def test_save_uses_short_temporary_name_on_deep_path(tmp_path: Path) -> None:
    root = tmp_path / ("nested-" + "x" * 32) / "prepared" / "indexes" / "bm25"
    destination = root / (".incremental-v1.sqlite.staging-" + "f" * 32)
    legacy_temporary = destination.with_name(
        destination.name + ".staging-" + "0" * 32
    )
    backend = IncrementalBM25(None, k1=1.5, b=0.75)

    assert len(str(legacy_temporary)) > 260
    try:
        backend.save(destination)
    finally:
        backend.close()

    assert destination.is_file()
    assert not [entry for entry in root.iterdir() if entry.name.startswith(".tmp-")]
