import re
from dataclasses import dataclass

from sheets import PublishedSheet


@dataclass(frozen=True)
class User:
    discord_id: str  # Numeric Discord ID or a username
    name: str
    team_id: str


@dataclass(frozen=True)
class Team:
    team_id: str
    school: str
    mascot: str
    conference: str


@dataclass(frozen=True)
class Game:
    season: str
    week: str
    home_team: str
    away_team: str
    neutral_site: bool
    home_rank: str
    away_rank: str
    status: str
    home_score: str
    away_score: str
    game_type: str = ""
    winner_team: str = ""
    bowl_name: str = ""
    overtime: str = ""

    def winner(self) -> str:
        """winner_team from the sheet, else worked out from the scores ('' if not decided)."""
        if self.winner_team:
            return self.winner_team
        try:
            home, away = int(self.home_score), int(self.away_score)
        except ValueError:
            return ""
        if home == away:
            return ""
        return self.home_team if home > away else self.away_team


@dataclass(frozen=True)
class Award:
    season: str
    award: str
    team_id: str
    player_name: str
    conference: str
    notes: str


@dataclass(frozen=True)
class Record:
    wins: int = 0
    losses: int = 0
    conf_wins: int = 0
    conf_losses: int = 0

    def __str__(self) -> str:
        return f"{self.wins}-{self.losses}"


@dataclass(frozen=True)
class Matchup:
    game: Game
    home_user: User | None
    away_user: User | None


def _truthy(value: str) -> bool:
    return value.strip().upper() in {"TRUE", "YES", "Y", "1"}


def _is_example(row: dict[str, str]) -> bool:
    return row.get("notes", "").lower().startswith("example row")


def clean_week(week: str) -> str:
    """'week 1' / 'Wk 01' / 'W1' -> '1'; 'Bowl' stays 'Bowl'."""
    week = re.sub(r"^(week|wk|w)\s*(?=\d)", "", week.strip(), flags=re.IGNORECASE)
    return str(int(week)) if week.isdigit() else week


def normalize_week(week: str) -> str:
    """Comparison key so weeks match however they were typed."""
    return clean_week(week).lower()


class Dynasty:
    """Typed views over the dynasty spreadsheet tabs."""

    def __init__(self, sheet: PublishedSheet):
        self.sheet = sheet

    async def config(self) -> dict[str, str]:
        return {row["key"]: row.get("value", "") for row in await self.sheet.rows("Config") if row.get("key")}

    async def users(self) -> list[User]:
        return [
            User(discord_id=row["discord_id"], name=row.get("name") or row["discord_id"], team_id=row["team_id"])
            for row in await self.sheet.rows("Users")
            if row.get("discord_id") and row.get("team_id") and _truthy(row.get("active") or "TRUE")
        ]

    async def teams(self) -> dict[str, Team]:
        return {
            row["team_id"]: Team(row["team_id"], row.get("school", ""), row.get("mascot", ""), row.get("conference", ""))
            for row in await self.sheet.rows("Teams")
            if row.get("team_id")
        }

    async def games(self) -> list[Game]:
        return [
            Game(
                season=row.get("season", ""),
                week=row.get("week", ""),
                home_team=row.get("home_team", ""),
                away_team=row.get("away_team", ""),
                neutral_site=_truthy(row.get("neutral_site", "")),
                home_rank=row.get("home_rank", ""),
                away_rank=row.get("away_rank", ""),
                status=row.get("status", ""),
                home_score=row.get("home_score", ""),
                away_score=row.get("away_score", ""),
                game_type=row.get("game_type", ""),
                winner_team=row.get("winner_team", ""),
                bowl_name=row.get("bowl_name", ""),
                overtime=row.get("overtime", ""),
            )
            for row in await self.sheet.rows("Games")
            if row.get("home_team") and row.get("away_team") and not _is_example(row)
        ]

    async def coach_history(self) -> list[tuple[str, str, str, str]]:
        """(discord_id, team_id, start_season, end_season) rows; end_season blank = still there."""
        return [
            (row["discord_id"], row["team_id"], row.get("start_season", ""), row.get("end_season", ""))
            for row in await self.sheet.rows("Coach_History")
            if row.get("discord_id") and row.get("team_id")
        ]

    async def awards(self) -> list[Award]:
        return [
            Award(
                season=row.get("season", ""),
                award=row.get("award", ""),
                team_id=row.get("team_id", ""),
                player_name=row.get("player_name", ""),
                conference=row.get("conference", ""),
                notes=row.get("notes", ""),
            )
            for row in await self.sheet.rows("Awards")
            if row.get("award") and not _is_example(row)
        ]


def users_for_season(users: list[User], history: list[tuple[str, str, str, str]], season: str) -> list[User]:
    """Each user with the team they coached in `season`.

    Uses Coach_History when it has a row covering that season for the user (so past seasons stay
    right after someone changes teams); otherwise falls back to their current team on Users.
    """
    def covers(start: str, end: str) -> bool:
        try:
            s = int(season)
            return (not start or int(start) <= s) and (not end or s <= int(end))
        except ValueError:
            return False

    result = []
    for user in users:
        team = next((t for d, t, start, end in history if d == user.discord_id and covers(start, end)), None)
        result.append(User(user.discord_id, user.name, team or user.team_id))
    return result


# Postseason weeks sort after the regular season, in this order.
_POSTSEASON_ORDER = ["ccg", "bowl", "cfp-r1", "cfp-qf", "cfp-sf", "ncg"]


def week_sort_key(week: str) -> tuple[int, int]:
    key = normalize_week(week)
    if key.isdigit():
        return (0, int(key))
    if key in _POSTSEASON_ORDER:
        return (1, _POSTSEASON_ORDER.index(key))
    return (2, 0)


def team_games(games: list[Game], team_id: str, season: str) -> list[Game]:
    """A team's games for a season in week order."""
    found = [g for g in games if g.season == season and team_id in (g.home_team, g.away_team)]
    return sorted(found, key=lambda g: week_sort_key(g.week))


def team_record(games: list[Game], team_id: str, season: str) -> Record:
    """Overall and conference record from decided games (conference = game_type 'Conference')."""
    wins = losses = conf_wins = conf_losses = 0
    for game in team_games(games, team_id, season):
        winner = game.winner()
        if not winner:
            continue
        won = winner == team_id
        wins, losses = wins + won, losses + (not won)
        if game.game_type.lower() == "conference":
            conf_wins, conf_losses = conf_wins + won, conf_losses + (not won)
    return Record(wins, losses, conf_wins, conf_losses)


def week_matchups(games: list[Game], users: list[User], season: str, week: str) -> tuple[list[Matchup], list[User]]:
    """Games in a week that involve at least one user team, plus the users on a bye."""
    by_team = {user.team_id: user for user in users}
    matchups: list[Matchup] = []
    playing: set[str] = set()

    for game in games:
        if game.season != season or normalize_week(game.week) != normalize_week(week):
            continue
        home_user, away_user = by_team.get(game.home_team), by_team.get(game.away_team)
        if not (home_user or away_user):
            continue
        matchups.append(Matchup(game, home_user, away_user))
        playing.update((game.home_team, game.away_team))

    byes = [user for user in users if user.team_id not in playing]
    return matchups, byes
