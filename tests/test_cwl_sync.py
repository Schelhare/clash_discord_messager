import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from cwl_sync import (
    aggregate_participants,
    attack_score,
    build_leaderboard,
    calculate_daily_scores,
    defense_score,
    format_messages,
    format_ranking_messages,
    last_finished_war_day,
    load_dotenv,
    load_state,
    save_state,
    send_discord,
    should_sync,
    sync,
)


CLAN_TAG = "#CLAN123"


def war(state, clan_tag=CLAN_TAG, member_attacks=None):
    return {
        "state": state,
        "attacksPerMember": 1,
        "clan": {
            "tag": clan_tag,
            "members": [
                {
                    "tag": "#PLAYER1",
                    "name": "Player One",
                    "townhallLevel": 16,
                    "attacks": member_attacks or [],
                },
                {
                    "tag": "#PLAYER2",
                    "name": "Player Two",
                    "townhallLevel": 15,
                    "attacks": [],
                },
            ],
        },
        "opponent": {"tag": "#OPPONENT", "members": []},
    }


def scoring_war(
    state="warEnded",
    first_attacks=None,
    enemy_attacks=None,
    second_enemy_attacks=None,
):
    return {
        "state": state,
        "startTime": "20261105T180000.000Z",
        "attacksPerMember": 1,
        "clan": {
            "tag": CLAN_TAG,
            "members": [
                {
                    "tag": "#PLAYER1",
                    "name": "Player One",
                    "townhallLevel": 16,
                    "mapPosition": 1,
                    "attacks": first_attacks or [],
                },
                {
                    "tag": "#PLAYER2",
                    "name": "Player Two",
                    "townhallLevel": 15,
                    "mapPosition": 2,
                    "attacks": [],
                },
            ],
        },
        "opponent": {
            "tag": "#ENEMY1",
            "members": [
                {
                    "tag": "#ENEMYPLAYER1",
                    "name": "Enemy One",
                    "townhallLevel": 17,
                    "mapPosition": 1,
                    "attacks": enemy_attacks or [],
                },
                {
                    "tag": "#ENEMYPLAYER2",
                    "name": "Enemy Two",
                    "townhallLevel": 15,
                    "mapPosition": 2,
                    "attacks": second_enemy_attacks or [],
                },
            ],
        },
    }


class FakeApi:
    def __init__(self, wars):
        self.wars = wars

    def get_cwl(self, clan_tag):
        return "2026-11", self.wars


class CwlSyncTests(unittest.TestCase):
    def test_load_dotenv_loads_values_without_overriding_environment(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            env_path = Path(temporary_directory) / ".env"
            env_path.write_text(
                "CLAN_TAG=#CLAN123\nTIMEZONE=Europe/Amsterdam\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TIMEZONE": "UTC"}, clear=True):
                load_dotenv(env_path)

                self.assertEqual(os.environ["CLAN_TAG"], "#CLAN123")
                self.assertEqual(os.environ["TIMEZONE"], "UTC")

    def test_aggregate_tracks_attacks_and_missed_ended_war_attacks(self):
        wars = [
            war(
                "warEnded",
                member_attacks=[
                    {"stars": 3, "destructionPercentage": 100},
                    {"stars": 2, "destructionPercentage": 76.5},
                ],
            ),
            war("inWar", member_attacks=[{"stars": 1, "destructionPercentage": 50}]),
            war("warEnded", clan_tag="#OTHER", member_attacks=[]),
        ]

        participants = aggregate_participants(CLAN_TAG, wars)

        player_one = participants["#PLAYER1"]
        self.assertEqual(player_one["attacks"], 3)
        self.assertEqual(player_one["eligible_attacks"], 2)
        self.assertEqual(player_one["stars"], 6)
        self.assertEqual(player_one["destruction"], 226.5)
        self.assertEqual(player_one["missed_attacks"], 0)
        self.assertEqual(participants["#PLAYER2"]["missed_attacks"], 1)

    def test_aggregate_tracks_clan_when_it_is_the_opponent(self):
        response = war(
            "warEnded",
            clan_tag="#OTHER",
            member_attacks=[{"stars": 3, "destructionPercentage": 100}],
        )
        response["opponent"] = {
            "tag": CLAN_TAG,
            "members": [
                {
                    "tag": "#PLAYER1",
                    "name": "Player One",
                    "townhallLevel": 16,
                    "attacks": [{"stars": 3, "destructionPercentage": 100}],
                }
            ],
        }

        participants = aggregate_participants(CLAN_TAG, [response])

        self.assertEqual(participants["#PLAYER1"]["attacks"], 1)
        self.assertEqual(participants["#PLAYER1"]["missed_attacks"], 0)

    def test_aggregate_uses_one_attack_for_cwl_when_api_omits_limit(self):
        response = war(
            "warEnded",
            member_attacks=[{"stars": 3, "destructionPercentage": 100}],
        )
        response.pop("attacksPerMember")
        response["clan"]["members"][1]["attacks"] = []

        participants = aggregate_participants(CLAN_TAG, [response])

        self.assertEqual(participants["#PLAYER1"]["eligible_attacks"], 1)
        self.assertEqual(participants["#PLAYER1"]["missed_attacks"], 0)
        self.assertEqual(participants["#PLAYER2"]["missed_attacks"], 1)

    def test_schedule_runs_once_at_ten_in_configured_timezone(self):
        now = datetime(2026, 11, 5, 22, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
        self.assertTrue(should_sync(now, {"last_sync_date": None}))
        self.assertFalse(should_sync(now, {"last_sync_date": "2026-11-05"}))
        self.assertFalse(
            should_sync(
                now.replace(hour=21), {"last_sync_date": None}
            )
        )
        self.assertTrue(should_sync(now.replace(hour=5), {}, force=True))

    def test_api_token_trims_surrounding_whitespace(self):
        from cwl_sync import ClashApi

        with patch("cwl_sync.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'{"ok": true}'
            api = ClashApi(" \nvalid-token\t")
            api.get_json("/test")

        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer valid-token")

    def test_format_messages_shows_compact_daily_metrics(self):
        current = {
            "#PLAYER1": {
                "name": "Player One",
                "attacks": 2,
                "eligible_attacks": 3,
                "stars": 5,
                "destruction": 150.0,
                "missed_attacks": 1,
            }
        }
        previous = {
            "#PLAYER1": {"attacks": 1, "stars": 3, "destruction": 80.0}
        }

        messages = format_messages("2026-11", "2026-11-05", current, previous)

        self.assertEqual(len(messages), 1)
        embed = messages[0]
        self.assertEqual(embed["color"], 0x5865F2)
        self.assertIn("CWL Daily", embed["title"])
        self.assertIn("2/3", embed["description"])
        self.assertIn("5", embed["description"])
        self.assertIn("Destr.", embed["description"])
        self.assertNotIn("Since previous update", embed["description"])

        table_lines = (
            embed["description"]
            .split("```text\n", 1)[1]
            .split("\n```", 1)[0]
            .splitlines()
        )
        self.assertEqual(len({len(line) for line in table_lines}), 1)

    def test_daily_summary_stays_in_one_embed_over_field_limit(self):
        participants = {
            f"#P{index}": {
                "name": f"Player {index}",
                "town_hall_level": 16,
                "attacks": 1,
                "eligible_attacks": 1,
                "stars": 3,
                "destruction": 100.0,
                "missed_attacks": 0,
            }
            for index in range(26)
        }

        pages = format_messages("2026-11", "2026-11-05", participants, None)

        self.assertEqual(len(pages), 1)
        self.assertNotIn("fields", pages[0])
        table_lines = (
            pages[0]["description"]
            .split("```text\n", 1)[1]
            .split("\n```", 1)[0]
            .splitlines()
        )
        table_lines = [line for line in table_lines if line]
        self.assertEqual(len(table_lines), 28)
        player_rows = table_lines[2:]
        self.assertTrue(all(len(line) == len(player_rows[0]) for line in player_rows))
        self.assertIn("\n\n", pages[0]["description"])

    def test_daily_summary_keeps_all_participants_in_one_compact_embed(self):
        participants = {
            f"#P{index}": {
                "name": f"Participant {index}",
                "town_hall_level": 16,
                "attacks": 1,
                "eligible_attacks": 1,
                "stars": 3,
                "destruction": 100.0,
                "missed_attacks": 0,
            }
            for index in range(50)
        }

        embeds = format_messages("2026-11", "2026-11-05", participants, None)

        self.assertEqual(len(embeds), 1)
        self.assertNotIn("fields", embeds[0])
        self.assertLessEqual(len(embeds[0]["description"]), 4096)
        self.assertIn("Latest finished war", embeds[0]["description"])
        self.assertIn("Participant 49", embeds[0]["description"])
        self.assertIn("1/1", embeds[0]["description"])
        self.assertIn("100%", embeds[0]["description"])
        table_lines = (
            embeds[0]["description"]
            .split("```text\n", 1)[1]
            .split("\n```", 1)[0]
            .splitlines()
        )
        self.assertEqual(len({len(line) for line in table_lines if line}), 1)

    def test_ranking_embed_shows_medals_daily_scores_and_cumulative_total(self):
        embeds = format_ranking_messages(
            "2026-11",
            {
                "2026-11-05": {
                    "#A": {
                        "name": "Alpha",
                        "daily_score": 12.345,
                        "attack_score": 8.0,
                        "defense_score": 4.345,
                    }
                }
            },
            "2026-11-05",
        )

        table = embeds[0]["description"]
        self.assertIn("Player", table)
        self.assertIn("11-05", table)
        self.assertIn("11-05*", table)
        self.assertIn("Total", table)
        self.assertIn("Alpha", table)
        self.assertIn("12.35", table)
        self.assertIn("```text", table)
        self.assertIn("┏", table)
        self.assertIn("┗", table)

        table_lines = table.split("```text\n", 1)[1].split("\n```", 1)[0].splitlines()
        self.assertEqual(len(table_lines[0]), len(table_lines[1]))
        self.assertEqual(len(table_lines[0]), len(table_lines[2]))
        self.assertEqual(len(table_lines[0]), len(table_lines[3]))
        self.assertEqual(len(table_lines[0]), len(table_lines[4]))

    def test_ranking_table_paginates_without_exceeding_discord_limit(self):
        players = {
            f"#{index}": {
                "name": f"Player {index} with a long name",
                "daily_score": float(index),
                "attack_score": float(index) / 2,
                "defense_score": float(index) / 2,
            }
            for index in range(1, 100)
        }

        pages = format_ranking_messages(
            "2026-11",
            {f"2026-11-{day:02d}": players for day in range(1, 8)},
            "2026-11-07",
        )

        self.assertGreater(len(pages), 1)
        self.assertIn("1/", pages[0]["title"])
        self.assertIn(f"/{len(pages)}", pages[-1]["title"])
        self.assertTrue(all(len(page["description"]) <= 4096 for page in pages))

    def test_discord_sends_each_embed_as_a_valid_webhook_payload(self):
        with patch("cwl_sync.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = None
            send_discord(
                "https://discord.example/webhook",
                [{"title": "CWL update", "color": 0x5865F2}],
            )

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["embeds"][0]["title"], "CWL update")
        self.assertEqual(payload["allowed_mentions"], {"parse": []})

    def test_scoring_formulas_match_the_provided_values(self):
        self.assertEqual(attack_score(3, 100, 16, 17, 1), 72)
        self.assertAlmostEqual(defense_score(3, 100, 16, 17, 1), 8.75)
        self.assertEqual(attack_score(0, 0, 8, 8, 30), 0.5)

    def test_scoring_supports_town_hall_19(self):
        self.assertEqual(attack_score(3, 100, 19, 19, 1), 73)
        self.assertAlmostEqual(defense_score(3, 100, 19, 19, 1), 7.6666666667)

    def test_scoring_uses_system_timezone_when_configured_local(self):
        war_data = scoring_war()
        expected_day = (
            datetime.strptime(war_data["startTime"], "%Y%m%dT%H%M%S.%fZ")
            .replace(tzinfo=timezone.utc)
            .astimezone()
            .date()
            .isoformat()
        )

        scores = calculate_daily_scores(CLAN_TAG, [war_data], "LOCAL")

        self.assertIn(expected_day, scores)

    def test_daily_scoring_averages_and_fills_defenses_and_penalizes_misses(self):
        attacks = [
            {"defenderTag": "#ENEMYPLAYER2", "stars": 3, "destructionPercentage": 100}
        ]
        enemy_attacks = [
            {"defenderTag": "#PLAYER1", "stars": 3, "destructionPercentage": 100},
        ]
        second_enemy_attacks = [
            {"defenderTag": "#PLAYER1", "stars": 1, "destructionPercentage": 70},
        ]
        results = calculate_daily_scores(
            CLAN_TAG,
            [
                scoring_war(
                    first_attacks=attacks,
                    enemy_attacks=enemy_attacks,
                    second_enemy_attacks=second_enemy_attacks,
                )
            ],
            "Europe/Amsterdam",
        )["2026-11-05"]

        self.assertAlmostEqual(results["#PLAYER1"]["attack_score"], 59.5)
        self.assertAlmostEqual(results["#PLAYER1"]["defense_score"], 9.84)
        self.assertEqual(results["#PLAYER1"]["defenses"], 2)
        self.assertAlmostEqual(results["#PLAYER2"]["attack_score"], -20)
        self.assertEqual(
            results["#PLAYER2"]["defense_score"], results["#PLAYER1"]["defense_score"]
        )
        self.assertAlmostEqual(
            results["#PLAYER1"]["daily_score"],
            results["#PLAYER1"]["attack_score"] + results["#PLAYER1"]["defense_score"],
        )

    def test_scoring_uses_one_attack_when_cwl_response_omits_limit(self):
        war_data = scoring_war(
            first_attacks=[
                {"defenderTag": "#ENEMYPLAYER2", "stars": 3, "destructionPercentage": 100}
            ]
        )
        war_data.pop("attacksPerMember")

        results = calculate_daily_scores(
            CLAN_TAG, [war_data], "Europe/Amsterdam"
        )["2026-11-05"]

        self.assertEqual(results["#PLAYER2"]["missed_attacks"], 1)

    def test_daily_message_uses_only_the_latest_finished_war_day(self):
        yesterday = scoring_war(
            first_attacks=[
                {"defenderTag": "#ENEMYPLAYER2", "stars": 3, "destructionPercentage": 100}
            ]
        )
        yesterday["startTime"] = "20261104T180000.000Z"
        latest_finished = scoring_war(
            first_attacks=[
                {"defenderTag": "#ENEMYPLAYER2", "stars": 1, "destructionPercentage": 50}
            ]
        )
        in_progress = scoring_war(
            state="inWar",
            first_attacks=[
                {"defenderTag": "#ENEMYPLAYER2", "stars": 3, "destructionPercentage": 100}
            ],
        )
        in_progress["startTime"] = "20261106T180000.000Z"
        wars = [yesterday, latest_finished, in_progress]

        self.assertEqual(
            last_finished_war_day(CLAN_TAG, wars, "Europe/Amsterdam"),
            "2026-11-05",
        )

        class FakeWebhook:
            def __init__(self):
                self.messages = []

            def __call__(self, _url, messages):
                self.messages.extend(messages)

        webhook = FakeWebhook()
        with tempfile.TemporaryDirectory() as directory:
            sync(
                FakeApi(wars),
                CLAN_TAG,
                "https://discord.example/webhook",
                Path(directory) / "state.json",
                datetime(2026, 11, 5, 22, 0, tzinfo=ZoneInfo("Europe/Amsterdam")),
                timezone_name="Europe/Amsterdam",
                force=True,
                post_messages=webhook,
            )

        daily_embed = webhook.messages[0]
        self.assertTrue(
            daily_embed["description"].startswith("**2026-11-05 · Latest finished war**")
        )
        self.assertIn("Player One", daily_embed["description"])
        self.assertIn("1/1", daily_embed["description"])
        self.assertIn("Stars", daily_embed["description"])
        self.assertIn("  1  ", daily_embed["description"])

    def test_leaderboard_is_cumulative_and_sorted_without_rounding_intermediates(self):
        leaderboard = build_leaderboard(
            {
                "2026-11-05": {
                    "#A": {"name": "Alpha", "daily_score": 1.115},
                    "#B": {"name": "Bravo", "daily_score": 2.0},
                },
                "2026-11-06": {
                    "#A": {"name": "Alpha", "daily_score": 1.115},
                },
            }
        )

        self.assertEqual([player["tag"] for player in leaderboard], ["#A", "#B"])
        self.assertEqual(leaderboard[0]["score"], 2.23)

    def test_state_round_trips_and_sync_stores_snapshot_after_send(self):
        class FakeWebhook:
            def __init__(self):
                self.messages = []

            def __call__(self, _url, messages):
                self.messages.extend(messages)

        now = datetime(2026, 11, 5, 22, 0, tzinfo=ZoneInfo("Europe/Amsterdam"))
        webhook = FakeWebhook()
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "state.json"
            api = FakeApi(
                [
                    scoring_war(
                        first_attacks=[
                            {
                                "defenderTag": "#ENEMYPLAYER2",
                                "stars": 3,
                                "destructionPercentage": 100,
                            }
                        ]
                    )
                ]
            )

            result = sync(
                api,
                CLAN_TAG,
                "https://discord.example/webhook",
                state_path,
                now,
                timezone_name="Europe/Amsterdam",
                force=True,
                post_messages=webhook,
            )
            state = load_state(state_path)
            initial_score = state["seasons"]["2026-11"]["daily_scores"][
                "2026-11-05"
            ]["#PLAYER1"]["daily_score"]
            api.wars = [
                scoring_war(
                    first_attacks=[
                        {
                            "defenderTag": "#ENEMYPLAYER2",
                            "stars": 0,
                            "destructionPercentage": 0,
                        }
                    ]
                )
            ]
            sync(
                api,
                CLAN_TAG,
                "https://discord.example/webhook",
                state_path,
                now,
                timezone_name="Europe/Amsterdam",
                force=True,
                post_messages=webhook,
            )
            state = load_state(state_path)

        self.assertTrue(result)
        self.assertEqual(len(webhook.messages), 4)
        self.assertEqual(state["last_sync_date"], "2026-11-05")
        self.assertIn("2026-11-05", state["seasons"]["2026-11"]["snapshots"])
        self.assertIn("2026-11-05", state["seasons"]["2026-11"]["daily_scores"])
        corrected_score = state["seasons"]["2026-11"]["daily_scores"][
            "2026-11-05"
        ]["#PLAYER1"]["daily_score"]
        self.assertAlmostEqual(initial_score - corrected_score, 50)


if __name__ == "__main__":
    unittest.main()
