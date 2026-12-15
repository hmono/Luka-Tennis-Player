from __future__ import annotations

import unittest
import json
from dataclasses import replace

from scripts.ranking_alerts.itf_source import (
    ItfOverviewResponse,
    ItfProfileCapture,
    ItfRankingSource,
    overview_path,
    parse_capture,
    capture_telemetry,
    ITF_BASE_URL,
    PROFILE_PATH,
)
from scripts.ranking_alerts.source import RankingSourceError

TITLE = "Luka Bojicic Ono Tennis Player Profile | ITF"

# Sanitized copies of the 2026-09-24 qualification probe replies.
SINGLES_PAYLOAD = {
    "rankings": [
        {"name": "ATP Singles Ranking", "rank": 2205, "date": "21 September 2026"},
        {"name": "World Tennis Singles Ranking", "rank": 379, "date": "21 September 2026"},
    ],
    "careerHighRankings": [
        {"name": "ATP Singles Ranking", "rank": 1827, "date": "01 December 2025"},
        {"name": "World Tennis Singles Ranking", "rank": 338, "date": "06 July 2026"},
    ],
    "years": [2026, 2025],
    "title": "Professional win-loss record",
}
DOUBLES_PAYLOAD = {
    "rankings": [{"name": "ATP Doubles Ranking", "rank": 1460, "date": "21 September 2026"}],
    "careerHighRankings": [{"name": "ATP Doubles Ranking", "rank": 1407, "date": "22 June 2026"}],
    "years": [2026, 2025],
    "title": "Professional win-loss record",
}


def capture(
    *,
    title: str = TITLE,
    singles: object = SINGLES_PAYLOAD,
    doubles: object = DOUBLES_PAYLOAD,
    singles_status: int = 200,
    doubles_status: int = 200,
) -> ItfProfileCapture:
    return ItfProfileCapture(
        page_title=title,
        singles=ItfOverviewResponse(status=singles_status, payload=singles),
        doubles=ItfOverviewResponse(status=doubles_status, payload=doubles),
    )


class ItfParserTests(unittest.TestCase):
    def test_navigation_and_challenge_failures_are_not_identity_mismatches(self) -> None:
        cases = (
            (replace(capture(), navigation_status=403), "ranking_source_blocked"),
            (replace(capture(), navigation_error="ranking_source_navigation"), "ranking_source_navigation"),
            (replace(capture(), final_url="https://example.com/?token=secret"), "ranking_source_redirect"),
            (capture(title="Just a moment..."), "ranking_source_blocked"),
            (capture(title="Unknown", singles=None), "ranking_source_schema_changed"),
            (replace(capture(), dom_identity="Another athlete"), "ranking_source_identity_mismatch"),
            (capture(title="Someone else mentions Luka Bojicic Ono"), "ranking_source_identity_mismatch"),
        )
        for value, code in cases:
            with self.subTest(code=code), self.assertRaises(RankingSourceError) as raised:
                parse_capture(value)
            self.assertEqual(code, raised.exception.code)

    def test_correct_dom_identity_and_verified_profile_url_are_accepted(self) -> None:
        value = replace(capture(), final_url=ITF_BASE_URL + PROFILE_PATH + "?ignored=true", dom_identity="Luka Bojicic Ono Men's Singles Overview")
        self.assertEqual("B0UF", parse_capture(value).atp_id)

    def test_live_capture_requires_dom_identity_and_rejects_name_prefixes(self) -> None:
        for name, code in ((None, "ranking_source_incomplete"), ("", "ranking_source_incomplete"), ("Luka Bojicic Ono Junior", "ranking_source_identity_mismatch")):
            value = replace(capture(), final_url=ITF_BASE_URL + PROFILE_PATH, dom_identity=name)
            with self.subTest(name=name), self.assertRaises(RankingSourceError) as raised:
                parse_capture(value)
            self.assertEqual(code, raised.exception.code)

    def test_title_prefix_and_different_itf_id_fail_closed(self) -> None:
        for value, code in (
            (capture(title="Luka Bojicic Ono Junior Tennis Player Profile | ITF"), "ranking_source_identity_mismatch"),
            (replace(capture(), final_url=(ITF_BASE_URL + PROFILE_PATH).replace("800625103", "800625104"),
                     dom_identity="Luka Bojicic Ono"), "ranking_source_redirect"),
        ):
            with self.subTest(code=code), self.assertRaises(RankingSourceError) as error:
                parse_capture(value)
            self.assertEqual(code, error.exception.code)

    def test_telemetry_redacts_arbitrary_text_urls_and_nonallowlisted_headers(self) -> None:
        value = replace(
            capture(title="secret-title"),
            final_url="https://user:secret@example.com/path?token=secret#secret",
            dom_identity="secret DOM contents",
            cache_headers={"Set-Cookie": "secret-cookie", "Authorization": "secret-token", "Date": "Mon, 12 Oct 2026 20:43:30 GMT", "Age": "42", "ETag": "bad\nsecret"},
            singles=ItfOverviewResponse(status=200, payload=SINGLES_PAYLOAD, cache_headers={"set-cookie": "secret", "cache-control": "no-cache"}),
        )
        telemetry = capture_telemetry(value)
        encoded = json.dumps(telemetry)
        self.assertNotIn("secret", encoded)
        self.assertEqual({"Date": "Mon, 12 Oct 2026 20:43:30 GMT", "Age": "42"}, telemetry["cache_headers"])
        self.assertEqual("2026-09-21", telemetry["singles"]["ranking_date"])
        self.assertEqual({"Cache-Control": "no-cache"}, telemetry["singles"]["cache_headers"])

    def test_telemetry_records_mismatched_edition_dates_without_accepting_them(self) -> None:
        value = capture(doubles={"rankings": [{"name": "ATP Doubles Ranking", "rank": 1460, "date": "14 September 2026"}]})
        telemetry = capture_telemetry(value)
        self.assertEqual("2026-09-21", telemetry["singles"]["ranking_date"])
        self.assertEqual("2026-09-14", telemetry["doubles"]["ranking_date"])
        with self.assertRaises(RankingSourceError):
            parse_capture(value)

    def test_valid_capture_normalizes_both_disciplines_without_points(self) -> None:
        observation = parse_capture(capture())

        self.assertEqual("itf", observation.source)
        self.assertEqual("B0UF", observation.atp_id)
        self.assertEqual("2026-09-21", observation.ranking_date)
        self.assertEqual(("ranked", 2205, None), (observation.singles.status, observation.singles.rank, observation.singles.points))
        self.assertEqual(("ranked", 1460, None), (observation.doubles.status, observation.doubles.rank, observation.doubles.points))

    def test_endpoints_are_fixed_per_discipline(self) -> None:
        self.assertIn("matchTypeCode=S", overview_path("singles"))
        self.assertIn("matchTypeCode=D", overview_path("doubles"))
        self.assertIn("playerId=800625103", overview_path("singles"))

    def test_identity_mismatch_when_profile_belongs_to_another_player(self) -> None:
        with self.assertRaises(RankingSourceError) as raised:
            parse_capture(capture(title="Someone Else Tennis Player Profile | ITF"))
        self.assertEqual("ranking_source_identity_mismatch", raised.exception.code)

    def test_http_statuses_map_to_sanitized_codes(self) -> None:
        for status, code in ((403, "ranking_source_blocked"), (429, "ranking_source_rate_limited"), (500, "ranking_source_incomplete")):
            with self.subTest(status=status), self.assertRaises(RankingSourceError) as raised:
                parse_capture(capture(singles=None, singles_status=status))
            self.assertEqual(code, raised.exception.code)

    def test_missing_atp_entry_is_unavailable_not_unranked(self) -> None:
        for discipline in ("singles", "doubles"):
            value = capture(**{discipline: {"rankings": [], "careerHighRankings": []}})
            with self.subTest(discipline=discipline):
                observation = parse_capture(value)
                self.assertEqual("unavailable", getattr(observation, discipline).status)
                self.assertIsNone(getattr(observation, discipline).rank)
                self.assertIsNone(capture_telemetry(value)[discipline]["ranking_date"])

    def test_world_tennis_migration_keeps_strict_origin_and_identity(self) -> None:
        for host in ("www.world.tennis", "www.itftennis.com"):
            value = replace(capture(), final_url="https://" + host + PROFILE_PATH,
                            dom_identity="Luka Bojicic Ono")
            self.assertEqual("B0UF", parse_capture(value).atp_id)
        for origin in ("http://www.world.tennis", "https://world.tennis.example.com",
                       "https://www.world.tennis@evil.example", "https://user@www.world.tennis"):
            with self.subTest(origin=origin), self.assertRaises(RankingSourceError):
                parse_capture(replace(capture(), final_url=origin + PROFILE_PATH,
                                      dom_identity="Luka Bojicic Ono"))

    def test_december_live_shape_preserves_doubles_without_inventing_singles(self) -> None:
        value = capture(
            singles={"rankings": [{"name": "World Tennis Singles Ranking", "rank": 331,
                                    "date": "14 December 2026"}]},
            doubles={"rankings": [{"name": "ATP Doubles Ranking", "rank": 1078,
                                    "date": "14 December 2026"}]},
        )
        observation = parse_capture(value)
        self.assertEqual("2026-12-14", observation.ranking_date)
        self.assertEqual(1078, observation.doubles.rank)
        self.assertEqual("unavailable", observation.singles.status)
        self.assertIsNone(observation.singles.rank)
        self.assertIsNone(capture_telemetry(value)["singles"]["ranking_date"])

    def test_explicit_dated_null_rank_is_unranked_in_same_publication(self) -> None:
        value = capture(doubles={"rankings": [{"name": "ATP Doubles Ranking", "rank": None, "date": "21 September 2026"}]})
        observation = parse_capture(value)
        self.assertEqual("unranked", observation.doubles.status)
        self.assertIsNone(observation.doubles.rank)
        self.assertEqual("2026-09-21", observation.ranking_date)

    def test_malformed_reply_fails_closed(self) -> None:
        for payload in (None, "html", {"rankings": "x"}, {"other": []}):
            with self.subTest(payload=payload), self.assertRaises(RankingSourceError) as raised:
                parse_capture(capture(doubles=payload))
            self.assertEqual("ranking_source_schema_changed", raised.exception.code)

    def test_invalid_rank_or_date_fails_closed(self) -> None:
        for entry in (
            {"name": "ATP Doubles Ranking", "rank": 0, "date": "21 September 2026"},
            {"name": "ATP Doubles Ranking", "rank": "1460", "date": "21 September 2026"},
            {"name": "ATP Doubles Ranking", "rank": True, "date": "21 September 2026"},
            {"name": "ATP Doubles Ranking", "rank": 1460, "date": "2026-09-21"},
            {"name": "ATP Doubles Ranking", "rank": 1460, "date": None},
            {"name": "ATP Doubles Ranking", "date": "21 September 2026"},
        ):
            with self.subTest(entry=entry), self.assertRaises(RankingSourceError) as raised:
                parse_capture(capture(doubles={"rankings": [entry]}))
            self.assertEqual("ranking_source_schema_changed", raised.exception.code)

    def test_duplicate_atp_entries_fail_closed(self) -> None:
        payload = {"rankings": DOUBLES_PAYLOAD["rankings"] * 2}
        with self.assertRaises(RankingSourceError) as raised:
            parse_capture(capture(doubles=payload))
        self.assertEqual("ranking_source_schema_changed", raised.exception.code)

    def test_disciplines_from_different_publications_are_incomplete(self) -> None:
        payload = {"rankings": [{"name": "ATP Doubles Ranking", "rank": 1460, "date": "14 September 2026"}]}
        with self.assertRaises(RankingSourceError) as raised:
            parse_capture(capture(doubles=payload))
        self.assertEqual("ranking_source_incomplete", raised.exception.code)

    def test_no_official_date_at_all_is_incomplete(self) -> None:
        empty = {"rankings": []}
        with self.assertRaises(RankingSourceError) as raised:
            parse_capture(capture(singles=empty, doubles=empty))
        self.assertEqual("ranking_source_incomplete", raised.exception.code)


class ItfSourceTests(unittest.TestCase):
    def test_telemetry_is_available_after_success_and_failed_validation(self) -> None:
        source = ItfRankingSource(capture=lambda timeout: capture())
        source.fetch()
        self.assertEqual("2026-09-21", source.last_telemetry["source_ranking_date"])
        source = ItfRankingSource(capture=lambda timeout: capture(title="Access denied"))
        with self.assertRaises(RankingSourceError):
            source.fetch()
        self.assertEqual("ranking_source_blocked", source.last_telemetry["error_code"])
        self.assertEqual(200, source.last_telemetry["singles"]["http_status"])

    def test_source_name_matches_observation_provenance(self) -> None:
        source = ItfRankingSource(capture=lambda timeout: capture())

        observation = source.fetch()

        self.assertEqual(source.name, observation.source)

    def test_browser_failures_are_redacted(self) -> None:
        class TimeoutError(Exception):  # noqa: A001 - mimics playwright's class name
            pass

        def timing_out(timeout: float) -> ItfProfileCapture:
            raise TimeoutError("secret-host-details")

        def crashing(timeout: float) -> ItfProfileCapture:
            raise RuntimeError("secret-cookie-details")

        with self.assertRaises(RankingSourceError) as raised:
            ItfRankingSource(capture=timing_out).fetch()
        self.assertEqual("ranking_source_timeout", raised.exception.code)
        self.assertNotIn("secret", str(raised.exception))

        with self.assertRaises(RankingSourceError) as raised:
            ItfRankingSource(capture=crashing).fetch()
        self.assertEqual("ranking_source_incomplete", raised.exception.code)
        self.assertNotIn("secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
