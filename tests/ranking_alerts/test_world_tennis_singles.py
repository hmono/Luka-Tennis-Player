"""ATP and World Tennis singles refer to different ranking lists."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import update_rankings
from ranking_alerts.autonomous_delivery import DeliveryLedger, plan_weekly_status
from autonomous_rankings import run_cycle
from ranking_alerts.providers import DeliveryReceipt
from ranking_alerts.domain import (
    DisciplineRanking, DomainValidationError, RankingObservation, RankingsData,
    build_snapshot, rankings_from_dict, rankings_to_dict,
)
from ranking_alerts.itf_source import (
    ItfOverviewResponse, ItfProfileCapture, ItfRankingSource,
)
from ranking_alerts.storage import save_rankings


def source(*, day="28 December 2026", alternate=379, atp="missing", extra=None):
    rows = [{"name": "World Tennis Singles Ranking", "rank": alternate, "date": day}]
    if extra:
        rows.append(extra)
    if atp != "missing":
        rows.append({"name": "ATP Singles Ranking", "rank": atp, "date": "28 December 2026"})
    capture = ItfProfileCapture(
        page_title="Luka Bojicic Ono Tennis Player Profile | ITF",
        singles=ItfOverviewResponse(status=200, payload={"rankings": rows}),
        doubles=ItfOverviewResponse(status=200, payload={"rankings": [
            {"name": "ATP Doubles Ranking", "rank": 1096, "date": "28 December 2026"}
        ]}),
    )
    return ItfRankingSource(capture=lambda timeout: capture)


class WorldTennisSinglesTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.rankings = Path(temp.name) / "rankings.json"
        self.alerts = Path(temp.name) / "alerts.json"

    def collect(self, provider):
        return update_rankings.collect(
            source=provider, rankings_path=self.rankings, state_path=self.alerts,
            clock=lambda: datetime(2026, 12, 29, 22, tzinfo=timezone.utc),
        )

    def weekly(self, result, status="FRESH"):
        now = "2026-12-29T22:00:00Z"
        ledger = plan_weekly_status(DeliveryLedger(), period="2026-12-28", last_verified_date="2026-12-28",
            checked_at=now, now=now, status=status, rankings=result.rankings)
        return ledger.events[0]["message"]

    def test_omission_and_explicit_unranked_are_different_in_both_messages(self):
        for raw, expected in (("missing", "posição ATP não confirmada"), (None, "sem classificação ATP")):
            with self.subTest(atp=raw):
                result = self.collect(source(atp=raw))
                item = result.snapshot
                self.assertIsNone(item.singles.rank)
                self.assertIsNone(item.singles.points)
                self.assertEqual(1827, item.singles.career_high_rank)
                self.assertEqual(1096, item.doubles.rank)
                self.assertEqual(379, item.world_tennis_singles_rank)
                self.assertEqual({"rank": 379, "ranking_date": "2026-12-28"},
                                 result.source_telemetry["world_tennis_singles"])
                digest = update_rankings._message_for_snapshot(result.rankings, item, "weekly_digest")
                for msg in (digest, self.weekly(result)):
                    self.assertIn(expected, msg)
                    self.assertIn("#1.827", msg)
                    self.assertIn("#1.096", msg)
                    self.assertIn("Simples ITF World Tennis: #379", msg)
                    self.assertEqual(1, msg.count("#379"))
                    self.assertNotIn("saiu do ranking", msg)
                    self.assertNotIn("Novo career high", msg)
                self.assertNotIn("#379", self.weekly(result, "SOURCE_ERROR"))

    def test_stale_ambiguous_and_malformed_itf_rank_never_replace_atp_or_block_doubles(self):
        for kwargs in ({"day": "21 December 2026"}, {"day": "04 January 2027"},
                       {"day": None}, {"alternate": True}, {"alternate": 0}, {"alternate": -1},
                       {"alternate": "379"}, {"alternate": None}, {"extra": {
                           "name": "World Tennis Singles Ranking", "rank": 380, "date": "28 December 2026"}}):
            with self.subTest(kwargs=kwargs):
                item = source(**kwargs).fetch()
                self.assertIsNone(item.world_tennis_singles_rank)
                self.assertEqual("unavailable", item.singles.status)
                self.assertEqual(1096, item.doubles.rank)

    def test_confirmed_atp_position_takes_priority(self):
        item = self.collect(source(atp=2134)).snapshot
        self.assertEqual(2134, item.singles.rank)
        self.assertIsNone(item.world_tennis_singles_rank)
        self.assertEqual(1827, item.singles.career_high_rank)

    def test_verified_report_survives_omission_only_for_same_edition(self):
        verified = RankingObservation(atp_id="B0UF", name="Luka Bojicic Ono",
            source="itf-atp-report", ranking_date="2026-12-28", world_tennis_singles_rank=379,
            singles=DisciplineRanking(rank=None, points=None, career_high_rank=1827, career_high_date="2025-12-01"),
            doubles=DisciplineRanking(rank=1096, points=None, career_high_rank=1061, career_high_date="2026-11-30"))
        record = build_snapshot(verified, "2026-12-29T20:36:32Z")
        save_rankings(self.rankings, RankingsData(snapshots=(record,)))
        self.assertEqual("unchanged", self.collect(source()).snapshot_status)
        self.assertEqual(2134, self.collect(source(atp=2134)).snapshot.singles.rank)
        prior = build_snapshot(replace(verified, ranking_date="2026-12-21"), "2026-12-22T12:00:00Z")
        other = update_rankings._observation_from_source(source(alternate=413), RankingsData(snapshots=(prior,)),
            baseline_path=update_rankings.DEFAULT_BASELINE_PATH)
        self.assertEqual("unavailable", other.singles.availability)
        self.assertEqual(413, other.world_tennis_singles_rank)

    def test_repeated_poll_and_same_edition_correction_do_not_resend(self):
        root = self.rankings.parent
        (root / "data").mkdir()
        copyfile(SCRIPTS.parent / "data/ranking_career_high_baseline.json",
                 root / "data/ranking_career_high_baseline.json")
        messages = []

        class Provider:
            name = "callmebot"
            last_attempt_count = 1

            def send(self, *, message, event_id):
                messages.append((event_id, message))
                return DeliveryReceipt(provider=self.name, accepted_at="2026-12-29T22:00:00Z", http_status=200)

        for minute, position in enumerate((379, 379, 380)):
            now = datetime(2026, 12, 29, 22, minute, tzinfo=timezone.utc)
            result = run_cycle(source=source(alternate=position), root=root, now=lambda: now,
                               provider_factory=Provider, checkpoint=lambda: None)
            self.assertIsNone(result["error_code"])
        self.assertCountEqual(["edition:2026-12-28", "status:2026-12-28"], [k for k, _ in messages])
        for _, message in messages:
            self.assertIn("Simples ITF World Tennis: #379", message)
            self.assertIn("#1.827", message)
            self.assertIn("#1.096", message)

    def test_itf_position_is_persisted_separately_and_validated(self):
        result = self.collect(source())
        data = rankings_to_dict(result.rankings)
        self.assertEqual(result.rankings, rankings_from_dict(data))
        self.assertEqual("unchanged", self.collect(source()).snapshot_status)
        for rank in (True, 0, "3", 42):
            with self.subTest(rank=rank), self.assertRaises(DomainValidationError):
                data["snapshots"][0]["world_tennis_singles_rank"] = rank
                rankings_from_dict(data)
