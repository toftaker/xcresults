from copy import deepcopy
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from scripts.update_results import (
    EVENT_KEY,
    discover_eqtiming_events,
    discover_nsf_events,
    normalize_nsf_results,
    normalize_results,
    race_key,
    update_dataset,
)


class NormalizeResultsTests(unittest.TestCase):
    def setUp(self):
        self.participant_id = 9_007_199_254_740_993
        self.contestants = [
            {
                "ID": self.participant_id,
                "FullnameFormatted": "Test Athlete",
                "ClubTeamFormatted": "Test Club",
                "Bibs": [7, 8],
            }
        ]
        self.categories = {"123": "J 9 år"}

    def make_row(self, elapsed_ms=1234000):
        return {
            "ContestantID": self.participant_id,
            "CategoryID": 123,
            "Bib": 7,
            "Time": {"ElapsedTime": elapsed_ms},
            "Rank": {"RankCategory": None},
        }

    def test_joins_participant_and_keeps_source_id_as_text(self):
        result = normalize_results(
            [self.make_row()],
            self.contestants,
            self.categories,
            race_key("328166"),
        )[0]

        self.assertEqual(result["sourceParticipantId"], str(self.participant_id))
        self.assertEqual(result["category"], "J 9 år")
        self.assertEqual(result["athlete"], {"name": "Test Athlete", "club": "Test Club"})
        self.assertEqual(result["timeMs"], 1234000)
        self.assertIsNone(result["place"])

    def test_zero_time_is_unknown_not_a_finish_time(self):
        result = normalize_results(
            [self.make_row(elapsed_ms=0)],
            self.contestants,
            self.categories,
            race_key("328166"),
        )[0]

        self.assertIsNone(result["timeMs"])
        self.assertEqual(result["status"], "unknown")

    def test_normalizes_nsf_timing_bootstrap_results(self):
        bootstrap = {
            "Race": {
                "Id": "2446",
                "Class": {
                    "123_2446": {
                        "ClassID": 123,
                        "Name": "Kvinner senior",
                        "FreeTextDistance": "5 km",
                    }
                }
            },
            "Athletes": [
                {
                    "ID": "222111_2446",
                    "FormatedName": "Test Athlete",
                    "FirstName": "Test",
                    "LastName": "Athlete",
                    "Club": "Test Club",
                    "Region": "Sør-Trøndelag skikrets",
                }
            ],
            "AthleteLevels": [
                {
                    "AthleteID": "222111_2446",
                    "ClassID": "123_2446",
                }
            ],
            "Times": {
                "58127_2446": {
                    "1": [
                        {
                            "AthleteID": "222111_2446",
                            "ClassID": 123,
                            "Startno": 101,
                            "RankClass": 1,
                            "RunTimeMS": 920000,
                            "TimeStatus": "",
                        }
                    ]
                }
            },
        }

        results = normalize_nsf_results(
            bootstrap,
            "nsf-timing:2446",
        )

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], "nsf-timing:2446:222111_2446")
        self.assertEqual(results[0]["category"], "Kvinner senior - 5 km")
        self.assertEqual(results[0]["athlete"]["club"], "Test Club")
        self.assertEqual(results[0]["place"], 1)
        self.assertEqual(results[0]["timeMs"], 920000)

    def test_rejects_participant_bib_mismatch(self):
        row = self.make_row()
        row["Bib"] = 99

        with self.assertRaisesRegex(ValueError, "Bib mismatch"):
            normalize_results(
                [row],
                self.contestants,
                self.categories,
                race_key("328166"),
            )

    def test_update_preserves_other_provider_events(self):
        nsf_event = {"id": "nsf-timing:2446", "name": None, "races": []}
        data = {
            "events": [
                {
                    "id": EVENT_KEY,
                    "name": "Old event name",
                    "location": None,
                    "races": [
                        {
                            "id": race_key("328166"),
                            "sourceRaceId": "328166",
                            "results": [],
                            "dataStatus": "partial",
                            "notes": [],
                        }
                    ],
                },
                deepcopy(nsf_event),
            ]
        }
        source_responses = [
            {
                "Name": "Updated event name",
                "Categories": [
                    {"ID": 123, "Name": "J 9 år"},
                    {"ID": 124, "Name": "J 10 år"},
                ],
                "Venue": {"Name": "Test venue", "Country": "NOR"},
                "Races": [
                    {"ID": 328151, "Name": "Fristil", "CategoryIDs": [], "IsPublic": True},
                    {"ID": 328166, "Name": "1 km", "CategoryIDs": [123], "IsPublic": True},
                    {"ID": 328167, "Name": "3 km", "CategoryIDs": [124], "IsPublic": True},
                ],
            },
            {"Items": [self.make_row()], "TotalCount": 1},
            {"Items": self.contestants, "TotalCount": 1},
            {
                "Items": [
                    {
                        **self.make_row(),
                        "Bib": 8,
                        "CategoryID": 124,
                    }
                ],
                "TotalCount": 1,
            },
            {"Items": self.contestants, "TotalCount": 1},
        ]

        with patch("scripts.update_results.fetch_json", side_effect=source_responses):
            count = update_dataset(data)

        self.assertEqual(count, (2, 2))
        self.assertEqual(data["events"][1], nsf_event)
        races = data["events"][0]["races"]
        self.assertEqual([race["name"] for race in races], ["1 km", "3 km"])
        self.assertEqual([race["distanceMeters"] for race in races], [1000, 3000])
        self.assertTrue(all(race["dataStatus"] == "complete" for race in races))

    def test_discovery_queries_the_full_season_and_deduplicates_events(self):
        repeated = {
            "Id": 80385,
            "Name": "Juleskirennet 2025",
            "Date": "2025-12-27T00:00:00",
            "Published": True,
        }
        with patch(
            "scripts.update_results.post_json",
            side_effect=[[repeated]] + [[] for _ in range(11)],
        ) as post:
            events = discover_eqtiming_events()

        self.assertEqual([event["Id"] for event in events], [80385])
        self.assertEqual(post.call_count, 12)
        for call in post.call_args_list:
            body = call.args[1]
            self.assertEqual(body["federationIds"], [32])
            self.assertEqual(body["sportIds"], [2])
            self.assertEqual(body["regionIds"], [4732])

    def test_nsf_discovery_splits_capped_responses_and_filters_results(self):
        races = [
            {"Id": "1", "RaceDateOnly": "2025-12-31"},
            {"Id": "2", "RaceDateOnly": "2026-01-01"},
            {"Id": "3", "RaceDateOnly": "2026-01-01", "RaceVisible": False},
            {"Id": "4", "RaceDateOnly": "2026-01-01", "Federation": "Other"},
        ]

        def fetch(path, api_key):
            params = parse_qs(urlparse(path).query)
            self.assertEqual(params["order"], ["asc"])
            start, end = params["FromDate"][0], params["ToDate"][0]
            if start == "2025-12-31" and end == "2026-01-01":
                return races * 10
            return [race for race in races if start <= race["RaceDateOnly"] <= end]

        with (
            patch("scripts.update_results.SEASON_START", "2025-12-31"),
            patch("scripts.update_results.SEASON_END", "2026-01-01"),
            patch("scripts.update_results.fetch_nsf_json", side_effect=fetch) as fetch_mock,
        ):
            events = discover_nsf_events("test-key")

        self.assertEqual([event["Id"] for event in events], ["1", "2"])
        self.assertEqual(fetch_mock.call_count, 3)

    def test_nsf_discovery_rejects_a_capped_single_day(self):
        with (
            patch("scripts.update_results.SEASON_START", "2026-02-15"),
            patch("scripts.update_results.SEASON_END", "2026-02-15"),
            patch("scripts.update_results.fetch_nsf_json", return_value=[{}] * 40),
        ):
            with self.assertRaisesRegex(RuntimeError, "2026-02-15.*incomplete"):
                discover_nsf_events("test-key")


if __name__ == "__main__":
    unittest.main()
