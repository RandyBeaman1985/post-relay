from pathlib import Path

from typer.testing import CliRunner

from post_relay.cli import app
from post_relay.db import connect_db, initialize_db
from post_relay.recommendations import (
    build_candidate_rankings,
    clear_recommendation_weight_override,
    compute_recency_weight,
    list_recommendation_weights,
    retrain_recommendation_weights,
    set_recommendation_weight_override,
)


runner = CliRunner()


def test_retrain_recommendation_weights_computes_known_correlations(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    _seed_retraining_history(connection, post_count=20)

    result = retrain_recommendation_weights(
        connection,
        target_metric="saves_plus_shares",
        half_life_days=90,
        min_total_samples=10,
        confidence_threshold_n=10,
        as_of="2026-05-30T09:00:00-07:00",
    )

    weights = {(row.signal, row.bucket): row for row in result.weights}
    positive_signals = {row.signal for row in result.weights if row.weight > 0}

    assert result.total_samples == 20
    assert result.used_priors is False
    assert len(positive_signals) >= 3
    assert weights[("post_type", "carousel")].weight > 0
    assert weights[("post_type", "single_image")].weight < 0
    assert weights[("hour_of_day", "9")].weight > 0
    assert weights[("day_of_week", "1")].weight > 0
    assert weights[("lead_photo_orientation", "portrait")].weight > 0


def test_retrain_recommendation_weights_warns_on_small_sample_and_clears_non_overrides(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    _seed_retraining_history(connection, post_count=5)
    connection.execute(
        """
        insert into recommendation_weights (
            signal, bucket, weight, confidence, sample_size, target_metric, computed_at, is_override, overridden_by, notes
        ) values ('post_type', 'carousel', 1.25, 0.8, 12, 'saves_plus_shares', '2026-05-01T09:00:00-07:00', 0, null, 'old learned row')
        """
    )
    connection.commit()

    result = retrain_recommendation_weights(
        connection,
        target_metric="saves_plus_shares",
        min_total_samples=10,
        as_of="2026-05-30T09:00:00-07:00",
    )

    assert result.used_priors is True
    assert any("sample too small" in warning.lower() for warning in result.warnings)
    assert list_recommendation_weights(connection, target_metric="saves_plus_shares") == []


def test_recommendation_weight_override_persists_across_retrains_until_cleared(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    _seed_retraining_history(connection, post_count=20)

    retrain_recommendation_weights(
        connection,
        target_metric="saves_plus_shares",
        as_of="2026-05-30T09:00:00-07:00",
    )
    set_recommendation_weight_override(
        connection,
        signal="hour_of_day",
        bucket="9",
        weight=0.5,
        note="manual override",
        overridden_by="andrew",
        target_metric="saves_plus_shares",
    )

    retrain_recommendation_weights(
        connection,
        target_metric="saves_plus_shares",
        as_of="2026-05-30T09:00:00-07:00",
    )
    weights = {
        (row.signal, row.bucket): row
        for row in list_recommendation_weights(connection, target_metric="saves_plus_shares")
    }
    assert weights[("hour_of_day", "9")].is_override is True
    assert weights[("hour_of_day", "9")].weight == 0.5
    assert weights[("hour_of_day", "9")].notes == "manual override"

    clear_recommendation_weight_override(
        connection,
        signal="hour_of_day",
        bucket="9",
        target_metric="saves_plus_shares",
        as_of="2026-05-30T09:00:00-07:00",
    )
    weights = {
        (row.signal, row.bucket): row
        for row in list_recommendation_weights(connection, target_metric="saves_plus_shares")
    }
    assert weights[("hour_of_day", "9")].is_override is False
    assert weights[("hour_of_day", "9")].weight != 0.5


def test_compute_recency_weight_downweights_old_posts_below_quarter_after_180_days():
    assert compute_recency_weight(age_days=0, half_life_days=90) == 1.0
    assert compute_recency_weight(age_days=181, half_life_days=90) < 0.25


def test_candidate_rankings_cite_learned_weights_when_present(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    _seed_candidate_rows(connection, tmp_path)
    connection.execute(
        """
        insert into recommendation_weights (
            signal, bucket, weight, confidence, sample_size, target_metric, computed_at, is_override, overridden_by, notes
        ) values
            ('post_type', 'carousel', 1.4, 1.0, 12, 'saves_plus_shares', '2026-05-30T09:00:00-07:00', 0, null, null),
            ('lead_photo_orientation', 'portrait', 0.7, 0.8, 8, 'saves_plus_shares', '2026-05-30T09:00:00-07:00', 0, null, null)
        """
    )
    connection.commit()

    rankings = build_candidate_rankings(connection, limit=2)

    assert any("post_type carousel" in item and "n=12" in item for item in rankings[0].score_breakdown)
    assert any("lead_photo_orientation portrait" in item and "confidence 0.80" in item for item in rankings[0].score_breakdown)


def test_cli_recommendations_retrain_and_weights_show_are_read_only(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    _seed_retraining_history(connection, post_count=20)
    draft_count_before = connection.execute("select count(*) from drafts").fetchone()[0]
    approval_count_before = connection.execute("select count(*) from approvals").fetchone()[0]

    retrain_result = runner.invoke(app, ["recommendations", "retrain", "--db", str(db_path)])
    show_result = runner.invoke(
        app,
        ["recommendations", "weights", "show", "--signal", "post_type", "--db", str(db_path)],
    )

    draft_count_after = connection.execute("select count(*) from drafts").fetchone()[0]
    approval_count_after = connection.execute("select count(*) from approvals").fetchone()[0]
    assert retrain_result.exit_code == 0
    assert "Recommendation weights retrained" in retrain_result.output
    assert "saves_plus_shares" in retrain_result.output
    assert show_result.exit_code == 0
    assert "Stored recommendation weights" in show_result.output
    assert "post_type" in show_result.output
    assert draft_count_after == draft_count_before
    assert approval_count_after == approval_count_before


def _seed_retraining_history(connection, *, post_count: int):
    connection.execute(
        "insert into photo_sources (id, name, root, source_type) values (1, 'processed', '/tmp/photos', 'local')"
    )
    follower_count = 1000
    for snapshot_id in range(1, post_count + 1):
        is_strong = snapshot_id <= post_count // 2
        post_type = "carousel" if is_strong else "single_image"
        published_at = (
            f"2026-05-{snapshot_id:02d}T09:00:00-07:00"
            if is_strong
            else f"2026-04-{snapshot_id:02d}T18:00:00-07:00"
        )
        caption = (
            "Save this Kyoto route before the crowds. #kyoto #japan #travel #route #walk #guide"
            if is_strong
            else "Nice view."
        )
        location_page_id = "page-1" if is_strong else None
        dimensions_json = '[{"width":1080,"height":1440}]' if is_strong else '[{"width":1440,"height":1080}]'
        connection.execute(
            """
            insert into drafts (id, post_type, status, caption)
            values (?, ?, 'posted', ?)
            """,
            (snapshot_id, post_type, caption),
        )
        connection.execute(
            """
            insert into publish_attempts (id, draft_id, post_type, status, published_media_id, caption)
            values (?, ?, ?, 'published', ?, ?)
            """,
            (snapshot_id, snapshot_id, post_type, f"ig-media-{snapshot_id}", caption),
        )
        connection.execute(
            """
            insert into published_post_snapshots (
                id, draft_id, publish_attempt_id, published_media_id, post_type, final_caption,
                media_urls_json, media_dimensions_json, actual_published_at, location_page_id, location_name
            ) values (?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?)
            """,
            (
                snapshot_id,
                snapshot_id,
                snapshot_id,
                f"ig-media-{snapshot_id}",
                post_type,
                caption,
                dimensions_json,
                published_at,
                location_page_id,
                "Kyoto" if is_strong else None,
            ),
        )
        connection.execute(
            """
            insert into media_insight_snapshots (
                draft_id, published_post_snapshot_id, published_media_id, metrics_json, raw_payload_json, collected_at
            ) values (?, ?, ?, ?, '{}', ?)
            """,
            (
                snapshot_id,
                snapshot_id,
                f"ig-media-{snapshot_id}",
                '{"saved": 20, "shares": 10}' if is_strong else '{"saved": 2, "shares": 1}',
                published_at,
            ),
        )
        follower_count += 8 if is_strong else 1
        connection.execute(
            """
            insert into account_metric_snapshots (
                instagram_account_id, username, follower_count, follows_count, media_count, raw_payload_json, collected_at
            ) values ('ig-account-1', 'andrew', ?, 100, ?, '{}', ?)
            """,
            (follower_count, snapshot_id, published_at),
        )
    connection.commit()


def _seed_candidate_rows(connection, tmp_path: Path):
    photo_root = tmp_path / "photos"
    photo_root.mkdir()
    portrait_path = photo_root / "portrait.jpg"
    portrait_path.write_bytes(b"portrait")
    connection.execute(
        "insert into photo_sources (id, name, root, source_type) values (1, 'processed', ?, 'local')",
        (str(photo_root),),
    )
    connection.execute(
        """
        insert into candidate_groups (id, title, source_name, source_folder, source_year, post_type_recommendation, reason)
        values (1, 'Kyoto city route', 'processed', '2026/kyoto-city-route', 2026, 'carousel', '4 indexed photos from a city walk route folder.')
        """
    )
    connection.execute(
        """
        insert into photos (id, source_id, source_name, local_file_path, source_type, inferred_year, width, height)
        values (1, 1, 'processed', ?, 'local', 2026, 1080, 1440)
        """,
        (str(portrait_path),),
    )
    connection.execute(
        """
        insert into candidate_group_items (group_id, photo_id, sort_order, role, include_status)
        values (1, 1, 1, 'lead', 'included')
        """
    )
    connection.commit()
