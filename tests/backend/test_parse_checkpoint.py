from pathlib import Path

from index_tree.infrastructure.parsing.parse_checkpoint import ParseCheckpoint


def test_repeated_save_uses_short_transaction_paths(tmp_path: Path) -> None:
    root = tmp_path / ("nested-" + "x" * 8) / "parse-checkpoints"
    source = tmp_path / "assets-source"
    nested_asset = source / "assets" / ("a" * 32 + ".jpg")
    nested_asset.parent.mkdir(parents=True)
    nested_asset.write_bytes(b"image")
    checkpoint = ParseCheckpoint(root, "sha256:" + "f" * 64)
    legacy_backup_asset = (
        root
        / ("." + "f" * 64 + ".old-" + "0" * 32)
        / "assets"
        / "assets"
        / nested_asset.name
    )

    assert len(str(legacy_backup_asset)) > 260

    checkpoint.save({"version": 1}, source)
    checkpoint.save({"version": 2}, source)

    assert checkpoint.load() == {"version": 2}
    assert (checkpoint.assets_path / "assets" / nested_asset.name).read_bytes() == b"image"
    assert not [
        entry
        for entry in root.iterdir()
        if entry.name.startswith((".old-", ".tmp-"))
    ]
