from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Sequence
import json

from post_relay.config import PhotoSource
from post_relay.media.scanner import ScannedMedia


@dataclass(frozen=True)
class LibraryStats:
    total_photos: int
    by_source: Dict[str, int]
    by_year: Dict[Optional[int], int]


@dataclass(frozen=True)
class PhotoForCandidate:
    id: int
    source_name: str
    local_file_path: str
    media_type: str
    source_confidence: float
    inferred_year: Optional[int]


@dataclass(frozen=True)
class LightroomConnectionRecord:
    id: int
    catalog_path: str
    catalog_schema_version: Optional[str]
    collection_name: str
    collection_id_local: Optional[int]
    connected_at: str
    last_sync_at: Optional[str]
    status: str


@dataclass(frozen=True)
class CandidateGroupRecord:
    id: int
    title: str
    source_name: str
    source_folder: str
    source_year: Optional[int]
    post_type_recommendation: str
    confidence: float
    reason: str
    status: str
    photo_count: int


@dataclass(frozen=True)
class CandidateGroupPhotoItemRecord:
    group_id: int
    photo_id: int
    local_file_path: str
    sort_order: int
    role: str
    include_status: str
    crop_ratio: Optional[float] = None
    crop_anchor_x: Optional[float] = None
    crop_anchor_y: Optional[float] = None
    crop_tightness: Optional[float] = None
    crop_box_x: Optional[float] = None
    crop_box_y: Optional[float] = None
    crop_box_width: Optional[float] = None
    crop_box_height: Optional[float] = None
    crop_aspect_ratio: Optional[str] = None


@dataclass(frozen=True)
class DraftRecord:
    id: int
    candidate_group_id: int
    post_type: str
    caption: Optional[str]
    hashtags_json: Optional[str]
    location_text: Optional[str]
    alt_text: Optional[str]
    status: str
    scheduled_for: Optional[str]
    media_selection_confirmed_at: Optional[str]


@dataclass(frozen=True)
class ContextQuestionRecord:
    id: int
    draft_id: int
    field_name: str
    question_text: str
    status: str
    answer_text: Optional[str]


@dataclass(frozen=True)
class ApprovalRecord:
    id: int
    draft_id: int
    approval_type: str
    approved_by: Optional[str]
    approved_at: str
    source_message_ref: Optional[str]
    notes: Optional[str]
    invalidated_at: Optional[str]
    invalidation_reason: Optional[str]


@dataclass(frozen=True)
class GuidedDraftPackageRecord:
    id: int
    draft_id: int
    post_type_recommendation: str
    post_type_rationale: str
    caption_options: list[str]
    hashtag_suggestions: list[str]
    location_text: Optional[str]
    alt_text: str
    growth_rationale: str
    context_questions: list[str]
    accepted_caption_index: Optional[int]
    accepted_at: Optional[str]


@dataclass(frozen=True)
class PublishAttemptRecord:
    id: int
    draft_id: int
    destination: str
    post_type: str
    image_url: Optional[str]
    caption: Optional[str]
    container_id: Optional[str]
    published_media_id: Optional[str]
    published_url: Optional[str]
    status: str
    status_code: Optional[str]
    status_message: Optional[str]
    image_urls: list[str]
    child_container_ids: list[str]


@dataclass(frozen=True)
class R2StagedObjectRecord:
    id: int
    draft_id: int
    kind: str
    source_path: str
    bucket: str
    object_key: str
    public_url: str
    status: str
    staged_at: str
    deleted_at: Optional[str]
    cleanup_reason: Optional[str]


@dataclass(frozen=True)
class PublishDestinationRecord:
    id: int
    draft_id: int
    destination: str
    enabled: bool
    platform_specific_config: dict


@dataclass(frozen=True)
class PublishedPostSnapshotRecord:
    id: int
    draft_id: int
    publish_attempt_id: int
    published_media_id: str
    post_type: str
    final_caption: Optional[str]
    media_urls: list[str]
    media_dimensions: list[dict[str, Optional[int]]]
    scheduled_for: Optional[str]
    actual_published_at: str
    location_page_id: Optional[str]
    location_name: Optional[str]


@dataclass(frozen=True)
class MediaInsightSnapshotRecord:
    id: int
    draft_id: int
    published_post_snapshot_id: int
    published_media_id: str
    metrics: dict[str, int | float | str | None]
    raw_payload: dict
    collected_at: str


@dataclass(frozen=True)
class AccountMetricSnapshotRecord:
    id: int
    instagram_account_id: str
    username: Optional[str]
    follower_count: Optional[int]
    follows_count: Optional[int]
    media_count: Optional[int]
    raw_payload: dict
    collected_at: str


@dataclass(frozen=True)
class DraftLocationTagRecord:
    id: int
    draft_id: int
    page_id: str
    name: str
    source: str
    status: str
    skip_reason: Optional[str] = None


@dataclass(frozen=True)
class MediaCropRecord:
    id: int
    draft_id: int
    photo_id: int
    aspect_ratio: str
    x: float
    y: float
    width: float
    height: float
    updated_at: str


@dataclass(frozen=True)
class ConversationThreadRecord:
    id: int
    draft_id: Optional[int]
    discord_channel_id: Optional[str]
    status: str
    last_prompt_summary: str


@dataclass(frozen=True)
class ConversationContextNoteRecord:
    id: int
    thread_id: int
    draft_id: Optional[int]
    summary: str


@dataclass(frozen=True)
class PostOpportunityRecord:
    id: int
    trigger_type: str
    trigger_key: str
    title: str
    summary: str
    rationale: str
    suggested_next_action: str
    status: str
    candidate_group_id: Optional[int]
    draft_id: Optional[int]
    due_at: Optional[str]
    expires_at: Optional[str]
    snoozed_until: Optional[str]
    dismissed_reason: Optional[str]


def upsert_photo_source(connection, source: PhotoSource) -> int:
    connection.execute(
        """
        insert into photo_sources (name, root, source_type, reliability_score, enabled)
        values (?, ?, ?, ?, ?)
        on conflict(name) do update set
            root = excluded.root,
            source_type = excluded.source_type,
            reliability_score = excluded.reliability_score,
            enabled = excluded.enabled
        """,
        (
            source.name,
            source.root.as_posix(),
            source.source_type,
            source.reliability_score,
            1 if source.enabled else 0,
        ),
    )
    row = connection.execute(
        "select id from photo_sources where name = ?", (source.name,)
    ).fetchone()
    return int(row[0])


def upsert_scanned_photo(connection, scanned: ScannedMedia, source_id: int) -> None:
    connection.execute(
        """
        insert into photos (
            source_id,
            source_name,
            local_file_path,
            source_type,
            media_type,
            source_confidence,
            inferred_year,
            date_taken,
            camera_model,
            lens_model,
            width,
            height,
            duration_ms,
            codec,
            bitrate,
            frame_rate,
            has_audio,
            aspect_ratio,
            processed_status
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'processed')
        on conflict(local_file_path) do update set
            source_id = excluded.source_id,
            source_name = excluded.source_name,
            source_type = excluded.source_type,
            media_type = excluded.media_type,
            source_confidence = excluded.source_confidence,
            inferred_year = excluded.inferred_year,
            date_taken = excluded.date_taken,
            camera_model = excluded.camera_model,
            lens_model = excluded.lens_model,
            width = excluded.width,
            height = excluded.height,
            duration_ms = excluded.duration_ms,
            codec = excluded.codec,
            bitrate = excluded.bitrate,
            frame_rate = excluded.frame_rate,
            has_audio = excluded.has_audio,
            aspect_ratio = excluded.aspect_ratio,
            indexed_at = current_timestamp
        """,
        (
            source_id,
            scanned.source_name,
            scanned.path.as_posix(),
            scanned.source_type,
            scanned.media_type,
            scanned.source_confidence,
            scanned.inferred_year,
            scanned.date_taken,
            scanned.camera_model,
            scanned.lens_model,
            scanned.width,
            scanned.height,
            scanned.duration_ms,
            scanned.codec,
            scanned.bitrate,
            scanned.frame_rate,
            1 if scanned.has_audio else 0 if scanned.has_audio is not None else None,
            scanned.aspect_ratio,
        ),
    )


def upsert_lightroom_connection(
    connection,
    *,
    catalog_path: str,
    catalog_schema_version: Optional[str],
    collection_name: str,
    collection_id_local: Optional[int],
    status: str = "active",
) -> LightroomConnectionRecord:
    connection.execute(
        """
        insert into lightroom_connections (
            catalog_path,
            catalog_schema_version,
            collection_name,
            collection_id_local,
            status
        )
        values (?, ?, ?, ?, ?)
        on conflict(catalog_path, collection_name) do update set
            catalog_schema_version = excluded.catalog_schema_version,
            collection_id_local = excluded.collection_id_local,
            status = excluded.status
        """,
        (
            catalog_path,
            catalog_schema_version,
            collection_name,
            collection_id_local,
            status,
        ),
    )
    row = connection.execute(
        """
        select id, catalog_path, catalog_schema_version, collection_name,
               collection_id_local, connected_at, last_sync_at, status
        from lightroom_connections
        where catalog_path = ? and collection_name = ?
        """,
        (catalog_path, collection_name),
    ).fetchone()
    return _lightroom_connection_from_row(row)


def list_lightroom_connections(connection, *, status: Optional[str] = None) -> list[LightroomConnectionRecord]:
    if status is None:
        rows = connection.execute(
            """
            select id, catalog_path, catalog_schema_version, collection_name,
                   collection_id_local, connected_at, last_sync_at, status
            from lightroom_connections
            order by id
            """
        ).fetchall()
    else:
        rows = connection.execute(
            """
            select id, catalog_path, catalog_schema_version, collection_name,
                   collection_id_local, connected_at, last_sync_at, status
            from lightroom_connections
            where status = ?
            order by id
            """,
            (status,),
        ).fetchall()
    return [_lightroom_connection_from_row(row) for row in rows]


def get_lightroom_connection(connection, connection_id: int) -> Optional[LightroomConnectionRecord]:
    row = connection.execute(
        """
        select id, catalog_path, catalog_schema_version, collection_name,
               collection_id_local, connected_at, last_sync_at, status
        from lightroom_connections
        where id = ?
        """,
        (connection_id,),
    ).fetchone()
    if row is None:
        return None
    return _lightroom_connection_from_row(row)


def update_lightroom_connection(
    connection,
    connection_id: int,
    *,
    last_sync_at: Optional[str] = None,
    status: Optional[str] = None,
) -> None:
    updates: list[str] = []
    params: list[object] = []
    if last_sync_at is not None:
        updates.append("last_sync_at = ?")
        params.append(last_sync_at)
    if status is not None:
        updates.append("status = ?")
        params.append(status)
    if not updates:
        return
    params.append(connection_id)
    connection.execute(
        f"""
        update lightroom_connections
        set {", ".join(updates)}
        where id = ?
        """,
        tuple(params),
    )


def disconnect_lightroom_connection(connection, connection_id: int) -> None:
    connection.execute(
        "update lightroom_connections set status = 'disconnected' where id = ?",
        (connection_id,),
    )


def upsert_lightroom_photo(
    connection,
    *,
    lightroom_connection_id: int,
    lightroom_image_id_local: int,
    local_file_path: str,
    source_name: str,
    inferred_year: Optional[int],
    media_type: str,
    processed_status: str,
) -> None:
    existing = connection.execute(
        """
        select id
        from photos
        where lightroom_connection_id = ?
          and lightroom_image_id_local = ?
        """,
        (lightroom_connection_id, lightroom_image_id_local),
    ).fetchone()
    if existing is not None:
        connection.execute(
            """
            update photos
            set source_name = ?,
                local_file_path = ?,
                source_type = 'lightroom_collection',
                media_type = ?,
                source_confidence = 1.0,
                inferred_year = ?,
                processed_status = ?,
                lightroom_last_seen_at = current_timestamp,
                lr_removed = 0,
                indexed_at = current_timestamp
            where id = ?
            """,
            (
                source_name,
                local_file_path,
                media_type,
                inferred_year,
                processed_status,
                int(existing[0]),
            ),
        )
        return
    connection.execute(
        """
        insert into photos (
            source_name,
            local_file_path,
            source_type,
            media_type,
            source_confidence,
            inferred_year,
            processed_status,
            lightroom_connection_id,
            lightroom_image_id_local,
            lightroom_last_seen_at,
            lr_removed
        )
        values (?, ?, 'lightroom_collection', ?, 1.0, ?, ?, ?, ?, current_timestamp, 0)
        on conflict(local_file_path) do update set
            source_name = excluded.source_name,
            source_type = excluded.source_type,
            media_type = excluded.media_type,
            source_confidence = excluded.source_confidence,
            inferred_year = excluded.inferred_year,
            processed_status = excluded.processed_status,
            lightroom_connection_id = excluded.lightroom_connection_id,
            lightroom_image_id_local = excluded.lightroom_image_id_local,
            lightroom_last_seen_at = current_timestamp,
            lr_removed = 0,
            indexed_at = current_timestamp
        """,
        (
            source_name,
            local_file_path,
            media_type,
            inferred_year,
            processed_status,
            lightroom_connection_id,
            lightroom_image_id_local,
        ),
    )


def mark_missing_lightroom_photos_removed(
    connection,
    *,
    lightroom_connection_id: int,
    seen_image_ids: Sequence[int],
) -> int:
    if seen_image_ids:
        placeholders = ",".join("?" for _ in seen_image_ids)
        cursor = connection.execute(
            f"""
            update photos
            set lr_removed = 1
            where lightroom_connection_id = ?
              and coalesce(lightroom_image_id_local, 0) not in ({placeholders})
            """,
            (lightroom_connection_id, *seen_image_ids),
        )
    else:
        cursor = connection.execute(
            """
            update photos
            set lr_removed = 1
            where lightroom_connection_id = ?
            """,
            (lightroom_connection_id,),
        )
    return int(cursor.rowcount or 0)


def count_active_lightroom_photos(connection, lightroom_connection_id: int) -> int:
    row = connection.execute(
        """
        select count(*)
        from photos
        where lightroom_connection_id = ?
          and coalesce(lr_removed, 0) = 0
        """,
        (lightroom_connection_id,),
    ).fetchone()
    return int(row[0] or 0)


def get_library_stats(connection) -> LibraryStats:
    total = connection.execute("select count(*) from photos").fetchone()[0]
    by_source = {
        row[0]: row[1]
        for row in connection.execute(
            "select source_name, count(*) from photos group by source_name order by source_name"
        )
    }
    by_year = {
        row[0]: row[1]
        for row in connection.execute(
            "select inferred_year, count(*) from photos group by inferred_year order by inferred_year"
        )
    }
    return LibraryStats(total_photos=total, by_source=by_source, by_year=by_year)


def list_photos_for_candidates(connection) -> list[PhotoForCandidate]:
    rows = connection.execute(
        """
        select id, source_name, local_file_path, media_type, source_confidence, inferred_year
        from photos
        where processed_status = 'processed'
          and coalesce(lr_removed, 0) = 0
        order by source_name, local_file_path
        """
    ).fetchall()
    return [
        PhotoForCandidate(
            id=int(row[0]),
            source_name=row[1],
            local_file_path=row[2],
            media_type=str(row[3] or "image"),
            source_confidence=float(row[4]),
            inferred_year=row[5],
        )
        for row in rows
    ]


def create_candidate_group(
    connection,
    *,
    title: str,
    source_name: str,
    source_folder: str,
    source_year: Optional[int],
    post_type_recommendation: str,
    confidence: float,
    reason: str,
    photo_ids: Sequence[int],
) -> Optional[int]:
    cursor = connection.execute(
        """
        insert or ignore into candidate_groups (
            title,
            source_name,
            source_folder,
            source_year,
            post_type_recommendation,
            confidence,
            reason
        )
        values (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            source_name,
            source_folder,
            source_year,
            post_type_recommendation,
            confidence,
            reason,
        ),
    )
    if cursor.rowcount == 0:
        return None

    group_id = int(cursor.lastrowid)
    for sort_order, photo_id in enumerate(photo_ids, start=1):
        connection.execute(
            """
            insert into candidate_group_items (group_id, photo_id, sort_order, role)
            values (?, ?, ?, ?)
            """,
            (group_id, photo_id, sort_order, "primary" if sort_order == 1 else "support"),
        )
    return group_id


def list_candidate_groups(connection) -> list[CandidateGroupRecord]:
    rows = connection.execute(
        """
        select
            candidate_groups.id,
            candidate_groups.title,
            candidate_groups.source_name,
            candidate_groups.source_folder,
            candidate_groups.source_year,
            candidate_groups.post_type_recommendation,
            candidate_groups.confidence,
            candidate_groups.reason,
            candidate_groups.status,
            count(candidate_group_items.photo_id) as photo_count
        from candidate_groups
        left join candidate_group_items on candidate_group_items.group_id = candidate_groups.id
        group by candidate_groups.id
        order by candidate_groups.source_name, candidate_groups.source_folder
        """
    ).fetchall()
    return [
        CandidateGroupRecord(
            id=int(row[0]),
            title=row[1],
            source_name=row[2],
            source_folder=row[3],
            source_year=row[4],
            post_type_recommendation=row[5],
            confidence=float(row[6]),
            reason=row[7],
            status=row[8],
            photo_count=int(row[9]),
        )
        for row in rows
    ]


def get_candidate_group(connection, candidate_group_id: int) -> Optional[CandidateGroupRecord]:
    rows = connection.execute(
        """
        select
            candidate_groups.id,
            candidate_groups.title,
            candidate_groups.source_name,
            candidate_groups.source_folder,
            candidate_groups.source_year,
            candidate_groups.post_type_recommendation,
            candidate_groups.confidence,
            candidate_groups.reason,
            candidate_groups.status,
            count(candidate_group_items.photo_id) as photo_count
        from candidate_groups
        left join candidate_group_items on candidate_group_items.group_id = candidate_groups.id
        where candidate_groups.id = ?
        group by candidate_groups.id
        """,
        (candidate_group_id,),
    ).fetchall()
    if not rows:
        return None
    row = rows[0]
    return CandidateGroupRecord(
        id=int(row[0]),
        title=row[1],
        source_name=row[2],
        source_folder=row[3],
        source_year=row[4],
        post_type_recommendation=row[5],
        confidence=float(row[6]),
        reason=row[7],
        status=row[8],
        photo_count=int(row[9]),
    )


def create_draft_record(
    connection,
    *,
    candidate_group_id: int,
    post_type: str,
    status: str,
) -> DraftRecord:
    connection.execute(
        """
        insert or ignore into drafts (candidate_group_id, post_type, status)
        values (?, ?, ?)
        """,
        (candidate_group_id, post_type, status),
    )
    row = connection.execute(
        """
        select id, candidate_group_id, post_type, caption, hashtags_json,
               location_text, alt_text, status, scheduled_for, media_selection_confirmed_at
        from drafts
        where candidate_group_id = ?
        """,
        (candidate_group_id,),
    ).fetchone()
    return _draft_from_row(row)


def get_draft(connection, draft_id: int) -> Optional[DraftRecord]:
    row = connection.execute(
        """
        select id, candidate_group_id, post_type, caption, hashtags_json,
               location_text, alt_text, status, scheduled_for, media_selection_confirmed_at
        from drafts
        where id = ?
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _draft_from_row(row)


def list_drafts(connection) -> list[DraftRecord]:
    rows = connection.execute(
        """
        select id, candidate_group_id, post_type, caption, hashtags_json,
               location_text, alt_text, status, scheduled_for, media_selection_confirmed_at
        from drafts
        order by id
        """
    ).fetchall()
    return [_draft_from_row(row) for row in rows]


def list_candidate_group_photo_items(
    connection,
    candidate_group_id: int,
    *,
    included_only: bool = False,
) -> list[CandidateGroupPhotoItemRecord]:
    include_clause = "and candidate_group_items.include_status = 'included'" if included_only else ""
    rows = connection.execute(
        f"""
        select
            candidate_group_items.group_id,
            candidate_group_items.photo_id,
            photos.local_file_path,
            candidate_group_items.sort_order,
            candidate_group_items.role,
            candidate_group_items.include_status,
            candidate_group_items.crop_ratio,
            candidate_group_items.crop_anchor_x,
            candidate_group_items.crop_anchor_y,
            candidate_group_items.crop_tightness
        from candidate_group_items
        join photos on photos.id = candidate_group_items.photo_id
        where candidate_group_items.group_id = ?
        {include_clause}
        order by candidate_group_items.sort_order, photos.local_file_path
        """,
        (candidate_group_id,),
    ).fetchall()
    return [
        CandidateGroupPhotoItemRecord(
            group_id=int(row[0]),
            photo_id=int(row[1]),
            local_file_path=row[2],
            sort_order=int(row[3]),
            role=row[4],
            include_status=row[5],
            crop_ratio=None if row[6] is None else float(row[6]),
            crop_anchor_x=None if row[7] is None else float(row[7]),
            crop_anchor_y=None if row[8] is None else float(row[8]),
            crop_tightness=None if row[9] is None else float(row[9]),
        )
        for row in rows
    ]


def list_candidate_group_photo_paths(connection, candidate_group_id: int) -> list[str]:
    return [
        item.local_file_path
        for item in list_candidate_group_photo_items(
            connection, candidate_group_id, included_only=True
        )
    ]


def update_candidate_group_photo_item(
    connection,
    *,
    group_id: int,
    photo_id: int,
    sort_order: int,
    role: str,
    include_status: str,
) -> None:
    connection.execute(
        """
        update candidate_group_items
        set sort_order = ?, role = ?, include_status = ?
        where group_id = ? and photo_id = ?
        """,
        (sort_order, role, include_status, group_id, photo_id),
    )


def update_candidate_group_photo_crop(
    connection,
    *,
    group_id: int,
    photo_id: int,
    crop_ratio: float,
    crop_anchor_x: float,
    crop_anchor_y: float,
    crop_tightness: float,
) -> None:
    connection.execute(
        """
        update candidate_group_items
        set crop_ratio = ?,
            crop_anchor_x = ?,
            crop_anchor_y = ?,
            crop_tightness = ?
        where group_id = ? and photo_id = ?
        """,
        (crop_ratio, crop_anchor_x, crop_anchor_y, crop_tightness, group_id, photo_id),
    )


def list_media_crops(connection, draft_id: int) -> list[MediaCropRecord]:
    rows = connection.execute(
        """
        select id, draft_id, photo_id, aspect_ratio, x, y, width, height, updated_at
        from media_crops
        where draft_id = ?
        order by photo_id asc
        """,
        (draft_id,),
    ).fetchall()
    return [
        MediaCropRecord(
            id=int(row[0]),
            draft_id=int(row[1]),
            photo_id=int(row[2]),
            aspect_ratio=str(row[3]),
            x=float(row[4]),
            y=float(row[5]),
            width=float(row[6]),
            height=float(row[7]),
            updated_at=str(row[8]),
        )
        for row in rows
    ]


def upsert_media_crop(
    connection,
    *,
    draft_id: int,
    photo_id: int,
    aspect_ratio: str,
    x: float,
    y: float,
    width: float,
    height: float,
) -> None:
    connection.execute(
        """
        insert into media_crops (draft_id, photo_id, aspect_ratio, x, y, width, height)
        values (?, ?, ?, ?, ?, ?, ?)
        on conflict(draft_id, photo_id) do update set
            aspect_ratio = excluded.aspect_ratio,
            x = excluded.x,
            y = excluded.y,
            width = excluded.width,
            height = excluded.height,
            updated_at = current_timestamp
        """,
        (draft_id, photo_id, aspect_ratio, x, y, width, height),
    )


def create_context_question(
    connection,
    *,
    draft_id: int,
    field_name: str,
    question_text: str,
    status: str = "unresolved",
) -> ContextQuestionRecord:
    connection.execute(
        """
        insert or ignore into context_questions (draft_id, field_name, question_text, status)
        values (?, ?, ?, ?)
        """,
        (draft_id, field_name, question_text, status),
    )
    row = connection.execute(
        """
        select id, draft_id, field_name, question_text, status, answer_text
        from context_questions
        where draft_id = ? and field_name = ?
        """,
        (draft_id, field_name),
    ).fetchone()
    return _context_question_from_row(row)


def update_draft_status(connection, draft_id: int, status: str) -> Optional[DraftRecord]:
    connection.execute(
        """
        update drafts
        set status = ?, updated_at = current_timestamp
        where id = ?
        """,
        (status, draft_id),
    )
    return get_draft(connection, draft_id)


def update_draft_schedule(
    connection,
    draft_id: int,
    *,
    scheduled_for: str,
    status: str,
) -> Optional[DraftRecord]:
    connection.execute(
        """
        update drafts
        set scheduled_for = ?,
            status = ?,
            updated_at = current_timestamp
        where id = ?
        """,
        (scheduled_for, status, draft_id),
    )
    return get_draft(connection, draft_id)


def update_draft_content(
    connection,
    draft_id: int,
    *,
    caption: Optional[str] = None,
    hashtags: Optional[Sequence[str]] = None,
    location_text: Optional[str] = None,
    alt_text: Optional[str] = None,
    status: Optional[str] = None,
) -> Optional[DraftRecord]:
    hashtags_json = json.dumps(list(hashtags)) if hashtags is not None else None
    connection.execute(
        """
        update drafts
        set
            caption = coalesce(?, caption),
            hashtags_json = coalesce(?, hashtags_json),
            location_text = coalesce(?, location_text),
            alt_text = coalesce(?, alt_text),
            status = coalesce(?, status),
            updated_at = current_timestamp
        where id = ?
        """,
        (caption, hashtags_json, location_text, alt_text, status, draft_id),
    )
    return get_draft(connection, draft_id)


def upsert_draft_location_tag(
    connection,
    *,
    draft_id: int,
    page_id: str,
    name: str,
    source: str,
    status: str = "resolved",
    skip_reason: Optional[str] = None,
) -> DraftLocationTagRecord:
    connection.execute(
        """
        insert into draft_location_tags (draft_id, page_id, name, source, status, skip_reason)
        values (?, ?, ?, ?, ?, ?)
        on conflict(draft_id) do update set
            page_id = excluded.page_id,
            name = excluded.name,
            source = excluded.source,
            status = excluded.status,
            skip_reason = excluded.skip_reason,
            updated_at = current_timestamp
        """,
        (draft_id, page_id, name, source, status, skip_reason),
    )
    return get_draft_location_tag(connection, draft_id)


def get_draft_location_tag(connection, draft_id: int) -> Optional[DraftLocationTagRecord]:
    row = connection.execute(
        """
        select id, draft_id, page_id, name, source, status, skip_reason
        from draft_location_tags
        where draft_id = ?
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _draft_location_tag_from_row(row)


def upsert_guided_draft_package(
    connection,
    *,
    draft_id: int,
    post_type_recommendation: str,
    post_type_rationale: str,
    caption_options: Sequence[str],
    hashtag_suggestions: Sequence[str],
    location_text: Optional[str],
    alt_text: str,
    growth_rationale: str,
    context_questions: Sequence[str],
    accepted_caption_index: Optional[int] = None,
    mark_accepted: bool = False,
) -> GuidedDraftPackageRecord:
    existing = get_guided_draft_package(connection, draft_id)
    accepted_at_insert_expression = "current_timestamp" if mark_accepted else "null"
    accepted_at_update_expression = "current_timestamp" if mark_accepted else "accepted_at"
    if existing is None:
        cursor = connection.execute(
            f"""
            insert into guided_draft_packages (
                draft_id, post_type_recommendation, post_type_rationale,
                caption_options_json, hashtag_suggestions_json, location_text,
                alt_text, growth_rationale, context_questions_json,
                accepted_caption_index, accepted_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {accepted_at_insert_expression})
            """,
            (
                draft_id,
                post_type_recommendation,
                post_type_rationale,
                json.dumps(list(caption_options)),
                json.dumps(list(hashtag_suggestions)),
                location_text,
                alt_text,
                growth_rationale,
                json.dumps(list(context_questions)),
                accepted_caption_index,
            ),
        )
        return get_guided_draft_package_by_id(connection, int(cursor.lastrowid))
    connection.execute(
        f"""
        update guided_draft_packages
        set post_type_recommendation = ?,
            post_type_rationale = ?,
            caption_options_json = ?,
            hashtag_suggestions_json = ?,
            location_text = ?,
            alt_text = ?,
            growth_rationale = ?,
            context_questions_json = ?,
            accepted_caption_index = ?,
            accepted_at = {accepted_at_update_expression},
            updated_at = current_timestamp
        where draft_id = ?
        """,
        (
            post_type_recommendation,
            post_type_rationale,
            json.dumps(list(caption_options)),
            json.dumps(list(hashtag_suggestions)),
            location_text,
            alt_text,
            growth_rationale,
            json.dumps(list(context_questions)),
            accepted_caption_index,
            draft_id,
        ),
    )
    return get_guided_draft_package(connection, draft_id)


def get_guided_draft_package(connection, draft_id: int) -> Optional[GuidedDraftPackageRecord]:
    row = connection.execute(
        """
        select id, draft_id, post_type_recommendation, post_type_rationale,
               caption_options_json, hashtag_suggestions_json, location_text,
               alt_text, growth_rationale, context_questions_json,
               accepted_caption_index, accepted_at
        from guided_draft_packages
        where draft_id = ?
        order by id desc
        limit 1
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _guided_draft_package_from_row(row)


def get_guided_draft_package_by_id(connection, package_id: int) -> Optional[GuidedDraftPackageRecord]:
    row = connection.execute(
        """
        select id, draft_id, post_type_recommendation, post_type_rationale,
               caption_options_json, hashtag_suggestions_json, location_text,
               alt_text, growth_rationale, context_questions_json,
               accepted_caption_index, accepted_at
        from guided_draft_packages
        where id = ?
        """,
        (package_id,),
    ).fetchone()
    if row is None:
        return None
    return _guided_draft_package_from_row(row)

def create_approval_record(
    connection,
    *,
    draft_id: int,
    approval_type: str,
    approved_by: Optional[str] = None,
    source_message_ref: Optional[str] = None,
    notes: Optional[str] = None,
) -> ApprovalRecord:
    cursor = connection.execute(
        """
        insert into approvals (draft_id, approval_type, approved_by, source_message_ref, notes)
        values (?, ?, ?, ?, ?)
        """,
        (draft_id, approval_type, approved_by, source_message_ref, notes),
    )
    return get_approval(connection, int(cursor.lastrowid))


def get_approval(connection, approval_id: int) -> Optional[ApprovalRecord]:
    row = connection.execute(
        """
        select id, draft_id, approval_type, approved_by, approved_at,
               source_message_ref, notes, invalidated_at, invalidation_reason
        from approvals
        where id = ?
        """,
        (approval_id,),
    ).fetchone()
    if row is None:
        return None
    return _approval_from_row(row)


def list_active_approvals(connection, draft_id: int) -> list[ApprovalRecord]:
    rows = connection.execute(
        """
        select id, draft_id, approval_type, approved_by, approved_at,
               source_message_ref, notes, invalidated_at, invalidation_reason
        from approvals
        where draft_id = ? and invalidated_at is null
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_approval_from_row(row) for row in rows]


def invalidate_active_approvals(
    connection,
    draft_id: int,
    *,
    reason: str,
) -> int:
    cursor = connection.execute(
        """
        update approvals
        set invalidated_at = current_timestamp,
            invalidation_reason = ?
        where draft_id = ? and invalidated_at is null
        """,
        (reason, draft_id),
    )
    return int(cursor.rowcount)


def list_context_questions(connection, draft_id: int) -> list[ContextQuestionRecord]:
    rows = connection.execute(
        """
        select id, draft_id, field_name, question_text, status, answer_text
        from context_questions
        where draft_id = ?
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_context_question_from_row(row) for row in rows]


def create_conversation_thread(
    connection,
    *,
    draft_id: Optional[int] = None,
    discord_channel_id: Optional[str] = None,
    status: str = "active",
    last_prompt_summary: str,
) -> ConversationThreadRecord:
    cursor = connection.execute(
        """
        insert into conversation_threads (draft_id, discord_channel_id, status, last_prompt_summary)
        values (?, ?, ?, ?)
        """,
        (draft_id, discord_channel_id, status, last_prompt_summary),
    )
    return get_conversation_thread(connection, int(cursor.lastrowid))


def get_conversation_thread(connection, thread_id: int) -> Optional[ConversationThreadRecord]:
    row = connection.execute(
        """
        select id, draft_id, discord_channel_id, status, last_prompt_summary
        from conversation_threads
        where id = ?
        """,
        (thread_id,),
    ).fetchone()
    if row is None:
        return None
    return _conversation_thread_from_row(row)


def get_active_conversation_thread_for_channel(
    connection, discord_channel_id: str
) -> Optional[ConversationThreadRecord]:
    row = connection.execute(
        """
        select id, draft_id, discord_channel_id, status, last_prompt_summary
        from conversation_threads
        where discord_channel_id = ? and status in ('active', 'waiting_for_user')
        order by id desc
        limit 1
        """,
        (discord_channel_id,),
    ).fetchone()
    if row is None:
        return None
    return _conversation_thread_from_row(row)


def update_conversation_thread(
    connection,
    thread_id: int,
    *,
    draft_id: Optional[int] = None,
    status: Optional[str] = None,
    last_prompt_summary: Optional[str] = None,
) -> Optional[ConversationThreadRecord]:
    connection.execute(
        """
        update conversation_threads
        set draft_id = coalesce(?, draft_id),
            status = coalesce(?, status),
            last_prompt_summary = coalesce(?, last_prompt_summary),
            updated_at = current_timestamp
        where id = ?
        """,
        (draft_id, status, last_prompt_summary, thread_id),
    )
    return get_conversation_thread(connection, thread_id)


def list_conversation_threads(connection) -> list[ConversationThreadRecord]:
    rows = connection.execute(
        """
        select id, draft_id, discord_channel_id, status, last_prompt_summary
        from conversation_threads
        order by id
        """
    ).fetchall()
    return [_conversation_thread_from_row(row) for row in rows]


def create_conversation_context_note(
    connection,
    *,
    thread_id: int,
    draft_id: Optional[int],
    summary: str,
) -> ConversationContextNoteRecord:
    cursor = connection.execute(
        """
        insert into conversation_context_notes (thread_id, draft_id, summary)
        values (?, ?, ?)
        """,
        (thread_id, draft_id, summary),
    )
    row = connection.execute(
        """
        select id, thread_id, draft_id, summary
        from conversation_context_notes
        where id = ?
        """,
        (int(cursor.lastrowid),),
    ).fetchone()
    return _conversation_context_note_from_row(row)


def list_conversation_context_notes(
    connection, thread_id: int
) -> list[ConversationContextNoteRecord]:
    rows = connection.execute(
        """
        select id, thread_id, draft_id, summary
        from conversation_context_notes
        where thread_id = ?
        order by id
        """,
        (thread_id,),
    ).fetchall()
    return [_conversation_context_note_from_row(row) for row in rows]


def create_post_opportunity_record(
    connection,
    *,
    trigger_type: str,
    trigger_key: str,
    title: str,
    summary: str,
    rationale: str,
    suggested_next_action: str,
    status: str = "new",
    candidate_group_id: Optional[int] = None,
    draft_id: Optional[int] = None,
    due_at: Optional[str] = None,
    expires_at: Optional[str] = None,
) -> PostOpportunityRecord:
    cursor = connection.execute(
        """
        insert into post_opportunities (
            trigger_type, trigger_key, title, summary, rationale, suggested_next_action,
            status, candidate_group_id, draft_id, due_at, expires_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            trigger_type,
            trigger_key,
            title,
            summary,
            rationale,
            suggested_next_action,
            status,
            candidate_group_id,
            draft_id,
            due_at,
            expires_at,
        ),
    )
    return get_post_opportunity(connection, int(cursor.lastrowid))


def get_post_opportunity(connection, opportunity_id: int) -> Optional[PostOpportunityRecord]:
    row = connection.execute(
        """
        select id, trigger_type, trigger_key, title, summary, rationale,
               suggested_next_action, status, candidate_group_id, draft_id,
               due_at, expires_at, snoozed_until, dismissed_reason
        from post_opportunities
        where id = ?
        """,
        (opportunity_id,),
    ).fetchone()
    if row is None:
        return None
    return _post_opportunity_from_row(row)


def get_active_post_opportunity_by_trigger(
    connection,
    *,
    trigger_type: str,
    trigger_key: str,
) -> Optional[PostOpportunityRecord]:
    row = connection.execute(
        """
        select id, trigger_type, trigger_key, title, summary, rationale,
               suggested_next_action, status, candidate_group_id, draft_id,
               due_at, expires_at, snoozed_until, dismissed_reason
        from post_opportunities
        where trigger_type = ?
          and trigger_key = ?
          and status in ('new', 'dm_sent')
        order by id desc
        limit 1
        """,
        (trigger_type, trigger_key),
    ).fetchone()
    if row is None:
        return None
    return _post_opportunity_from_row(row)


def list_post_opportunities(
    connection,
    *,
    status: Optional[str] = None,
) -> list[PostOpportunityRecord]:
    status_clause = "where status = ?" if status is not None else ""
    params: tuple[object, ...] = (status,) if status is not None else ()
    rows = connection.execute(
        f"""
        select id, trigger_type, trigger_key, title, summary, rationale,
               suggested_next_action, status, candidate_group_id, draft_id,
               due_at, expires_at, snoozed_until, dismissed_reason
        from post_opportunities
        {status_clause}
        order by id
        """,
        params,
    ).fetchall()
    return [_post_opportunity_from_row(row) for row in rows]


def update_post_opportunity_status(
    connection,
    opportunity_id: int,
    *,
    status: str,
    draft_id: Optional[int] = None,
    snoozed_until: Optional[str] = None,
    dismissed_reason: Optional[str] = None,
) -> Optional[PostOpportunityRecord]:
    connection.execute(
        """
        update post_opportunities
        set status = ?,
            draft_id = coalesce(?, draft_id),
            snoozed_until = coalesce(?, snoozed_until),
            dismissed_reason = coalesce(?, dismissed_reason),
            updated_at = current_timestamp
        where id = ?
        """,
        (status, draft_id, snoozed_until, dismissed_reason, opportunity_id),
    )
    return get_post_opportunity(connection, opportunity_id)


def create_publish_attempt(
    connection,
    *,
    draft_id: int,
    destination: str = "meta",
    post_type: str,
    image_url: Optional[str],
    caption: Optional[str],
    status: str,
    container_id: Optional[str] = None,
    published_media_id: Optional[str] = None,
    published_url: Optional[str] = None,
    status_code: Optional[str] = None,
    status_message: Optional[str] = None,
    image_urls: Optional[Sequence[str]] = None,
    child_container_ids: Optional[Sequence[str]] = None,
) -> PublishAttemptRecord:
    image_urls_json = json.dumps(list(image_urls)) if image_urls is not None else None
    child_container_ids_json = (
        json.dumps(list(child_container_ids)) if child_container_ids is not None else None
    )
    cursor = connection.execute(
        """
        insert into publish_attempts (
            draft_id,
            destination,
            post_type,
            image_url,
            caption,
            container_id,
            published_media_id,
            published_url,
            status,
            status_code,
            status_message,
            image_urls_json,
            child_container_ids_json
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            draft_id,
            destination,
            post_type,
            image_url,
            caption,
            container_id,
            published_media_id,
            published_url,
            status,
            status_code,
            status_message,
            image_urls_json,
            child_container_ids_json,
        ),
    )
    return get_publish_attempt(connection, int(cursor.lastrowid))


def update_publish_attempt(
    connection,
    attempt_id: int,
    *,
    status: str,
    container_id: Optional[str] = None,
    published_media_id: Optional[str] = None,
    published_url: Optional[str] = None,
    status_code: Optional[str] = None,
    status_message: Optional[str] = None,
    image_urls: Optional[Sequence[str]] = None,
    child_container_ids: Optional[Sequence[str]] = None,
) -> PublishAttemptRecord:
    image_urls_json = json.dumps(list(image_urls)) if image_urls is not None else None
    child_container_ids_json = (
        json.dumps(list(child_container_ids)) if child_container_ids is not None else None
    )
    connection.execute(
        """
        update publish_attempts
        set status = ?,
            container_id = coalesce(?, container_id),
            published_media_id = coalesce(?, published_media_id),
            published_url = coalesce(?, published_url),
            status_code = coalesce(?, status_code),
            status_message = coalesce(?, status_message),
            image_urls_json = coalesce(?, image_urls_json),
            child_container_ids_json = coalesce(?, child_container_ids_json),
            updated_at = current_timestamp
        where id = ?
        """,
        (
            status,
            container_id,
            published_media_id,
            published_url,
            status_code,
            status_message,
            image_urls_json,
            child_container_ids_json,
            attempt_id,
        ),
    )
    return get_publish_attempt(connection, attempt_id)


def get_publish_attempt(connection, attempt_id: int) -> Optional[PublishAttemptRecord]:
    row = connection.execute(
        """
        select id, draft_id, destination, post_type, image_url, caption, container_id,
               published_media_id, published_url, status, status_code, status_message,
               image_urls_json, child_container_ids_json
        from publish_attempts
        where id = ?
        """,
        (attempt_id,),
    ).fetchone()
    if row is None:
        return None
    return _publish_attempt_from_row(row)


def list_publish_attempts(connection, draft_id: int) -> list[PublishAttemptRecord]:
    rows = connection.execute(
        """
        select id, draft_id, destination, post_type, image_url, caption, container_id,
               published_media_id, published_url, status, status_code, status_message,
               image_urls_json, child_container_ids_json
        from publish_attempts
        where draft_id = ?
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_publish_attempt_from_row(row) for row in rows]


def get_latest_published_attempt(
    connection,
    draft_id: int,
    *,
    destination: str = "meta",
) -> Optional[PublishAttemptRecord]:
    row = connection.execute(
        """
        select id, draft_id, destination, post_type, image_url, caption, container_id,
               published_media_id, published_url, status, status_code, status_message,
               image_urls_json, child_container_ids_json
        from publish_attempts
        where draft_id = ?
          and destination = ?
          and status = 'published'
          and published_media_id is not null
          and published_media_id != ''
        order by id desc
        limit 1
        """,
        (draft_id, destination),
    ).fetchone()
    if row is None:
        return None
    return _publish_attempt_from_row(row)


def upsert_draft_publish_destinations(
    connection,
    draft_id: int,
    *,
    destinations: Sequence[str],
) -> list[PublishDestinationRecord]:
    normalized = list(dict.fromkeys(destinations))
    connection.execute("delete from publish_destinations where draft_id = ?", (draft_id,))
    for destination in normalized:
        connection.execute(
            """
            insert into publish_destinations (
                draft_id, destination, enabled, platform_specific_config_json
            ) values (?, ?, 1, '{}')
            """,
            (draft_id, destination),
        )
    return list_draft_publish_destinations(connection, draft_id)


def list_draft_publish_destinations(connection, draft_id: int) -> list[PublishDestinationRecord]:
    rows = connection.execute(
        """
        select id, draft_id, destination, enabled, platform_specific_config_json
        from publish_destinations
        where draft_id = ?
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_publish_destination_from_row(row) for row in rows]


def upsert_published_post_snapshot(
    connection,
    *,
    draft_id: int,
    publish_attempt_id: int,
    published_media_id: str,
    post_type: str,
    final_caption: Optional[str],
    media_urls: Sequence[str],
    media_dimensions: Sequence[dict[str, Optional[int]]],
    scheduled_for: Optional[str],
    actual_published_at: str,
    location_page_id: Optional[str] = None,
    location_name: Optional[str] = None,
) -> PublishedPostSnapshotRecord:
    connection.execute(
        """
        insert into published_post_snapshots (
            draft_id, publish_attempt_id, published_media_id, post_type,
            final_caption, media_urls_json, media_dimensions_json,
            scheduled_for, actual_published_at, location_page_id, location_name
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(draft_id) do update set
            publish_attempt_id = excluded.publish_attempt_id,
            published_media_id = excluded.published_media_id,
            post_type = excluded.post_type,
            final_caption = excluded.final_caption,
            media_urls_json = excluded.media_urls_json,
            media_dimensions_json = excluded.media_dimensions_json,
            scheduled_for = excluded.scheduled_for,
            actual_published_at = excluded.actual_published_at,
            location_page_id = excluded.location_page_id,
            location_name = excluded.location_name,
            updated_at = current_timestamp
        """,
        (
            draft_id,
            publish_attempt_id,
            published_media_id,
            post_type,
            final_caption,
            json.dumps(list(media_urls)),
            json.dumps(list(media_dimensions)),
            scheduled_for,
            actual_published_at,
            location_page_id,
            location_name,
        ),
    )
    return get_published_post_snapshot_for_draft(connection, draft_id)


def get_published_post_snapshot_for_draft(
    connection,
    draft_id: int,
) -> Optional[PublishedPostSnapshotRecord]:
    row = connection.execute(
        """
        select id, draft_id, publish_attempt_id, published_media_id, post_type,
               final_caption, media_urls_json, media_dimensions_json,
               scheduled_for, actual_published_at, location_page_id, location_name
        from published_post_snapshots
        where draft_id = ?
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _published_post_snapshot_from_row(row)


def list_published_post_snapshots(
    connection,
    *,
    limit: Optional[int] = None,
) -> list[PublishedPostSnapshotRecord]:
    limit_clause = "limit ?" if limit is not None else ""
    params: tuple[object, ...] = (limit,) if limit is not None else ()
    rows = connection.execute(
        f"""
        select id, draft_id, publish_attempt_id, published_media_id, post_type,
               final_caption, media_urls_json, media_dimensions_json,
               scheduled_for, actual_published_at, location_page_id, location_name
        from published_post_snapshots
        order by actual_published_at desc, id desc
        {limit_clause}
        """,
        params,
    ).fetchall()
    return [_published_post_snapshot_from_row(row) for row in rows]


def create_media_insight_snapshot(
    connection,
    *,
    draft_id: int,
    published_post_snapshot_id: int,
    published_media_id: str,
    metrics: dict[str, int | float | str | None],
    raw_payload: dict,
    collected_at: str,
) -> MediaInsightSnapshotRecord:
    cursor = connection.execute(
        """
        insert into media_insight_snapshots (
            draft_id, published_post_snapshot_id, published_media_id,
            metrics_json, raw_payload_json, collected_at
        ) values (?, ?, ?, ?, ?, ?)
        """,
        (
            draft_id,
            published_post_snapshot_id,
            published_media_id,
            json.dumps(metrics, sort_keys=True),
            json.dumps(raw_payload, sort_keys=True),
            collected_at,
        ),
    )
    return get_media_insight_snapshot(connection, int(cursor.lastrowid))


def get_media_insight_snapshot(connection, snapshot_id: int) -> Optional[MediaInsightSnapshotRecord]:
    row = connection.execute(
        """
        select id, draft_id, published_post_snapshot_id, published_media_id,
               metrics_json, raw_payload_json, collected_at
        from media_insight_snapshots
        where id = ?
        """,
        (snapshot_id,),
    ).fetchone()
    if row is None:
        return None
    return _media_insight_snapshot_from_row(row)


def list_media_insight_snapshots(connection, draft_id: int) -> list[MediaInsightSnapshotRecord]:
    rows = connection.execute(
        """
        select id, draft_id, published_post_snapshot_id, published_media_id,
               metrics_json, raw_payload_json, collected_at
        from media_insight_snapshots
        where draft_id = ?
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_media_insight_snapshot_from_row(row) for row in rows]


def get_latest_media_insight_snapshot(connection, draft_id: int) -> Optional[MediaInsightSnapshotRecord]:
    row = connection.execute(
        """
        select id, draft_id, published_post_snapshot_id, published_media_id,
               metrics_json, raw_payload_json, collected_at
        from media_insight_snapshots
        where draft_id = ?
        order by collected_at desc, id desc
        limit 1
        """,
        (draft_id,),
    ).fetchone()
    if row is None:
        return None
    return _media_insight_snapshot_from_row(row)


def create_account_metric_snapshot(
    connection,
    *,
    instagram_account_id: str,
    username: Optional[str],
    follower_count: Optional[int],
    follows_count: Optional[int],
    media_count: Optional[int],
    raw_payload: dict,
    collected_at: str,
) -> AccountMetricSnapshotRecord:
    cursor = connection.execute(
        """
        insert into account_metric_snapshots (
            instagram_account_id, username, follower_count, follows_count,
            media_count, raw_payload_json, collected_at
        ) values (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            instagram_account_id,
            username,
            follower_count,
            follows_count,
            media_count,
            json.dumps(raw_payload, sort_keys=True),
            collected_at,
        ),
    )
    return get_account_metric_snapshot(connection, int(cursor.lastrowid))


def get_account_metric_snapshot(connection, snapshot_id: int) -> Optional[AccountMetricSnapshotRecord]:
    row = connection.execute(
        """
        select id, instagram_account_id, username, follower_count, follows_count,
               media_count, raw_payload_json, collected_at
        from account_metric_snapshots
        where id = ?
        """,
        (snapshot_id,),
    ).fetchone()
    if row is None:
        return None
    return _account_metric_snapshot_from_row(row)


def list_account_metric_snapshots(
    connection,
    *,
    limit: Optional[int] = None,
) -> list[AccountMetricSnapshotRecord]:
    limit_clause = "limit ?" if limit is not None else ""
    params: tuple[object, ...] = (limit,) if limit is not None else ()
    rows = connection.execute(
        f"""
        select id, instagram_account_id, username, follower_count, follows_count,
               media_count, raw_payload_json, collected_at
        from account_metric_snapshots
        order by collected_at desc, id desc
        {limit_clause}
        """,
        params,
    ).fetchall()
    return [_account_metric_snapshot_from_row(row) for row in rows]


def create_r2_staged_object_record(
    connection,
    *,
    draft_id: int,
    kind: str,
    source_path: str,
    bucket: str,
    object_key: str,
    public_url: str,
) -> R2StagedObjectRecord:
    connection.execute(
        """
        insert into r2_staged_objects (
            draft_id, kind, source_path, bucket, object_key, public_url, status
        ) values (?, ?, ?, ?, ?, ?, 'uploaded')
        on conflict(object_key) do update set
            draft_id = excluded.draft_id,
            kind = excluded.kind,
            source_path = excluded.source_path,
            bucket = excluded.bucket,
            public_url = excluded.public_url,
            status = 'uploaded',
            staged_at = current_timestamp,
            deleted_at = null,
            cleanup_reason = null
        """,
        (draft_id, kind, source_path, bucket, object_key, public_url),
    )
    row = connection.execute(
        """
        select id, draft_id, kind, source_path, bucket, object_key, public_url,
               status, staged_at, deleted_at, cleanup_reason
        from r2_staged_objects
        where object_key = ?
        """,
        (object_key,),
    ).fetchone()
    return _r2_staged_object_from_row(row)


def list_r2_staged_objects(
    connection,
    draft_id: int,
    *,
    status: Optional[str] = None,
) -> list[R2StagedObjectRecord]:
    status_clause = "and status = ?" if status is not None else ""
    params: tuple[object, ...] = (draft_id, status) if status is not None else (draft_id,)
    rows = connection.execute(
        f"""
        select id, draft_id, kind, source_path, bucket, object_key, public_url,
               status, staged_at, deleted_at, cleanup_reason
        from r2_staged_objects
        where draft_id = ? {status_clause}
        order by id
        """,
        params,
    ).fetchall()
    return [_r2_staged_object_from_row(row) for row in rows]


def mark_r2_staged_object_deleted(
    connection,
    object_id: int,
    *,
    reason: Optional[str] = None,
) -> R2StagedObjectRecord:
    connection.execute(
        """
        update r2_staged_objects
        set status = 'deleted', deleted_at = current_timestamp, cleanup_reason = ?
        where id = ?
        """,
        (reason, object_id),
    )
    row = connection.execute(
        """
        select id, draft_id, kind, source_path, bucket, object_key, public_url,
               status, staged_at, deleted_at, cleanup_reason
        from r2_staged_objects
        where id = ?
        """,
        (object_id,),
    ).fetchone()
    return _r2_staged_object_from_row(row)


def mark_r2_staged_objects_stale_for_draft(
    connection,
    draft_id: int,
    *,
    reason: Optional[str] = None,
    kind: Optional[str] = None,
) -> int:
    kind_clause = "and kind = ?" if kind is not None else ""
    params: tuple[object, ...]
    if kind is not None:
        params = (reason, draft_id, kind)
    else:
        params = (reason, draft_id)
    cursor = connection.execute(
        f"""
        update r2_staged_objects
        set status = 'stale', cleanup_reason = ?
        where draft_id = ? and status = 'uploaded' {kind_clause}
        """,
        params,
    )
    return int(cursor.rowcount or 0)


def list_unresolved_context_questions(connection, draft_id: int) -> list[ContextQuestionRecord]:
    rows = connection.execute(
        """
        select id, draft_id, field_name, question_text, status, answer_text
        from context_questions
        where draft_id = ? and status = 'unresolved'
        order by id
        """,
        (draft_id,),
    ).fetchall()
    return [_context_question_from_row(row) for row in rows]


def _approval_from_row(row) -> ApprovalRecord:
    return ApprovalRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        approval_type=row[2],
        approved_by=row[3],
        approved_at=row[4],
        source_message_ref=row[5],
        notes=row[6],
        invalidated_at=row[7],
        invalidation_reason=row[8],
    )


def _publish_attempt_from_row(row) -> PublishAttemptRecord:
    return PublishAttemptRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        destination=row[2],
        post_type=row[3],
        image_url=row[4],
        caption=row[5],
        container_id=row[6],
        published_media_id=row[7],
        published_url=row[8],
        status=row[9],
        status_code=row[10],
        status_message=row[11],
        image_urls=_json_list(row[12]),
        child_container_ids=_json_list(row[13]),
    )


def _published_post_snapshot_from_row(row) -> PublishedPostSnapshotRecord:
    return PublishedPostSnapshotRecord(
        id=row[0],
        draft_id=row[1],
        publish_attempt_id=row[2],
        published_media_id=row[3],
        post_type=row[4],
        final_caption=row[5],
        media_urls=json.loads(row[6]) if row[6] else [],
        media_dimensions=json.loads(row[7]) if row[7] else [],
        scheduled_for=row[8],
        actual_published_at=row[9],
        location_page_id=row[10],
        location_name=row[11],
    )


def _media_insight_snapshot_from_row(row) -> MediaInsightSnapshotRecord:
    return MediaInsightSnapshotRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        published_post_snapshot_id=int(row[2]),
        published_media_id=row[3],
        metrics=json.loads(row[4]) if row[4] else {},
        raw_payload=json.loads(row[5]) if row[5] else {},
        collected_at=row[6],
    )


def _account_metric_snapshot_from_row(row) -> AccountMetricSnapshotRecord:
    return AccountMetricSnapshotRecord(
        id=int(row[0]),
        instagram_account_id=row[1],
        username=row[2],
        follower_count=int(row[3]) if row[3] is not None else None,
        follows_count=int(row[4]) if row[4] is not None else None,
        media_count=int(row[5]) if row[5] is not None else None,
        raw_payload=json.loads(row[6]) if row[6] else {},
        collected_at=row[7],
    )


def _r2_staged_object_from_row(row) -> R2StagedObjectRecord:
    return R2StagedObjectRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        kind=row[2],
        source_path=row[3],
        bucket=row[4],
        object_key=row[5],
        public_url=row[6],
        status=row[7],
        staged_at=row[8],
        deleted_at=row[9],
        cleanup_reason=row[10],
    )


def _publish_destination_from_row(row) -> PublishDestinationRecord:
    return PublishDestinationRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        destination=row[2],
        enabled=bool(row[3]),
        platform_specific_config=json.loads(row[4]) if row[4] else {},
    )


def _draft_location_tag_from_row(row) -> DraftLocationTagRecord:
    return DraftLocationTagRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        page_id=row[2],
        name=row[3],
        source=row[4],
        status=row[5],
        skip_reason=row[6] if len(row) > 6 else None,
    )


def _conversation_thread_from_row(row) -> ConversationThreadRecord:
    return ConversationThreadRecord(
        id=int(row[0]),
        draft_id=int(row[1]) if row[1] is not None else None,
        discord_channel_id=row[2],
        status=row[3],
        last_prompt_summary=row[4],
    )


def _conversation_context_note_from_row(row) -> ConversationContextNoteRecord:
    return ConversationContextNoteRecord(
        id=int(row[0]),
        thread_id=int(row[1]),
        draft_id=int(row[2]) if row[2] is not None else None,
        summary=row[3],
    )


def _post_opportunity_from_row(row) -> PostOpportunityRecord:
    return PostOpportunityRecord(
        id=int(row[0]),
        trigger_type=row[1],
        trigger_key=row[2],
        title=row[3],
        summary=row[4],
        rationale=row[5],
        suggested_next_action=row[6],
        status=row[7],
        candidate_group_id=int(row[8]) if row[8] is not None else None,
        draft_id=int(row[9]) if row[9] is not None else None,
        due_at=row[10],
        expires_at=row[11],
        snoozed_until=row[12],
        dismissed_reason=row[13],
    )


def _guided_draft_package_from_row(row) -> GuidedDraftPackageRecord:
    return GuidedDraftPackageRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        post_type_recommendation=row[2],
        post_type_rationale=row[3],
        caption_options=_json_list(row[4]),
        hashtag_suggestions=_json_list(row[5]),
        location_text=row[6],
        alt_text=row[7],
        growth_rationale=row[8],
        context_questions=_json_list(row[9]),
        accepted_caption_index=int(row[10]) if row[10] is not None else None,
        accepted_at=row[11],
    )


def _json_list(value: Optional[str]) -> list[str]:
    if not value:
        return []
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _draft_from_row(row) -> DraftRecord:
    return DraftRecord(
        id=int(row[0]),
        candidate_group_id=int(row[1]),
        post_type=row[2],
        caption=row[3],
        hashtags_json=row[4],
        location_text=row[5],
        alt_text=row[6],
        status=row[7],
        scheduled_for=row[8],
        media_selection_confirmed_at=row[9],
    )


def _context_question_from_row(row) -> ContextQuestionRecord:
    return ContextQuestionRecord(
        id=int(row[0]),
        draft_id=int(row[1]),
        field_name=row[2],
        question_text=row[3],
        status=row[4],
        answer_text=row[5],
    )


def _lightroom_connection_from_row(row) -> LightroomConnectionRecord:
    return LightroomConnectionRecord(
        id=int(row[0]),
        catalog_path=str(row[1]),
        catalog_schema_version=None if row[2] is None else str(row[2]),
        collection_name=str(row[3]),
        collection_id_local=None if row[4] is None else int(row[4]),
        connected_at=str(row[5]),
        last_sync_at=None if row[6] is None else str(row[6]),
        status=str(row[7]),
    )
