from __future__ import annotations

import sys
import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime
from io import StringIO
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import update_rankings
from ranking_alerts.domain import DisciplineRanking, RankingAlertState, RankingObservation, RankingsData
from ranking_alerts.providers import DeliveryError
from ranking_alerts.source import RankingSourceError, RawDisciplineRanking, RawRankingObservation
from ranking_alerts.storage import load_alert_state, load_rankings
from ranking_alerts.freshness import DEFAULT_CALENDAR_PATH, FreshnessState, calendar_from_dict


def observation(
    ranking_date: str,
    *,
    singles_rank: int = 2000,
    singles_points: int = 5,
    doubles_rank: int = 1900,
    doubles_points: int = 6,
    source: str = "atptour",
) -> RankingObservation:
    return RankingObservation(
        atp_id="B0UF",
        name="Luka Bojicic Ono",
        ranking_date=ranking_date,
        singles=DisciplineRanking(
            rank=singles_rank,
            points=singles_points,
            career_high_rank=min(1800, singles_rank),
            career_high_date="2025-12-01",
        ),
        doubles=DisciplineRanking(
            rank=doubles_rank,
            points=doubles_points,
            career_high_rank=min(1700, doubles_rank),
            career_high_date="2025-07-28",
        ),
        source=source,
    )


class FakeSource:
    def __init__(self, value: RankingObservation):
        self.value = value

    def fetch(self) -> RankingObservation:
        return self.value


class RawFakeSource:
    name = "atp-pdf"

    def __init__(self, value: RawRankingObservation):
        self.value = value

    def fetch(self) -> RawRankingObservation:
        return self.value


class FailingProvider:
    name = "callmebot"
    last_attempt_count = 4

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def send(self, *, message: str, event_id: str):
        self.messages.append((event_id, message))
        raise DeliveryError("http_500", 4)


class UpdateRankingsIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        self.rankings_path = root / "data" / "rankings.json"
        self.state_path = root / "automation" / "state" / "ranking_alerts.json"
        # Synthetic calendar for old integration fixtures, independently of
        # the bounded, reviewed production sprint calendar.
        config = json.loads(DEFAULT_CALENDAR_PATH.read_text())
        config.update(valid_from="2026-01-01", valid_until="2026-12-31")
        self.calendar = calendar_from_dict(config)

    def collect(self, value: RankingObservation, captured_at: str):
        return update_rankings.collect(
            source=FakeSource(value),
            rankings_path=self.rankings_path,
            state_path=self.state_path,
            captured_at=captured_at,
            clock=lambda: datetime.fromisoformat(captured_at.replace("Z", "+00:00")),
            calendar=self.calendar,
        )

    def test_bootstrap_is_persisted_with_a_digest_without_deltas(self) -> None:
        outcome = self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")

        self.assertEqual("created", outcome.snapshot_status)
        self.assertEqual("created", outcome.outbox_status)
        self.assertEqual(1, len(load_rankings(self.rankings_path).snapshots))
        outbox = load_alert_state(self.state_path, outcome.rankings).outbox
        self.assertEqual(("weekly_digest",), tuple(item.event_type for item in outbox))
        message = update_rankings._message_for_snapshot(outcome.rankings, outcome.snapshot, "weekly_digest")
        self.assertIn("ATP Ranking — 2026-08-31", message)
        self.assertIn("Singles: #2.000 | 5 pts | CH #1.800 (2025-12-01)", message)
        self.assertNotIn("(", message.splitlines()[1].split(" | ")[0])

    def test_unchanged_publication_still_produces_a_weekly_digest(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        outcome = self.collect(observation("2026-09-07"), "2026-09-07T12:00:00Z")

        self.assertEqual("created", outcome.outbox_status)
        self.assertEqual("weekly_digest", outcome.state.outbox[-1].event_type)
        message = update_rankings.format_message(outcome.snapshot, outcome.delta)
        self.assertIn("Singles: #2.000 (sem alteração) | 5 pts (0) | CH #1.800 (2025-12-01)", message)
        self.assertIn("Doubles: #1.900 (sem alteração) | 6 pts (0) | CH #1.700 (2025-07-28)", message)

    def test_same_publication_recollected_is_silent(self) -> None:
        value = observation("2026-08-31")
        self.collect(value, "2026-08-31T12:00:00Z")
        outcome = self.collect(value, "2026-09-07T12:00:00Z")

        self.assertEqual("unchanged", outcome.snapshot_status)
        self.assertEqual("none", outcome.outbox_status)
        self.assertEqual(1, len(outcome.state.outbox))

    def test_identical_observation_is_idempotent(self) -> None:
        value = observation("2026-08-31")
        self.collect(value, "2026-08-31T12:00:00Z")
        outcome = self.collect(value, "2026-08-31T13:00:00Z")

        self.assertEqual("unchanged", outcome.snapshot_status)
        self.assertEqual(1, len(load_rankings(self.rankings_path).snapshots))

    def test_stale_publication_after_cutoff_preserves_both_files(self) -> None:
        self.collect(observation("2026-09-28"), "2026-09-29T12:00:00Z")
        before = (self.rankings_path.read_bytes(), self.state_path.read_bytes())
        with self.assertRaises(RankingSourceError) as raised:
            self.collect(observation("2026-09-28"), "2026-10-08T15:00:00Z")
        self.assertEqual("ranking_source_stale", raised.exception.code)
        assessment = raised.exception.freshness
        self.assertEqual(FreshnessState.STALE, assessment.state)
        self.assertEqual("2026-10-05", assessment.expected_date)
        self.assertEqual("2026-09-28", assessment.last_valid_date)
        self.assertEqual(before, (self.rankings_path.read_bytes(), self.state_path.read_bytes()))

    def test_pending_then_fresh_new_edition_with_identical_ranks_is_one_digest(self) -> None:
        previous = observation("2026-09-28")
        self.collect(previous, "2026-09-29T12:00:00Z")
        pending = self.collect(previous, "2026-10-06T12:00:00Z")
        self.assertEqual(FreshnessState.PENDING_PUBLICATION, pending.freshness.state)
        self.assertEqual("none", pending.outbox_status)
        published = self.collect(replace(previous, ranking_date="2026-10-05"), "2026-10-07T12:00:00Z")
        self.assertEqual(FreshnessState.FRESH, published.freshness.state)
        self.assertEqual(2, len(published.state.outbox))
        repeated = self.collect(replace(previous, ranking_date="2026-10-05"), "2026-10-08T12:00:00Z")
        self.assertEqual("none", repeated.outbox_status)
        self.assertEqual(2, len(repeated.state.outbox))

    def test_future_and_unexpected_edition_leave_files_untouched(self) -> None:
        self.collect(observation("2026-09-28"), "2026-09-29T12:00:00Z")
        before = (self.rankings_path.read_bytes(), self.state_path.read_bytes())
        for edition in ("2026-10-12", "2026-10-06"):
            with self.subTest(edition=edition), self.assertRaises(RankingSourceError) as raised:
                self.collect(observation(edition), "2026-10-08T15:00:00Z")
            self.assertEqual(FreshnessState.SOURCE_ERROR, raised.exception.freshness.state)
            self.assertEqual(before, (self.rankings_path.read_bytes(), self.state_path.read_bytes()))

    def test_source_failure_has_assessment_and_dry_run_never_writes(self) -> None:
        class IncompleteSource:
            def fetch(self):
                raise RankingSourceError("ranking_source_incomplete")
        with self.assertRaises(RankingSourceError) as raised:
            update_rankings.dry_run(
                source=IncompleteSource(),
                rankings_path=self.rankings_path,
                state_path=self.state_path,
                clock=lambda: datetime.fromisoformat("2026-10-08T15:00:00+00:00"),
            )
        self.assertEqual(FreshnessState.SOURCE_ERROR, raised.exception.freshness.state)
        self.assertFalse(self.rankings_path.exists())
        self.assertFalse(self.state_path.exists())

    def test_cli_failure_still_reports_source_telemetry_without_mutating_state(self) -> None:
        self.collect(observation("2026-10-05"), "2026-10-06T12:00:00Z")
        before = (self.rankings_path.read_bytes(), self.state_path.read_bytes())
        source = FakeSource(observation("2026-10-19"))
        source.last_telemetry = {"source": "itf", "source_ranking_date": "2026-10-19", "singles": {"http_status": 200, "ranking_date": "2026-10-19"}, "body": "private"}
        summary = Path(self.temp_dir.name) / "summary.md"
        output = StringIO()
        with patch.object(update_rankings, "_selected_source", return_value=source), patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}), redirect_stdout(output), redirect_stderr(StringIO()):
            code = update_rankings.main(
                ["dry-run", "--source", "itf", "--rankings-path", str(self.rankings_path), "--state-path", str(self.state_path)],
                clock=lambda: datetime.fromisoformat("2026-10-14T12:00:00+00:00"),
            )
        self.assertEqual(1, code)
        self.assertIn("source_telemetry=", output.getvalue())
        self.assertIn("SOURCE_ERROR", summary.read_text())
        self.assertIn("ranking_source_future", summary.read_text())
        self.assertNotIn("private", summary.read_text())
        self.assertEqual(before, (self.rankings_path.read_bytes(), self.state_path.read_bytes()))

    def test_cli_schedule_summary_does_not_collect_send_or_write_state(self) -> None:
        metadata = Path(self.temp_dir.name) / "run.json"
        metadata.write_text(json.dumps({"created_at": "2026-10-13T12:10:00Z", "run_started_at": "2026-10-13T13:30:00Z"}))
        summary = Path(self.temp_dir.name) / "summary.md"
        with patch.object(update_rankings, "_selected_source") as source, patch.object(update_rankings.CallMeBotProvider, "from_env") as provider, patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}), redirect_stdout(StringIO()):
            code = update_rankings.main(["telemetry", "--event-name", "schedule", "--run-metadata", str(metadata), "--rankings-path", str(self.rankings_path), "--state-path", str(self.state_path)])
        self.assertEqual(0, code)
        source.assert_not_called()
        provider.assert_not_called()
        self.assertIn("DELAY >60 minutes", summary.read_text())
        self.assertFalse(self.rankings_path.exists())
        self.assertFalse(self.state_path.exists())

    def test_change_creates_one_aggregated_pending_item(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        outcome = self.collect(
            observation("2026-09-07", singles_rank=1990, singles_points=7),
            "2026-09-07T12:00:00Z",
        )

        self.assertEqual("created", outcome.outbox_status)
        self.assertEqual(2, len(outcome.state.outbox))
        self.assertEqual(outcome.snapshot.id, outcome.state.outbox[-1].snapshot_id)
        self.assertEqual("weekly_digest", outcome.state.outbox[-1].event_type)

    def test_revision_supersedes_unsent_intent_for_same_date(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        first = self.collect(
            observation("2026-09-07", singles_rank=1990),
            "2026-09-07T12:00:00Z",
        )
        revised = self.collect(
            observation("2026-09-07", singles_rank=1985),
            "2026-09-07T13:00:00Z",
        )

        self.assertEqual("revised", revised.snapshot_status)
        self.assertEqual(3, len(revised.state.outbox))
        self.assertEqual(revised.state.outbox[-1].id, revised.state.outbox[-2].superseded_by)
        self.assertFalse(revised.state.outbox[-2].retryable)
        self.assertNotEqual(first.state.outbox[-1].id, revised.state.outbox[-1].id)
        self.assertEqual(revised.snapshot.id, revised.state.outbox[-1].snapshot_id)

    def test_dry_run_does_not_create_or_change_files(self) -> None:
        outcome = update_rankings.dry_run(
            source=FakeSource(observation("2026-08-31")),
            rankings_path=self.rankings_path,
            state_path=self.state_path,
            captured_at="2026-08-31T12:00:00Z",
            clock=lambda: datetime.fromisoformat("2026-08-31T12:00:00+00:00"),
            calendar=self.calendar,
        )

        self.assertEqual("created", outcome.snapshot_status)
        self.assertFalse(self.rankings_path.exists())
        self.assertFalse(self.state_path.exists())

    def test_provider_change_with_same_sporting_content_is_unchanged(self) -> None:
        original = observation("2026-08-31")
        self.collect(original, "2026-08-31T12:00:00Z")

        outcome = self.collect(
            replace(original, source="atp-pdf"),
            "2026-08-31T13:00:00Z",
        )

        self.assertEqual("unchanged", outcome.snapshot_status)
        self.assertEqual("atptour", outcome.snapshot.source)
        self.assertEqual(1, len(outcome.rankings.snapshots))

    def test_revision_returning_to_previous_week_still_corrects_last_delivered_rank(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        changed = self.collect(
            observation("2026-09-07", singles_rank=1990),
            "2026-09-07T12:00:00Z",
        )
        sent_item = replace(
            changed.state.outbox[-1],
            status="sent",
            sent_at="2026-09-07T12:05:00Z",
        )

        state = RankingAlertState(outbox=(changed.state.outbox[0], sent_item))
        outcome = update_rankings.plan_collection(
            changed.rankings,
            state,
            observation("2026-09-07", singles_rank=2000),
            captured_at="2026-09-07T13:00:00Z",
        )

        self.assertEqual("revised", outcome.snapshot_status)
        self.assertEqual("created", outcome.outbox_status)
        self.assertEqual(state.outbox, outcome.state.outbox[:2])
        self.assertEqual("ranking_correction", outcome.state.outbox[-1].event_type)

    def test_new_revision_supersedes_pending_correction_preserving_accepted_receipt(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        changed = self.collect(observation("2026-09-07", singles_rank=1990), "2026-09-07T12:00:00Z")
        sent = replace(changed.state.outbox[-1], status="sent", sent_at="2026-09-07T12:05:00Z")
        state = RankingAlertState(outbox=(changed.state.outbox[0], sent))
        first = update_rankings.plan_collection(changed.rankings, state,
            observation("2026-09-07", singles_rank=1980), captured_at="2026-09-07T13:00:00Z")
        latest = update_rankings.plan_collection(first.rankings, first.state,
            observation("2026-09-07", singles_rank=1970), captured_at="2026-09-07T14:00:00Z")
        self.assertEqual(sent, next(item for item in latest.state.outbox if item.id == sent.id))
        corrections = [item for item in latest.state.outbox if item.event_type == "ranking_correction"]
        self.assertEqual(2, len(corrections))
        self.assertEqual(corrections[1].id, corrections[0].superseded_by)
        self.assertFalse(update_rankings._sendable(corrections[0]))
        self.assertTrue(update_rankings._sendable(corrections[1]))

    def test_sent_date_with_effective_delta_creates_a_correction_message(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        changed = self.collect(observation("2026-09-07", singles_rank=1990), "2026-09-07T12:00:00Z")
        sent_item = replace(changed.state.outbox[-1], status="sent", sent_at="2026-09-07T12:05:00Z")

        outcome = update_rankings.plan_collection(
            changed.rankings,
            RankingAlertState(outbox=(changed.state.outbox[0], sent_item)),
            observation("2026-09-07", singles_rank=1985),
            captured_at="2026-09-07T13:00:00Z",
        )

        self.assertEqual("created", outcome.outbox_status)
        self.assertEqual("ranking_correction", outcome.state.outbox[-1].event_type)
        message = update_rankings._message_for_snapshot(outcome.rankings, outcome.snapshot, "ranking_correction")
        self.assertTrue(message.startswith("Correção ATP Ranking — 2026-09-07"))
        preview = StringIO()
        with redirect_stdout(preview):
            update_rankings._print_outcome(outcome, show_message=True)
        self.assertIn(message, preview.getvalue())

    def test_raw_source_is_converted_then_enriched_before_planning(self) -> None:
        raw = RawRankingObservation(
            source="atp-pdf",
            atp_id="B0UF",
            name="Luka Bojicic Ono",
            ranking_date="2026-08-31",
            singles=RawDisciplineRanking(status="ranked", rank=2000, points=5),
            doubles=RawDisciplineRanking(status="ranked", rank=1900, points=6),
        )
        enriched = replace(observation("2026-08-31"), source="atp-pdf")
        baseline_path = Path(self.temp_dir.name) / "baseline.json"

        with patch.object(update_rankings, "enrich_with_baseline", return_value=enriched) as enrich:
            converted = update_rankings._observation_from_source(
                RawFakeSource(raw),
                RankingsData(),
                baseline_path=baseline_path,
            )

        self.assertEqual(enriched, converted)
        supplied = enrich.call_args.args[0]
        self.assertEqual("atp-pdf", supplied.source)
        self.assertIsNone(supplied.singles.career_high_rank)
        enrich.assert_called_once_with(supplied, history=(), baseline_path=baseline_path)

    def test_raw_unavailable_status_reaches_enrichment(self) -> None:
        raw = RawRankingObservation(source="atp-pdf", atp_id="B0UF", name="Luka Bojicic Ono",
            ranking_date="2026-08-31",
            singles=RawDisciplineRanking(status="unavailable", rank=None, points=None),
            doubles=RawDisciplineRanking(status="ranked", rank=1900, points=None))
        with patch.object(update_rankings, "enrich_with_baseline", side_effect=lambda value, **kwargs: value):
            converted = update_rankings._observation_from_source(RawFakeSource(raw), RankingsData(), baseline_path=Path(self.temp_dir.name) / "baseline.json")
        self.assertEqual("unavailable", converted.singles.availability)
        self.assertEqual("confirmed", converted.doubles.availability)

    def test_raw_source_rejects_provider_name_mismatch_and_stale_date(self) -> None:
        raw = RawRankingObservation(
            source="atp-pdf",
            atp_id="B0UF",
            name="Luka Bojicic Ono",
            ranking_date="2026-08-31",
            singles=RawDisciplineRanking(status="ranked", rank=2000, points=5),
            doubles=RawDisciplineRanking(status="ranked", rank=1900, points=6),
        )
        mismatched = RawFakeSource(raw)
        mismatched.name = "different-provider"
        with self.assertRaisesRegex(RankingSourceError, "ranking_source_identity_mismatch"):
            update_rankings._observation_from_source(
                mismatched,
                RankingsData(),
                baseline_path=Path(self.temp_dir.name) / "baseline.json",
            )

        latest = self.collect(observation("2026-09-07"), "2026-09-07T12:00:00Z")
        with self.assertRaisesRegex(RankingSourceError, "ranking_source_stale"):
            update_rankings._observation_from_source(
                RawFakeSource(raw),
                latest.rankings,
                baseline_path=Path(self.temp_dir.name) / "baseline.json",
            )

    def test_invalid_baseline_leaves_rankings_and_outbox_byte_for_byte_unchanged(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        before_rankings = self.rankings_path.read_bytes()
        before_state = self.state_path.read_bytes()
        raw = RawRankingObservation(
            source="atp-pdf",
            atp_id="B0UF",
            name="Luka Bojicic Ono",
            ranking_date="2026-09-07",
            singles=RawDisciplineRanking(status="ranked", rank=1990, points=7),
            doubles=RawDisciplineRanking(status="ranked", rank=1900, points=6),
        )

        with self.assertRaisesRegex(
            update_rankings.CareerHighBaselineError,
            "career_high_baseline_invalid",
        ):
            update_rankings.collect(
                source=RawFakeSource(raw),
                rankings_path=self.rankings_path,
                state_path=self.state_path,
                baseline_path=Path(self.temp_dir.name) / "missing-baseline.json",
                captured_at="2026-09-07T12:00:00Z",
                clock=lambda: datetime.fromisoformat("2026-09-07T12:00:00+00:00"),
                calendar=self.calendar,
            )

        self.assertEqual(before_rankings, self.rankings_path.read_bytes())
        self.assertEqual(before_state, self.state_path.read_bytes())

    def test_cli_requires_explicit_source_and_keeps_fixture_path(self) -> None:
        parser = update_rankings.build_parser()
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["collect"])

        selected = parser.parse_args(["collect", "--source", "itf"])
        fixture = parser.parse_args(["dry-run", "--fixture", "ranking.json"])

        self.assertEqual("itf", selected.source)
        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["collect", "--source", "atp-pdf"])
        self.assertEqual("ranking.json", fixture.fixture)

    def test_deliver_cli_skips_provider_config_when_nothing_is_pending(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            code = update_rankings.main(
                [
                    "deliver",
                    "--provider",
                    "callmebot",
                    "--rankings-path",
                    str(self.rankings_path),
                    "--state-path",
                    str(self.state_path),
                ]
            )

        self.assertEqual(0, code)

    def test_pointless_observations_produce_rank_only_messages(self) -> None:
        first = replace(
            observation("2026-08-31", source="itf"),
            singles=DisciplineRanking(rank=2205, points=None, career_high_rank=1827, career_high_date="2025-12-01"),
            doubles=DisciplineRanking(rank=1460, points=None, career_high_rank=1407, career_high_date="2026-06-22"),
        )
        second = replace(
            first,
            ranking_date="2026-09-07",
            singles=DisciplineRanking(rank=2190, points=None, career_high_rank=1827, career_high_date="2025-12-01"),
        )
        self.collect(first, "2026-08-31T12:00:00Z")
        outcome = self.collect(second, "2026-09-07T12:00:00Z")

        self.assertEqual("created", outcome.outbox_status)
        message = update_rankings.format_message(outcome.snapshot, outcome.delta)
        self.assertIn("Singles: #2.190 (+15) | CH #1.827 (2025-12-01)", message)
        self.assertIn("Doubles: #1.460 (sem alteração) | CH #1.407 (2026-06-22)", message)
        self.assertNotIn("pts", message)

    def test_delivery_failure_is_persisted_for_current_edition_preserving_backlog(self) -> None:
        self.collect(observation("2026-08-31"), "2026-08-31T12:00:00Z")
        self.collect(observation("2026-09-07", singles_rank=1990), "2026-09-07T12:00:00Z")
        self.collect(observation("2026-09-14", singles_rank=1980), "2026-09-14T12:00:00Z")
        older = load_alert_state(self.state_path, load_rankings(self.rankings_path)).outbox[:-1]
        provider = FailingProvider()

        with self.assertRaises(DeliveryError):
            update_rankings.deliver(
                provider=provider,
                rankings_path=self.rankings_path,
                state_path=self.state_path,
            )

        rankings = load_rankings(self.rankings_path)
        state = load_alert_state(self.state_path, rankings)
        self.assertEqual(1, len(provider.messages))
        self.assertEqual(older, state.outbox[:-1])
        self.assertEqual(4, state.outbox[-1].attempts)
        self.assertEqual("http_500", state.outbox[-1].last_error_code)
        self.assertFalse(state.outbox[-1].retryable)
        self.assertEqual("pending", state.outbox[-1].status)


if __name__ == "__main__":
    unittest.main()
