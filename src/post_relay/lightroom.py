from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
import sqlite3
import time
from typing import Optional, Sequence

from post_relay.candidates import build_candidate_groups
from post_relay.repository import (
    LightroomConnectionRecord,
    count_active_lightroom_photos,
    disconnect_lightroom_connection as disconnect_lightroom_connection_record,
    list_lightroom_connections,
    mark_missing_lightroom_photos_removed,
    update_lightroom_connection,
    upsert_lightroom_connection,
    upsert_lightroom_photo,
)


COMMON_CATALOG_ROOTS = [
    Path.home() / "Pictures" / "Lightroom",
    Path.home() / "Documents" / "Lightroom",
    Path.home() / "Lightroom",
]
SUPPORTED_CATALOG_VERSION_MIN = 110000
SUPPORTED_CATALOG_VERSION_MAX = 149999
RAW_EXTENSIONS = {".dng", ".nef", ".cr2", ".cr3", ".arw", ".raf", ".orf", ".rw2"}


class LightroomError(ValueError):
    pass


class LightroomCatalogLocked(LightroomError):
    pass


class LightroomCatalogNotFound(LightroomError):
    pass


class LightroomCollectionNotFound(LightroomError):
    pass


class UnsupportedLightroomCatalog(LightroomError):
    pass


@dataclass(frozen=True)
class LightroomCatalogSummary:
    path: Path
    schema_version: Optional[str]


@dataclass(frozen=True)
class LightroomSyncResult:
    connection_id: int
    catalog_path: str
    collection_name: str
    indexed_count: int
    removed_count: int
    candidate_groups_created: int

    def to_text(self) -> str:
        return (
            f"Connection #{self.connection_id} synced {self.indexed_count} photo"
            f"{'s' if self.indexed_count != 1 else ''} from {self.collection_name} "
            f"({self.removed_count} removed, {self.candidate_groups_created} new candidate groups)."
        )


@dataclass(frozen=True)
class LightroomStatusLine:
    connection_id: int
    catalog_path: str
    collection_name: str
    status: str
    active_photo_count: int
    last_sync_at: Optional[str]


def detect_lightroom_catalogs(*, search_roots: Optional[Sequence[Path]] = None) -> list[LightroomCatalogSummary]:
    discovered: list[LightroomCatalogSummary] = []
    seen: set[str] = set()
    for root in search_roots or COMMON_CATALOG_ROOTS:
        if not root.exists():
            continue
        for catalog_path in sorted(root.rglob("*.lrcat")):
            normalized = catalog_path.expanduser().resolve(strict=False).as_posix()
            if normalized in seen:
                continue
            seen.add(normalized)
            schema_version = None
            try:
                with _open_catalog_readonly(catalog_path) as catalog_connection:
                    schema_version = read_catalog_schema_version(catalog_connection)
            except sqlite3.Error:
                schema_version = None
            discovered.append(LightroomCatalogSummary(path=catalog_path.expanduser().resolve(strict=False), schema_version=schema_version))
    return discovered


def connect_lightroom_catalog(
    connection,
    *,
    catalog_path: Path,
    collection_name: str,
    allow_locked_catalog_read: bool = False,
) -> tuple[LightroomConnectionRecord, LightroomSyncResult]:
    normalized_catalog_path = _normalize_catalog_path(catalog_path)
    _ensure_catalog_safe_to_read(normalized_catalog_path, allow_locked_catalog_read=allow_locked_catalog_read)
    with _open_catalog_readonly(normalized_catalog_path) as catalog_connection:
        schema_version = read_catalog_schema_version(catalog_connection)
        _validate_catalog_schema_version(schema_version)
        collection_id_local = resolve_collection_id(catalog_connection, collection_name)
    record = upsert_lightroom_connection(
        connection,
        catalog_path=normalized_catalog_path.as_posix(),
        catalog_schema_version=schema_version,
        collection_name=collection_name,
        collection_id_local=collection_id_local,
        status="active",
    )
    connection.commit()
    result = sync_lightroom_connections(
        connection,
        connection_id=record.id,
        allow_locked_catalog_read=allow_locked_catalog_read,
    )[0]
    return record, result


def sync_lightroom_connections(
    connection,
    *,
    connection_id: Optional[int] = None,
    allow_locked_catalog_read: bool = False,
) -> list[LightroomSyncResult]:
    records = (
        [record for record in list_lightroom_connections(connection) if record.id == connection_id]
        if connection_id is not None
        else list_lightroom_connections(connection, status="active")
    )
    if not records:
        return []

    for record in records:
        _ensure_catalog_safe_to_read(Path(record.catalog_path), allow_locked_catalog_read=allow_locked_catalog_read)

    results: list[LightroomSyncResult] = []
    for record in records:
        with _open_catalog_readonly(Path(record.catalog_path)) as catalog_connection:
            schema_version = read_catalog_schema_version(catalog_connection)
            _validate_catalog_schema_version(schema_version)
            collection_id_local = record.collection_id_local
            if collection_id_local is None:
                collection_id_local = resolve_collection_id(catalog_connection, record.collection_name)
            photos = list_collection_photos(catalog_connection, collection_id_local)
        indexed_count = 0
        seen_image_ids: list[int] = []
        for photo in photos:
            seen_image_ids.append(photo.image_id_local)
            upsert_lightroom_photo(
                connection,
                lightroom_connection_id=record.id,
                lightroom_image_id_local=photo.image_id_local,
                local_file_path=photo.local_file_path,
                source_name=f"Lightroom · {record.collection_name}",
                inferred_year=photo.inferred_year,
                media_type=photo.media_type,
                processed_status=photo.processed_status,
            )
            indexed_count += 1
        removed_count = mark_missing_lightroom_photos_removed(
            connection,
            lightroom_connection_id=record.id,
            seen_image_ids=seen_image_ids,
        )
        sync_timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        update_lightroom_connection(connection, record.id, last_sync_at=sync_timestamp, status="active")
        candidate_result = build_candidate_groups(connection)
        connection.commit()
        results.append(
            LightroomSyncResult(
                connection_id=record.id,
                catalog_path=record.catalog_path,
                collection_name=record.collection_name,
                indexed_count=indexed_count,
                removed_count=removed_count,
                candidate_groups_created=candidate_result.created_count,
            )
        )
    return results


def render_lightroom_status(connection) -> str:
    records = list_lightroom_connections(connection)
    if not records:
        return "No Lightroom connections configured."
    lines = ["Lightroom Connections"]
    for record in records:
        lines.append(
            f"#{record.id} [{record.status}] {record.collection_name} "
            f"({count_active_lightroom_photos(connection, record.id)} active photos)"
        )
        lines.append(f"  Catalog: {record.catalog_path}")
        lines.append(f"  Last sync: {record.last_sync_at or '<never>'}")
    return "\n".join(lines)


def disconnect_lightroom_connection(connection, connection_id: int) -> None:
    disconnect_lightroom_connection_record(connection, connection_id)
    connection.commit()


def watch_lightroom_connections(
    connection,
    *,
    interval_seconds: int,
    allow_locked_catalog_read: bool = False,
):
    while True:
        sync_lightroom_connections(
            connection,
            allow_locked_catalog_read=allow_locked_catalog_read,
        )
        time.sleep(interval_seconds)


@dataclass(frozen=True)
class LightroomCollectionPhoto:
    image_id_local: int
    local_file_path: str
    inferred_year: Optional[int]
    media_type: str
    processed_status: str


def read_catalog_schema_version(catalog_connection: sqlite3.Connection) -> Optional[str]:
    row = catalog_connection.execute(
        "select value from Adobe_variablesTable where name = 'lastInputCatalogVersion'"
    ).fetchone()
    return None if row is None or row[0] is None else str(row[0])


def resolve_collection_id(catalog_connection: sqlite3.Connection, collection_name: str) -> int:
    row = catalog_connection.execute(
        "select id_local from AgLibraryCollection where name = ?",
        (collection_name,),
    ).fetchone()
    if row is None:
        raise LightroomCollectionNotFound(f'Collection "{collection_name}" was not found in the catalog')
    return int(row[0])


def list_collection_photos(catalog_connection: sqlite3.Connection, collection_id_local: int) -> list[LightroomCollectionPhoto]:
    rows = catalog_connection.execute(
        """
        select
            Adobe_images.id_local,
            AgLibraryRootFolder.absolutePath,
            AgLibraryFolder.pathFromRoot,
            AgLibraryFile.baseName,
            AgLibraryFile.extension,
            Adobe_images.masterImage
        from AgLibraryCollectionImage
        join Adobe_images on Adobe_images.id_local = AgLibraryCollectionImage.image
        join AgLibraryFile on AgLibraryFile.id_local = Adobe_images.rootFile
        join AgLibraryFolder on AgLibraryFolder.id_local = AgLibraryFile.folder
        join AgLibraryRootFolder on AgLibraryRootFolder.id_local = AgLibraryFolder.rootFolder
        where AgLibraryCollectionImage.collection = ?
        order by Adobe_images.id_local
        """,
        (collection_id_local,),
    ).fetchall()
    photos: list[LightroomCollectionPhoto] = []
    for row in rows:
        if row[5] is not None:
            continue
        image_id_local = int(row[0])
        extension = str(row[4] or "")
        local_file_path = _resolve_lightroom_photo_path(
            root_absolute_path=str(row[1] or ""),
            path_from_root=str(row[2] or ""),
            base_name=str(row[3] or ""),
            extension=extension,
        )
        inferred_year = _infer_year_from_path(Path(local_file_path))
        normalized_extension = f".{extension.lower().lstrip('.')}"
        media_type = "raw" if normalized_extension in RAW_EXTENSIONS else "image"
        processed_status = "needs_export" if media_type == "raw" else "processed"
        photos.append(
            LightroomCollectionPhoto(
                image_id_local=image_id_local,
                local_file_path=local_file_path,
                inferred_year=inferred_year,
                media_type=media_type,
                processed_status=processed_status,
            )
        )
    return photos


def _normalize_catalog_path(catalog_path: Path) -> Path:
    normalized = catalog_path.expanduser().resolve(strict=False)
    if not normalized.exists():
        raise LightroomCatalogNotFound(f"Catalog not found: {normalized.as_posix()}")
    return normalized


def _open_catalog_readonly(catalog_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=ro", uri=True)


def _ensure_catalog_safe_to_read(catalog_path: Path, *, allow_locked_catalog_read: bool) -> None:
    if allow_locked_catalog_read:
        return
    lock_file_present = Path(f"{catalog_path}.lock").exists()
    write_probe_ok = _probe_catalog_write_lock(catalog_path)
    if lock_file_present or not write_probe_ok:
        raise LightroomCatalogLocked(
            "Lightroom is open; close it or use auto-sync mode (PRD 12 plugin)."
        )


def _probe_catalog_write_lock(catalog_path: Path) -> bool:
    try:
        probe = sqlite3.connect(f"file:{catalog_path.as_posix()}?mode=rw", uri=True, timeout=0)
        probe.execute("begin immediate")
        probe.rollback()
        probe.close()
        return True
    except sqlite3.OperationalError:
        return False


def _validate_catalog_schema_version(schema_version: Optional[str]) -> None:
    if schema_version is None:
        raise UnsupportedLightroomCatalog("Catalog schema version was not found")
    try:
        version_number = int(schema_version)
    except ValueError as error:
        raise UnsupportedLightroomCatalog(f"Unsupported catalog schema version: {schema_version}") from error
    if not (SUPPORTED_CATALOG_VERSION_MIN <= version_number <= SUPPORTED_CATALOG_VERSION_MAX):
        raise UnsupportedLightroomCatalog(
            f"Unsupported catalog schema version: {schema_version}; Lightroom Classic 11-14 is supported"
        )


def _resolve_lightroom_photo_path(
    *,
    root_absolute_path: str,
    path_from_root: str,
    base_name: str,
    extension: str,
) -> str:
    filename = base_name if not extension else f"{base_name}.{extension}"
    if ":" in root_absolute_path[:3] or "\\" in root_absolute_path:
        root = PureWindowsPath(root_absolute_path)
        relative_folder = PureWindowsPath(path_from_root.replace("/", "\\"))
        return str(root.joinpath(relative_folder, filename))
    root = Path(root_absolute_path).expanduser()
    relative_folder = Path(path_from_root)
    return (root / relative_folder / filename).as_posix()


def _infer_year_from_path(path: Path) -> Optional[int]:
    for part in path.parts:
        if len(part) == 4 and part.isdigit() and part.startswith("20"):
            return int(part)
    return None
