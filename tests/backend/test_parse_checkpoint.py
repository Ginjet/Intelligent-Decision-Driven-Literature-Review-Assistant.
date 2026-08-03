from pathlib import Path

from index_tree.infrastructure.parsing.parse_checkpoint import ParseCheckpoint


def test_repeated_save_uses_short_transaction_paths(tmp_path: Path) -> None:
    nested_name = "nested-" + "x" * 8
    root = tmp_path / nested_name / "parse-checkpoints"
    source = tmp_path / "assets-source"
    nested_asset = source / "assets" / "a.jpg"
    nested_asset.parent.mkdir(parents=True)
    nested_asset.write_bytes(b"image")
    while True:
        legacy_backup_asset = (
            root
            / ("." + "f" * 64 + ".old-" + "0" * 32)
            / "assets"
            / "assets"
            / nested_asset.name
        )
        if len(str(legacy_backup_asset)) > 260:
            break
        nested_name += "x"
        root = tmp_path / nested_name / "parse-checkpoints"

    assert len(str(legacy_backup_asset)) > 260

    checkpoint = ParseCheckpoint(root, "sha256:" + "f" * 64)
    checkpoint.save({"version": 1}, source)
    checkpoint.save({"version": 2}, source)

    assert checkpoint.load() == {"version": 2}
    assert (checkpoint.assets_path / "assets" / nested_asset.name).read_bytes() == b"image"
    assert not [
        entry
        for entry in root.iterdir()
        if entry.name.startswith((".old-", ".tmp-"))
    ]
