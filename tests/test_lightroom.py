from __future__ import annotations

from pathlib import Path
import shutil
import sqlite3

from typer.testing import CliRunner

from post_relay.cli import app
from post_relay.db import connect_db, initialize_db


runner = CliRunner()
FIXTURE_CATALOG = Path(__file__).parent / "fixtures" / "lightroom" / "Main.lrcat"


def test_lightroom_catalogs_list_finds_catalogs_in_common_roots(tmp_path, monkeypatch):
    pictures_root = tmp_path / "Pictures" / "Lightroom"
    documents_root = tmp_path / "Documents" / "Lightroom"
    pictures_root.mkdir(parents=True)
    documents_root.mkdir(parents=True)
    first_catalog = pictures_root / "Main.lrcat"
    second_catalog = documents_root / "Travel.lrcat"
    shutil.copy2(FIXTURE_CATALOG, first_catalog)
    shutil.copy2(FIXTURE_CATALOG, second_catalog)

    monkeypatch.setattr(
        "post_relay.lightroom.COMMON_CATALOG_ROOTS",
        [pictures_root, documents_root],
    )

    result = runner.invoke(app, ["lightroom", "catalogs", "list"])

    assert result.exit_code == 0
    assert first_catalog.as_posix() in result.output
    assert second_catalog.as_posix() in result.output


def test_lightroom_connect_creates_connection_and_indexes_photos(tmp_path: Path):
    catalog_path = _prepare_catalog_copy(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"

    result = runner.invoke(
        app,
        [
            "lightroom",
            "connect",
            "--catalog",
            str(catalog_path),
            "--collection",
            "IG-Queue",
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    connection = connect_db(db_path)
    initialize_db(connection)
    connection_row = connection.execute(
        "select catalog_path, collection_name, status from lightroom_connections"
    ).fetchone()
    assert connection_row == (catalog_path.as_posix(), "IG-Queue", "active")
    assert connection.execute("select count(*) from photos").fetchone()[0] == 10
    assert connection.execute("select count(*) from candidate_groups").fetchone()[0] == 1


def test_lightroom_sync_is_idempotent_and_does_not_duplicate_candidates(tmp_path: Path):
    catalog_path = _prepare_catalog_copy(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"
    runner.invoke(
        app,
        [
            "lightroom",
            "connect",
            "--catalog",
            str(catalog_path),
            "--collection",
            "IG-Queue",
            "--db",
            str(db_path),
        ],
        catch_exceptions=False,
    )

    result = runner.invoke(app, ["lightroom", "sync", "--db", str(db_path)])

    assert result.exit_code == 0
    connection = connect_db(db_path)
    initialize_db(connection)
    assert connection.execute("select count(*) from photos").fetchone()[0] == 10
    assert connection.execute("select count(*) from candidate_groups").fetchone()[0] == 1
    assert connection.execute("select count(*) from candidate_group_items").fetchone()[0] == 10


def test_lightroom_sync_marks_removed_photos_when_collection_membership_changes(tmp_path: Path):
    catalog_path = _prepare_catalog_copy(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"
    runner.invoke(
        app,
        [
            "lightroom",
            "connect",
            "--catalog",
            str(catalog_path),
            "--collection",
            "IG-Queue",
            "--db",
            str(db_path),
        ],
        catch_exceptions=False,
    )
    fixture_connection = sqlite3.connect(catalog_path)
    fixture_connection.execute("delete from AgLibraryCollectionImage where image = 10")
    fixture_connection.commit()
    fixture_connection.close()

    result = runner.invoke(app, ["lightroom", "sync", "--db", str(db_path)])

    assert result.exit_code == 0
    connection = connect_db(db_path)
    initialize_db(connection)
    removed_count = connection.execute("select count(*) from photos where lr_removed = 1").fetchone()[0]
    assert removed_count == 1


def test_lightroom_sync_exits_with_code_2_when_catalog_is_locked(tmp_path: Path):
    catalog_path = _prepare_catalog_copy(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"
    runner.invoke(
        app,
        [
            "lightroom",
            "connect",
            "--catalog",
            str(catalog_path),
            "--collection",
            "IG-Queue",
            "--db",
            str(db_path),
        ],
        catch_exceptions=False,
    )
    lock_path = Path(f"{catalog_path}.lock")
    lock_path.write_text("locked", encoding="utf-8")

    result = runner.invoke(app, ["lightroom", "sync", "--db", str(db_path)])

    assert result.exit_code == 2
    assert "Lightroom is open" in result.output


def test_folder_based_ingest_still_works_with_lightroom_schema_changes(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2026" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "one.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
""".strip(),
        encoding="utf-8",
    )
    db_path = tmp_path / "post_relay.sqlite"

    scan_result = runner.invoke(
        app,
        ["index", "scan", "--config", str(config_path), "--db", str(db_path)],
    )

    assert scan_result.exit_code == 0
    assert "Indexed 1 photos from 1 source" in scan_result.output


def test_lightroom_connect_indexes_dng_as_raw_and_excludes_it_from_candidates(tmp_path: Path):
    catalog_path = _prepare_catalog_copy(tmp_path, raw_image_ids={1})
    db_path = tmp_path / "post_relay.sqlite"

    result = runner.invoke(
        app,
        [
            "lightroom",
            "connect",
            "--catalog",
            str(catalog_path),
            "--collection",
            "IG-Queue",
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    connection = connect_db(db_path)
    initialize_db(connection)
    raw_row = connection.execute(
        """
        select media_type, processed_status
        from photos
        where lightroom_image_id_local = 1
        """
    ).fetchone()
    assert raw_row == ("raw", "needs_export")
    assert connection.execute("select count(*) from photos").fetchone()[0] == 10
    assert connection.execute("select count(*) from candidate_group_items").fetchone()[0] == 9


def _prepare_catalog_copy(tmp_path: Path, *, raw_image_ids: set[int] | None = None) -> Path:
    catalog_path = tmp_path / "Main.lrcat"
    shutil.copy2(FIXTURE_CATALOG, catalog_path)
    media_root = tmp_path / "exports"
    folder = media_root / "2025" / "kyoto"
    folder.mkdir(parents=True)
    raw_ids = raw_image_ids or set()
    for index in range(1, 11):
        extension = "dng" if index in raw_ids else "jpg"
        (folder / f"{index:02d}-kyoto.{extension}").write_bytes(b"fake image")
    fixture_connection = sqlite3.connect(catalog_path)
    fixture_connection.execute(
        "update AgLibraryRootFolder set absolutePath = ?",
        (f"{media_root.as_posix()}/",),
    )
    for index in raw_ids:
        fixture_connection.execute(
            "update AgLibraryFile set extension = 'dng' where id_local = ?",
            (index,),
        )
    fixture_connection.commit()
    fixture_connection.close()
    return catalog_path
