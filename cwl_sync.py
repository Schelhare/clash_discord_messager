#!/usr/bin/env python3
"""Send daily Clash of Clans CWL progress updates to a Discord webhook."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

API_BASE = "https://api.clashofclans.com/v1"
DISCORD_EMBED_FIELDS_LIMIT = 25
STATE_RETENTION_DAYS = 90
TOWN_HALL_BASE_VALUES = {
    8: 67,
    9: 70,
    10: 73,
    11: 76,
    12: 79,
    13: 82,
    14: 85,
    15: 88,
    16: 91,
    17: 94,
    18: 97,
    19: 100,
}


def load_dotenv(path: Path = Path(".env")) -> None:
    if not path.exists():
        return

    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue

        key, separator, value = entry.partition("=")
        key = key.strip()
        if not separator or not key.isidentifier():
            raise RuntimeError(f"Invalid .env entry on line {line_number}")

        value = value.strip()
        if value.startswith(("'", '"')):
            quote = value[0]
            if len(value) < 2 or value[-1] != quote:
                raise RuntimeError(f"Invalid .env value on line {line_number}")
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()

        os.environ.setdefault(key, value)


class ClashApi:
    def __init__(self, token: str, timeout: int = 30) -> None:
        self.token = token.strip()
        if not self.token:
            raise RuntimeError("Clash API token is empty")
        self.timeout = timeout

    def get_json(self, path: str) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{API_BASE}{path}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/json",
                "User-Agent": "coc-cwl-discord-sync/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Clash API request failed (HTTP {error.code})") from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"Clash API request failed: {error.reason}") from error
        except json.JSONDecodeError as error:
            raise RuntimeError("Clash API returned invalid JSON") from error

        if not isinstance(payload, dict):
            raise RuntimeError("Clash API returned an unexpected response")
        return payload

    def get_cwl(self, clan_tag: str) -> tuple[str, list[dict[str, Any]]]:
        encoded_clan = urllib.parse.quote(clan_tag, safe="")
        group = self.get_json(f"/clans/{encoded_clan}/currentwar/leaguegroup")
        season = group.get("season")
        rounds = group.get("rounds")
        if not isinstance(season, str) or not season:
            raise RuntimeError("Clash API response is missing the CWL season")
        if not isinstance(rounds, list):
            raise RuntimeError("Clash API response is missing CWL rounds")

        wars: list[dict[str, Any]] = []
        seen_tags: set[str] = set()
        for round_data in rounds:
            if not isinstance(round_data, dict) or not isinstance(round_data.get("warTags"), list):
                raise RuntimeError("Clash API returned an invalid CWL round")
            for war_tag in round_data["warTags"]:
                if not isinstance(war_tag, str):
                    raise RuntimeError("Clash API returned an invalid war tag")
                if not war_tag or war_tag == "#0" or war_tag in seen_tags:
                    continue
                seen_tags.add(war_tag)
                encoded_war = urllib.parse.quote(war_tag, safe="")
                wars.append(self.get_json(f"/clanwarleagues/wars/{encoded_war}"))
        return season, wars


def _normalized_tag(tag: Any) -> str:
    if not isinstance(tag, str) or not tag:
        raise RuntimeError("Clash API returned a member without a clan tag")
    return tag.replace("O", "0").upper()


def _attacks_per_member(war: dict[str, Any]) -> int:
    # CWL allows one attack per member; some war responses omit this field.
    value = war.get("attacksPerMember", 1)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RuntimeError("Clash API returned an invalid attacks-per-member value")
    return value


def aggregate_participants(
    clan_tag: str, wars: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    target_tag = _normalized_tag(clan_tag)
    participants: dict[str, dict[str, Any]] = {}

    for war in wars:
        clan = war.get("clan")
        opponent = war.get("opponent")
        if not isinstance(clan, dict) or not isinstance(opponent, dict):
            raise RuntimeError("Clash API returned a war without both clans")
        if _normalized_tag(clan.get("tag")) == target_tag:
            own_clan = clan
        elif _normalized_tag(opponent.get("tag")) == target_tag:
            own_clan = opponent
        else:
            continue

        state = war.get("state")
        if not isinstance(state, str):
            raise RuntimeError("Clash API returned a war without a state")
        attacks_per_member = _attacks_per_member(war)
        members = own_clan.get("members")
        if not isinstance(members, list):
            raise RuntimeError("Clash API returned a war without member information")

        for member in members:
            if not isinstance(member, dict):
                raise RuntimeError("Clash API returned an invalid war member")
            member_tag = _normalized_tag(member.get("tag"))
            name = member.get("name")
            if not isinstance(name, str):
                raise RuntimeError("Clash API returned a member without a name")
            entry = participants.setdefault(
                member_tag,
                {
                    "tag": member_tag,
                    "name": name,
                    "attacks": 0,
                    "eligible_attacks": 0,
                    "stars": 0,
                    "destruction": 0.0,
                    "missed_attacks": 0,
                    "town_hall_level": member.get("townhallLevel"),
                },
            )
            entry["name"] = name
            entry["town_hall_level"] = member.get("townhallLevel")
            entry["eligible_attacks"] += attacks_per_member
            if state == "warEnded":
                entry["missed_attacks"] += attacks_per_member

            attacks = member.get("attacks", [])
            if not isinstance(attacks, list):
                raise RuntimeError("Clash API returned invalid member attacks")
            for attack in attacks:
                if not isinstance(attack, dict):
                    raise RuntimeError("Clash API returned an invalid attack")
                stars = attack.get("stars")
                destruction = attack.get("destructionPercentage")
                if not isinstance(stars, int) or not isinstance(destruction, (int, float)):
                    raise RuntimeError("Clash API returned incomplete attack results")
                entry["attacks"] += 1
                entry["stars"] += stars
                entry["destruction"] += float(destruction)
                if state == "warEnded":
                    entry["missed_attacks"] -= 1
            entry["missed_attacks"] = max(0, entry["missed_attacks"])

    return participants


def _number(value: Any, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeError(f"Clash API returned an invalid {label}")
    result = float(value)
    if not minimum <= result <= maximum:
        raise RuntimeError(f"Clash API returned an out-of-range {label}")
    return result


def _town_hall_base(level: Any) -> int:
    if isinstance(level, bool) or not isinstance(level, int) or level not in TOWN_HALL_BASE_VALUES:
        raise RuntimeError(f"Town Hall level {level!r} is missing or unsupported by the scoring rules")
    return TOWN_HALL_BASE_VALUES[level]


def _stars_attack_points(stars: int) -> float:
    return {0: 0.0, 1: 10.0, 2: 26.0, 3: 40.0}[stars]


def _stars_defense_points(stars: int) -> float:
    return {0: 12.50, 1: 8.33, 2: 4.17, 3: 0.0}[stars]


def attack_score(
    stars: int,
    destruction: float,
    attacker_town_hall: Any,
    defender_town_hall: Any,
    target_position: Any,
) -> float:
    if isinstance(stars, bool) or not isinstance(stars, int) or stars not in range(4):
        raise RuntimeError("Clash API returned an invalid attack star count")
    if isinstance(target_position, bool) or not isinstance(target_position, int) or target_position < 1:
        raise RuntimeError("Clash API returned an invalid target position")
    attacker_base = _town_hall_base(attacker_town_hall)
    defender_base = _town_hall_base(defender_town_hall)
    difficulty = min(15.0, max(0.0, defender_base - 92.0))
    position_bonus = 15.0 - 0.5 * (target_position - 1)
    matchup = min(10.0, max(-10.0, (defender_town_hall - attacker_town_hall) * 5.0))
    return _stars_attack_points(stars) + destruction / 10.0 + difficulty + position_bonus + matchup


def defense_score(
    stars_conceded: int,
    destruction_conceded: float,
    defender_town_hall: Any,
    attacker_town_hall: Any,
    attacker_position: Any,
) -> float:
    if isinstance(stars_conceded, bool) or not isinstance(stars_conceded, int) or stars_conceded not in range(4):
        raise RuntimeError("Clash API returned an invalid defense star count")
    if isinstance(attacker_position, bool) or not isinstance(attacker_position, int) or attacker_position < 1:
        raise RuntimeError("Clash API returned an invalid attacker position")
    defender_base = _town_hall_base(defender_town_hall)
    _town_hall_base(attacker_town_hall)
    if stars_conceded == 3:
        prevention = 0.0
    else:
        prevention = min(5.0, (100.0 - destruction_conceded) / 20.0)
    difficulty = min(15.0, max(0.0, defender_base - 92.0)) / 3.0
    position_bonus = 5.0 - 0.15 * (attacker_position - 1)
    matchup = min(7.5, max(-7.5, (attacker_town_hall - defender_town_hall) * 3.75))
    stars_points = 0.0 if stars_conceded == 3 else _stars_defense_points(stars_conceded)
    return stars_points + prevention + difficulty + position_bonus + matchup


def _war_day(war: dict[str, Any], timezone_name: str) -> str:
    start_time = war.get("startTime")
    if not isinstance(start_time, str):
        raise RuntimeError("Clash API returned a CWL war without a start time")
    try:
        parsed = datetime.strptime(start_time, "%Y%m%dT%H%M%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            parsed = datetime.strptime(start_time, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError as error:
            raise RuntimeError(f"Clash API returned an invalid war start time: {start_time}") from error
    if timezone_name == "LOCAL":
        return parsed.astimezone().date().isoformat()
    return parsed.astimezone(ZoneInfo(timezone_name)).date().isoformat()


def last_finished_war_day(
    clan_tag: str, wars: list[dict[str, Any]], timezone_name: str
) -> str | None:
    target_tag = _normalized_tag(clan_tag)
    finished_days = []
    for war in wars:
        if war.get("state") != "warEnded":
            continue
        clan = war.get("clan")
        opponent = war.get("opponent")
        if not isinstance(clan, dict) or not isinstance(opponent, dict):
            raise RuntimeError("Clash API returned a war without both clans")
        if (
            _normalized_tag(clan.get("tag")) == target_tag
            or _normalized_tag(opponent.get("tag")) == target_tag
        ):
            finished_days.append(_war_day(war, timezone_name))
    return max(finished_days, default=None)


def calculate_daily_scores(
    clan_tag: str, wars: list[dict[str, Any]], timezone_name: str
) -> dict[str, dict[str, dict[str, Any]]]:
    target_tag = _normalized_tag(clan_tag)
    days: dict[str, dict[str, dict[str, Any]]] = {}

    def player_entry(day: dict[str, dict[str, Any]], member: dict[str, Any]) -> dict[str, Any]:
        tag = _normalized_tag(member.get("tag"))
        name = member.get("name")
        if not isinstance(name, str):
            raise RuntimeError("Clash API returned a member without a name")
        town_hall = member.get("townhallLevel")
        _town_hall_base(town_hall)
        entry = day.setdefault(
            tag,
            {
                "tag": tag,
                "name": name,
                "town_hall_level": town_hall,
                "attack_score": 0.0,
                "defense_score": 0.0,
                "daily_score": 0.0,
                "attacks": 0,
                "missed_attacks": 0,
                "defenses": 0,
                "_defense_scores": [],
            },
        )
        entry["name"] = name
        entry["town_hall_level"] = town_hall
        return entry

    for war in wars:
        own_clan = war.get("clan")
        enemy_clan = war.get("opponent")
        if not isinstance(own_clan, dict) or not isinstance(enemy_clan, dict):
            raise RuntimeError("Clash API returned a war without both clans")
        own_is_clan = _normalized_tag(own_clan.get("tag")) == target_tag
        enemy_is_clan = _normalized_tag(enemy_clan.get("tag")) == target_tag
        if own_is_clan == enemy_is_clan:
            continue
        if enemy_is_clan:
            own_clan, enemy_clan = enemy_clan, own_clan

        day = days.setdefault(_war_day(war, timezone_name), {})
        own_members = own_clan.get("members")
        enemy_members = enemy_clan.get("members")
        if not isinstance(own_members, list) or not isinstance(enemy_members, list):
            raise RuntimeError("Clash API returned a war without member information")
        own_by_tag = {_normalized_tag(member.get("tag")): member for member in own_members}
        enemy_by_tag = {_normalized_tag(member.get("tag")): member for member in enemy_members}
        for member in own_members:
            player_entry(day, member)

        state = war.get("state")
        if not isinstance(state, str):
            raise RuntimeError("Clash API returned a war without a state")
        attacks_per_member = _attacks_per_member(war)
        for member in own_members:
            attacks = member.get("attacks", [])
            if not isinstance(attacks, list):
                raise RuntimeError("Clash API returned invalid member attacks")
            for attack in attacks:
                if not isinstance(attack, dict):
                    raise RuntimeError("Clash API returned an invalid attack")
                stars = attack.get("stars")
                destruction = _number(
                    attack.get("destructionPercentage"), "attack destruction percentage", 0.0, 100.0
                )
                target_member = enemy_by_tag.get(_normalized_tag(attack.get("defenderTag")))
                if target_member is None:
                    raise RuntimeError("Clash API attack references a missing target")
                score = attack_score(
                    stars,
                    destruction,
                    member.get("townhallLevel"),
                    target_member.get("townhallLevel"),
                    target_member.get("mapPosition"),
                )
                entry = player_entry(day, member)
                entry["attack_score"] += score
                entry["attacks"] += 1

        # A war is counted as missed only once the API marks it ended.
        if state == "warEnded":
            for member in own_members:
                attacks = member.get("attacks", [])
                if not isinstance(attacks, list):
                    raise RuntimeError("Clash API returned invalid member attacks")
                if len(attacks) > attacks_per_member:
                    raise RuntimeError("Clash API reports more attacks than the war allows")
                entry = player_entry(day, member)
                missed = attacks_per_member - len(attacks)
                entry["missed_attacks"] += missed
                entry["attack_score"] -= missed * 20.0

        for enemy_member in enemy_members:
            attacks = enemy_member.get("attacks", [])
            if not isinstance(attacks, list):
                raise RuntimeError("Clash API returned invalid opponent attacks")
            for attack in attacks:
                if not isinstance(attack, dict):
                    raise RuntimeError("Clash API returned an invalid opponent attack")
                defender = own_by_tag.get(_normalized_tag(attack.get("defenderTag")))
                if defender is None:
                    continue
                stars = attack.get("stars")
                destruction = _number(
                    attack.get("destructionPercentage"), "defense destruction percentage", 0.0, 100.0
                )
                score = defense_score(
                    stars,
                    destruction,
                    defender.get("townhallLevel"),
                    enemy_member.get("townhallLevel"),
                    enemy_member.get("mapPosition"),
                )
                entry = player_entry(day, defender)
                entry["_defense_scores"].append(score)
                entry["defenses"] += 1

    for day in days.values():
        defenders = [
            sum(player["_defense_scores"]) / len(player["_defense_scores"])
            for player in day.values()
            if player["_defense_scores"]
        ]
        average_defense = sum(defenders) / len(defenders) if defenders else 0.0
        for player in day.values():
            scores = player.pop("_defense_scores")
            player["defense_score"] = (
                sum(scores) / len(scores) if scores else average_defense
            )
            player["daily_score"] = player["attack_score"] + player["defense_score"]
    return days


def build_leaderboard(
    daily_scores: dict[str, dict[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    totals: dict[str, dict[str, Any]] = {}
    for day in sorted(daily_scores):
        players = daily_scores[day]
        for tag, result in players.items():
            total = totals.setdefault(
                tag,
                {
                    "tag": tag,
                    "name": result["name"],
                    "score": 0.0,
                    "days": 0,
                    "daily_scores": {},
                },
            )
            total["name"] = result["name"]
            total["score"] += result["daily_score"]
            total["days"] += 1
            total["daily_scores"][day] = result["daily_score"]
    return sorted(totals.values(), key=lambda player: (-player["score"], player["name"].casefold(), player["tag"]))


def format_ranking_messages(
    season: str,
    daily_scores: dict[str, dict[str, dict[str, Any]]],
    current_day: str,
) -> list[dict[str, Any]]:
    leaderboard = build_leaderboard(daily_scores)
    if not leaderboard:
        return [
            {
                "title": f"🏆 CWL Weekly Ranking · {season}",
                "description": "No scored CWL war days are available yet.",
                "color": 0xF1C40F,
                "footer": {"text": "Updated from the latest CWL war results"},
            }
        ]

    days = sorted(
        {
            day
            for player in leaderboard
            for day in player["daily_scores"]
        }
    )
    day_widths = [
        max(5, len(day[5:]) + (1 if day == current_day else 0))
        for day in days
    ]
    display_names = [
        " ".join(player["name"].split()) for player in leaderboard
    ]
    name_width = min(16, max(6, max(len(name) for name in display_names)))
    total_width = max(5, max(len(f"{player['score']:.2f}") for player in leaderboard))
    headers = [
        "#",
        "Player",
        *(f"{day[5:]}*" if day == current_day else day[5:] for day in days),
        "Total",
    ]
    widths = [max(1, len(str(len(leaderboard)))), name_width, *day_widths, total_width]

    def row_cells(rank: int, player: dict[str, Any]) -> list[str]:
        name = " ".join(player["name"].split())
        if len(name) > name_width:
            name = name[: name_width - 1] + "…"
        scores = [
            f"{player['daily_scores'][day]:.2f}" if day in player["daily_scores"] else "-"
            for day in days
        ]
        return [str(rank), name, *scores, f"{player['score']:.2f}"]

    def render_row(cells: list[str]) -> str:
        aligned = [
            cell.ljust(widths[index]) if index == 1 else cell.rjust(widths[index])
            for index, cell in enumerate(cells)
        ]
        return "┃ " + " ┃ ".join(aligned) + " ┃"

    header_row = render_row(headers)
    top_border = "┏" + "┳".join("━" * (width + 2) for width in widths) + "┓"
    header_border = "┣" + "╋".join("━" * (width + 2) for width in widths) + "┫"
    bottom_border = "┗" + "┻".join("━" * (width + 2) for width in widths) + "┛"
    rows = [
        render_row(row_cells(rank, player))
        for rank, player in enumerate(leaderboard, start=1)
    ]
    description_header = (
        f"**Season standings** · through {current_day} · daily scores by date"
    )

    def table_description(page_rows: list[str]) -> str:
        return (
            f"{description_header}\n```text\n{top_border}\n{header_row}\n{header_border}\n"
            + "\n".join(page_rows)
            + f"\n{bottom_border}\n```"
        )

    row_pages: list[list[str]] = []
    current_rows: list[str] = []
    for row in rows:
        candidate = current_rows + [row]
        if current_rows and len(table_description(candidate)) > 4096:
            row_pages.append(current_rows)
            current_rows = [row]
        else:
            current_rows = candidate
    if current_rows:
        row_pages.append(current_rows)

    embeds = []
    for page_number, page_rows in enumerate(row_pages, start=1):
        page_title = f"🏆 CWL Weekly Ranking · {season}"
        if len(row_pages) > 1:
            page_title += f" · {page_number}/{len(row_pages)}"
        embeds.append(
            {
                "title": page_title,
                "description": table_description(page_rows),
                "color": 0xF1C40F,
                "footer": {
                    "text": "* Latest CWL war day (may still be in progress) · scores rounded to 2 decimals"
                },
            }
        )
    return embeds


def empty_state() -> dict[str, Any]:
    return {"schema_version": 1, "last_sync_date": None, "seasons": {}}


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_state()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise RuntimeError(f"State file contains invalid JSON: {path}") from error
    if (
        not isinstance(state, dict)
        or state.get("schema_version") != 1
        or not isinstance(state.get("seasons"), dict)
    ):
        raise RuntimeError(f"State file has an unsupported format: {path}")
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as temporary:
        json.dump(state, temporary, indent=2, sort_keys=True)
        temporary.write("\n")
        temporary_path = Path(temporary.name)
    temporary_path.replace(path)


def should_sync(now: datetime, state: dict[str, Any], force: bool = False) -> bool:
    if force:
        return True
    return now.hour == 22 and state.get("last_sync_date") != now.date().isoformat()


def _prune_old_snapshots(state: dict[str, Any], today: date) -> None:
    cutoff = today.fromordinal(today.toordinal() - STATE_RETENTION_DAYS)
    seasons = state["seasons"]
    for season in list(seasons):
        season_data = seasons[season]
        if not isinstance(season_data, dict) or not isinstance(season_data.get("snapshots"), dict):
            raise RuntimeError(f"State data for season {season} is invalid")
        snapshots = season_data["snapshots"]
        for snapshot_date in list(snapshots):
            try:
                parsed_date = date.fromisoformat(snapshot_date)
            except ValueError as error:
                raise RuntimeError(f"Invalid snapshot date in state: {snapshot_date}") from error
            if parsed_date < cutoff:
                del snapshots[snapshot_date]
        if not snapshots:
            del seasons[season]


def _change_text(current: dict[str, Any], previous: dict[str, Any] | None) -> str:
    if previous is None:
        return ""
    attacks = current["attacks"] - previous.get("attacks", 0)
    stars = current["stars"] - previous.get("stars", 0)
    destruction = current["destruction"] - previous.get("destruction", 0.0)
    return f"Since previous update: {attacks:+d} attacks · {stars:+d} ⭐ · {destruction:+.1f}% 💥"


def _discord_safe_text(value: str) -> str:
    escaped = value.replace("\\", "\\\\")
    for character in ("*", "_", "`", "~", "|"):
        escaped = escaped.replace(character, f"\\{character}")
    return escaped.replace("@", "@\u200b")


def _format_embed_pages(
    title: str,
    description: str,
    fields: list[dict[str, Any]],
    color: int,
    footer: str,
) -> list[dict[str, Any]]:
    pages = [
        fields[index : index + DISCORD_EMBED_FIELDS_LIMIT]
        for index in range(0, len(fields), DISCORD_EMBED_FIELDS_LIMIT)
    ] or [[]]
    embeds = []
    for page_number, page_fields in enumerate(pages, start=1):
        page_title = title if len(pages) == 1 else f"{title} · {page_number}/{len(pages)}"
        embed: dict[str, Any] = {
            "title": page_title[:256],
            "description": description[:4096],
            "color": color,
            "footer": {"text": footer[:2048]},
        }
        if page_fields:
            embed["fields"] = page_fields
        embeds.append(embed)
    return embeds


def format_messages(
    season: str,
    snapshot_date: str,
    participants: dict[str, dict[str, Any]],
    previous: dict[str, dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not participants:
        return [
            {
                "title": f"⚔️ CWL Daily Progress · {season}",
                "description": f"**{snapshot_date}** · No clan wars are available yet.",
                "color": 0x5865F2,
                "footer": {"text": "Clan War League · Daily update"},
            }
        ]

    players = []
    for tag, member in sorted(
        participants.items(), key=lambda item: (item[1]["name"].casefold(), item[0])
    ):
        name = " ".join(member["name"].split()).replace("@", "")
        if len(name) > 14:
            name = name[:13] + "…"
        town_hall = member.get("town_hall_level")
        players.append(
            (
                name,
                str(town_hall) if town_hall is not None else "?",
                f"{member['attacks']}/{member['eligible_attacks']}",
                str(member["stars"]),
                f"{member['destruction']:.0f}%",
                str(member["missed_attacks"]),
            )
        )

    rank_width = max(2, len(str(len(players))))
    name_width = max(6, max(len(player[0]) for player in players))
    headers = ("#", "Player", "TH", "Attacks", "Stars", "Destr.", "Missed")
    widths = (
        rank_width,
        name_width,
        2,
        7,
        5,
        6,
        6,
    )

    def render_row(cells: tuple[str, ...]) -> str:
        return "  ".join(
            cell.rjust(widths[index]) if index != 1 else cell.ljust(widths[index])
            for index, cell in enumerate(cells)
        )

    header = render_row(headers)
    separator = "  ".join("-" * width for width in widths)
    rows = [
        render_row((str(rank), *player))
        for rank, player in enumerate(players, start=1)
    ]
    description = (
        f"**{snapshot_date} · Latest finished war**\n"
        f"```text\n{header}\n{separator}\n" + "\n\n".join(rows) + "\n```"
    )
    if len(description) > 4096:
        raise RuntimeError("Daily CWL summary exceeds Discord's embed description limit")
    return [
        {
            "title": f"CWL Daily · {season}",
            "description": description,
            "color": 0x5865F2,
            "footer": {"text": f"{len(participants)} participants · Latest finished war"},
        }
    ]


def send_discord(
    webhook_url: str, embeds: list[dict[str, Any]], timeout: int = 30
) -> None:
    for embed in embeds:
        payload = json.dumps(
            {"embeds": [embed], "allowed_mentions": {"parse": []}}
        ).encode("utf-8")
        request = urllib.request.Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json", "User-Agent": "coc-cwl-discord-sync/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout):
                pass
        except urllib.error.HTTPError as error:
            raise RuntimeError(
                f"Discord webhook request failed (HTTP {error.code})"
            ) from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"Discord webhook request failed: {error.reason}") from error


def sync(
    api: ClashApi,
    clan_tag: str,
    webhook_url: str,
    state_path: Path,
    local_now: datetime,
    timezone_name: str,
    force: bool = False,
    post_messages: Callable[[str, list[dict[str, Any]]], None] = send_discord,
) -> bool:
    state = load_state(state_path)
    if not should_sync(local_now, state, force):
        return False

    season, wars = api.get_cwl(clan_tag)
    finished_war_day = last_finished_war_day(clan_tag, wars, timezone_name)
    finished_wars = [
        war
        for war in wars
        if war.get("state") == "warEnded"
        and _war_day(war, timezone_name) == finished_war_day
    ] if finished_war_day else []
    participants = aggregate_participants(clan_tag, finished_wars)
    recalculated_days = calculate_daily_scores(clan_tag, wars, timezone_name)
    today = local_now.date()
    snapshot_date = today.isoformat()
    season_data = state["seasons"].setdefault(
        season, {"snapshots": {}, "daily_scores": {}}
    )
    snapshots = season_data.get("snapshots")
    daily_scores = season_data.setdefault("daily_scores", {})
    if not isinstance(snapshots, dict) or not isinstance(daily_scores, dict):
        raise RuntimeError(f"State data for season {season} is invalid")
    previous_dates = [saved_date for saved_date in snapshots if saved_date < snapshot_date]
    previous = None
    if previous_dates:
        previous_date = max(previous_dates)
        previous_snapshot = snapshots[previous_date]
        if not isinstance(previous_snapshot, dict) or not isinstance(
            previous_snapshot.get("participants"), dict
        ):
            raise RuntimeError(f"Snapshot for {previous_date} is invalid")
        if previous_snapshot.get("finished_war_day") == finished_war_day:
            previous = previous_snapshot["participants"]

    snapshot = {
        "participants": participants,
        "finished_war_day": finished_war_day,
    }
    daily_label = finished_war_day or "No finished wars"
    messages = format_messages(season, daily_label, participants, previous)
    for day, scores in recalculated_days.items():
        daily_scores[day] = scores
    latest_war_day = max(daily_scores, default=snapshot_date)
    messages.extend(
        format_ranking_messages(season, daily_scores, latest_war_day)
    )
    snapshots[snapshot_date] = snapshot
    state["last_sync_date"] = snapshot_date
    _prune_old_snapshots(state, today)
    post_messages(webhook_url, messages)
    save_state(state_path, state)
    return True


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force",
        action="store_true",
        help="run now instead of waiting for 10:00 PM local time",
    )
    args = parser.parse_args()

    required = (
        "CLAN_TAG",
        "CLASH_API_TOKEN",
        "DISCORD_WEBHOOK_URL",
        "TIMEZONE",
        "STATE_FILE",
    )
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        raise SystemExit(f"Missing required environment variables: {', '.join(missing)}")

    timezone_name = os.environ["TIMEZONE"]
    if timezone_name == "LOCAL":
        now = datetime.now().astimezone()
    else:
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as error:
            raise SystemExit(f"Unknown TIMEZONE: {timezone_name}") from error
        now = datetime.now(timezone)
    state_path = Path(os.environ["STATE_FILE"])
    state = load_state(state_path)
    force = args.force
    if not should_sync(now, state, force):
        return

    sync(
        ClashApi(os.environ["CLASH_API_TOKEN"]),
        os.environ["CLAN_TAG"],
        os.environ["DISCORD_WEBHOOK_URL"],
        state_path,
        now,
        force=force,
        timezone_name=timezone_name,
    )


if __name__ == "__main__":
    main()
