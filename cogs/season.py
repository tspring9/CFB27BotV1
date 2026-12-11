import re

import discord
from discord import app_commands
from discord.ext import commands

from cogs.dynasty import SHEET_ERRORS
from dynasty import Award, Game, Team, User, clean_week, team_games, team_record, users_for_season

EMBED_LIMIT = 4000  # Discord allows 4096 characters in an embed description
COLOR = discord.Color.dark_orange()


def school(teams: dict[str, Team], team_id: str) -> str:
    team = teams.get(team_id)
    return team.school if team else team_id


def week_label(week: str) -> str:
    week = clean_week(week)
    return f"Wk {week}" if week.isdigit() else week


def clip(text: str) -> str:
    return text if len(text) <= EMBED_LIMIT else text[: EMBED_LIMIT - 2] + "\n…"


def game_line(game: Game, team_id: str, teams: dict[str, Team]) -> str:
    """One line of a team's schedule, from that team's point of view."""
    home = game.home_team == team_id
    opponent = school(teams, game.away_team if home else game.home_team)
    where = "vs" if game.neutral_site or home else "@"
    winner = game.winner()

    if winner:
        result = "**W**" if winner == team_id else "L"
        mine, theirs = (game.home_score, game.away_score) if home else (game.away_score, game.home_score)
        score = f" {mine}-{theirs}" if mine and theirs else " (simmed)"
        if game.overtime and game.overtime not in ("0", "FALSE"):
            score += " OT"
    else:
        result, score = "—", f" ({game.status or 'Scheduled'})"

    line = f"`{week_label(game.week):>6}` {result}{score} {where} {opponent}"
    if game.bowl_name:
        line += f" · *{game.bowl_name}*"
    return line


def postseason_summary(games: list[Game], team_id: str) -> str:
    """'Won Music City Bowl' / 'Lost Sugar Bowl (CFP Semifinal)' for the team's last postseason game."""
    post = [g for g in games if g.bowl_name and g.winner()]
    if not post:
        return ""
    last = post[-1]
    return f"{'Won' if last.winner() == team_id else 'Lost'} {last.bowl_name}"


def split_award(award: Award) -> tuple[str, str]:
    """Award title and detail. 'Other' awards keep their real name in notes, e.g. 'Jet Award (WR)'."""
    match = re.match(r"(.+?)\s*\((.+)\)$", award.notes)
    if award.award.lower() == "other" and award.notes:
        return (match.group(1), match.group(2)) if match else (award.notes, "")
    if match:  # e.g. Coach of the Year + 'Bear Bryant COTY Award (HC)'
        return f"{award.award} · {match.group(1)}", match.group(2)
    return award.award, award.notes


class SeasonCog(commands.Cog, name="Season"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.dynasty = bot.dynasty

    async def _season(self, season: str | None) -> str:
        return (season or "").strip() or (await self.dynasty.config()).get("current_season", "")

    async def _season_users(self, season: str) -> list[User]:
        return users_for_season(await self.dynasty.users(), await self.dynasty.coach_history(), season)

    async def _reply(self, interaction: discord.Interaction, build) -> None:
        await interaction.response.defer(thinking=True)
        try:
            embed = await build()
        except SHEET_ERRORS as exc:
            await interaction.followup.send(f"⚠️ Couldn't read the dynasty sheet: {exc}")
            return
        await interaction.followup.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # /standings ---------------------------------------------------------------------------------
    @app_commands.command(name="standings", description="Each coach's record for a season")
    @app_commands.describe(season="Season, e.g. 2026. Defaults to current_season in Config.")
    async def standings(self, interaction: discord.Interaction, season: str | None = None) -> None:
        async def build() -> discord.Embed:
            year = await self._season(season)
            users, teams, games = await self._season_users(year), await self.dynasty.teams(), await self.dynasty.games()
            rows = []
            for user in users:
                record = team_record(games, user.team_id, year)
                rows.append((record, user))
            rows.sort(key=lambda r: (-r[0].wins, r[0].losses, r[1].name.lower()))

            lines = []
            for place, (record, user) in enumerate(rows, start=1):
                team = teams.get(user.team_id)
                conf = f" · {team.conference} {record.conf_wins}-{record.conf_losses}" if team else ""
                post = postseason_summary(team_games(games, user.team_id, year), user.team_id)
                line = f"**{place}. {school(teams, user.team_id)}** ({user.name}) — **{record}**{conf}"
                if post:
                    line += f"\n   ↳ {post}"
                lines.append(line)

            embed = discord.Embed(title=f"{year} Standings", color=COLOR)
            embed.description = clip("\n".join(lines) or "No coaches found on the Users tab.")
            embed.set_footer(text="Records are calculated from the Games tab.")
            return embed

        await self._reply(interaction, build)

    # /results ------------------------------------------------------------------------------------
    async def _team_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            users, teams = await self.dynasty.users(), await self.dynasty.teams()
        except SHEET_ERRORS:
            return []
        current = current.lower()
        options = [(f"{school(teams, u.team_id)} ({u.name})", u.team_id) for u in users]
        options += [(t.school, t.team_id) for t in teams.values() if t.team_id not in {u.team_id for u in users}]
        matches = [o for o in options if current in o[0].lower() or current == o[1].lower()]
        return [app_commands.Choice(name=name, value=value) for name, value in matches[:25]]

    @app_commands.command(name="results", description="A team's full season: every game and score")
    @app_commands.describe(
        team="Team or coach. Defaults to your own team.",
        season="Season, e.g. 2026. Defaults to current_season in Config.",
    )
    async def results(self, interaction: discord.Interaction, team: str | None = None, season: str | None = None) -> None:
        async def build() -> discord.Embed:
            year = await self._season(season)
            users, teams, games = await self._season_users(year), await self.dynasty.teams(), await self.dynasty.games()
            team_id = self._resolve_team(team, interaction.user, users, teams)
            if not team_id:
                wanted = team or "your team"
                return discord.Embed(
                    title="Team not found",
                    description=f"Couldn't find **{wanted}**. Use a team code (STAN), school name, or coach name.",
                    color=COLOR,
                )

            schedule = team_games(games, team_id, year)
            record = team_record(games, team_id, year)
            coach = next((u.name for u in users if u.team_id == team_id), None)
            title = f"{year} {school(teams, team_id)}" + (f" ({coach})" if coach else "")
            embed = discord.Embed(title=f"{title} — {record}", color=COLOR)
            if schedule:
                embed.description = clip("\n".join(game_line(g, team_id, teams) for g in schedule))
            else:
                embed.description = "No games on the Games tab for this team and season."
            embed.set_footer(text=f"Conference {record.conf_wins}-{record.conf_losses}")
            return embed

        await self._reply(interaction, build)

    results.autocomplete("team")(_team_choices)

    @staticmethod
    def _resolve_team(query: str | None, caller: discord.abc.User, users: list[User], teams: dict[str, Team]) -> str:
        if not query:
            me = next((u for u in users if u.discord_id in (str(caller.id), caller.name) or
                       u.discord_id.lower().lstrip("@") == caller.name.lower()), None)
            return me.team_id if me else ""
        q = query.strip().lower()
        if q.upper() in teams:
            return q.upper()
        for user in users:
            if q in (user.name.lower(), user.discord_id.lower()):
                return user.team_id
        for t in teams.values():
            if q == t.school.lower():
                return t.team_id
        starts = [t for t in teams.values() if t.school.lower().startswith(q)]
        return starts[0].team_id if len(starts) == 1 else ""

    # /awards -------------------------------------------------------------------------------------
    @app_commands.command(name="awards", description="Season award winners and All-Americans")
    @app_commands.describe(season="Season, e.g. 2026. Defaults to current_season in Config.")
    async def awards(self, interaction: discord.Interaction, season: str | None = None) -> None:
        async def build() -> discord.Embed:
            year = await self._season(season)
            users, teams = await self._season_users(year), await self.dynasty.teams()
            coach_of = {u.team_id: u.name for u in users}
            found = [a for a in await self.dynasty.awards() if a.season == year]

            def who(a: Award) -> str:
                tag = f" ⭐ {coach_of[a.team_id]}" if a.team_id in coach_of else ""
                return f"{school(teams, a.team_id)}{tag}"

            champs, honors, all_americans = [], [], []
            for a in found:
                kind = a.award.lower()
                if kind == "national champion":
                    champs.append(f"🏆 **National Champion** — {who(a)}")
                elif kind == "conference champion":
                    conf = a.conference or (teams[a.team_id].conference if a.team_id in teams else "Conference")
                    champs.append(f"🥇 **{conf} Champion** — {who(a)}")
                elif kind == "all-american":
                    all_americans.append(f"{a.player_name} — {a.notes or 'All-American'}, {who(a)}")
                else:
                    title, detail = split_award(a)
                    name = a.player_name or "—"
                    detail = f" ({detail})" if detail else ""
                    honors.append(f"**{title}** — {name}{detail}, {who(a)}")

            sections = []
            if champs:
                sections.append("__Champions__\n" + "\n".join(champs))
            if honors:
                sections.append("__Awards__\n" + "\n".join(honors))
            if all_americans:
                sections.append("__All-Americans__\n" + "\n".join(all_americans))

            embed = discord.Embed(title=f"{year} Awards", color=COLOR)
            embed.description = clip("\n\n".join(sections) or "No awards entered for this season yet.")
            if coach_of:
                embed.set_footer(text="⭐ = a league coach's team")
            return embed

        await self._reply(interaction, build)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SeasonCog(bot))
