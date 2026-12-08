"""Frontline Suite Discord intelligence bot.

    /sitrep            situation report + the tactical map picture
    /grid 0482 0619    what the S-2 knows about one grid square
    every 15 minutes   automatic SITREP in one channel (optional)

The bot knows nothing by itself. Each time it is asked, it phones the
Frontline backend, gets the same blurred picture the web map shows, and
re-tells it in Discord. It never sees raw player positions, because the
backend never hands them out.

Environment variables:
    DISCORD_TOKEN         required  bot token from the Discord developer portal
    FLS_API_URL           backend address          (default http://backend:8000)
    FLS_SERVER_ID         default game server      (default us-east-01)
    DISCORD_GUILD_ID      optional  register slash commands instantly in one server
    SITREP_CHANNEL_ID     optional  channel for the automatic SITREP
    SITREP_INTERVAL_MIN   optional  minutes between automatic SITREPs (default 15)
"""
from __future__ import annotations

import io
import logging
import os
import re
import sys
from typing import Any, Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

log = logging.getLogger("frontline.bot")

API_URL = os.getenv("FLS_API_URL", "http://backend:8000").rstrip("/")
DEFAULT_SERVER = os.getenv("FLS_SERVER_ID", "us-east-01")
GUILD_ID = int(os.getenv("DISCORD_GUILD_ID") or 0)
SITREP_CHANNEL_ID = int(os.getenv("SITREP_CHANNEL_ID") or 0)
SITREP_INTERVAL_MIN = max(1.0, float(os.getenv("SITREP_INTERVAL_MIN") or 15))

LEVEL_COLOUR = {"CRITICAL": 0xD62A2A, "HIGH": 0xFFB000, "ELEVATED": 0xE6D36A}
QUIET_COLOUR = 0x7A8A4A
SERVER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
FOOTER = "Reports are rounded to 25 m and fade with age. No live unit positions."


class BackendError(Exception):
    """The backend said no, or could not be reached."""


# --------------------------------------------------------------------------
# Pure text builders (no Discord, no network: easy to test)
# --------------------------------------------------------------------------
def _combat_aos(state: dict[str, Any], faction: str) -> list[dict[str, Any]]:
    aos = [
        f["properties"] for f in state["suspected_aos"]["features"]
        if f["properties"]["faction"] == faction
        and f["properties"]["report_mix"]["CONTACT_FIRE"] + f["properties"]["report_mix"]["CASUALTY"] > 0
    ]
    return sorted(aos, key=lambda p: -p["intensity"])


def sitrep_summary(state: dict[str, Any]) -> dict[str, Any]:
    """Boil the GeoJSON state down to the few lines a commander reads first."""
    hot = [f["properties"] for f in state["hot_zones"]["features"]]
    flot = [f["properties"] for f in state["flot_vectors"]["features"]]
    lines = [p for p in flot if not p["encirclement"]]
    pockets = [p for p in flot if p["encirclement"]]

    headline = []
    if lines:
        km = sum(p["length_m"] for p in lines) / 1000.0
        headline.append(f"**FLOT** {len(lines)} line{'s' if len(lines) != 1 else ''}, {km:.1f} km")
    else:
        headline.append("**FLOT** not established (need opposing control points)")
    for p in pockets:
        headline.append(
            f"**POCKET** {p.get('enclosed_faction', '?')} force encircled near `{p.get('pocket_mgrs', '?')}`"
        )

    hot_lines = [
        f"**{p['level']}** `{p['mgrs']}`  {' vs '.join(p['factions_engaged'])}"
        f"  ·  last report {p['freshest_report_min']:.0f} min ago"
        for p in hot[:5]
    ]

    fields: list[tuple[str, str]] = [
        ("Hot zones", "\n".join(hot_lines) if hot_lines else "No active fighting reported."),
    ]
    for faction in ("BLUFOR", "OPFOR", "INDEP"):
        aos = _combat_aos(state, faction)
        if aos:
            fields.append((
                f"{faction} suspected AOs",
                "\n".join(
                    f"`{p['mgrs']}`  {p['confidence_label'].lower()}  ·  ~{p['radius_m']:.0f} m"
                    f"  ·  {p['freshest_report_min']:.0f} min ago"
                    for p in aos[:4]
                ) + (f"\n…and {len(aos) - 4} more" if len(aos) > 4 else ""),
            ))
    held = state["stats"].get("sectors_held") or {}
    if held:
        fields.append(("Sectors held", "  ·  ".join(f"{k} {v}" for k, v in held.items())))

    top = hot[0]["level"] if hot else None
    return {
        "title": f"SITREP  ·  {state['theater']}  ·  DTG {state['dtg']}",
        "description": "\n".join(headline),
        "fields": fields,
        "colour": LEVEL_COLOUR.get(top, QUIET_COLOUR),
        "quiet": not hot and state["stats"].get("reports_still_credible", 0) == 0,
    }


def grid_summary(theater: str, data: dict[str, Any]) -> dict[str, Any]:
    lines = [data["assessment"]]
    for ao in data["inside_aos"]:
        lines.append(
            f"• {ao['faction']} {ao['confidence_label'].lower()} AO `{ao['id']}`"
            f" (last report {ao['freshest_report_min']:.0f} min ago)"
        )
    facts = []
    if data.get("elevation_m") is not None:
        facts.append(f"Elevation {data['elevation_m']:.0f} m")
    if data.get("nearest_flot_m") is not None:
        facts.append(f"FLOT {data['nearest_flot_m'] / 1000:.1f} km away")
    hz = data.get("nearest_hot_zone")
    if hz:
        facts.append(f"nearest hot zone `{hz['mgrs']}` ({hz['level']}, {hz['distance_m'] / 1000:.1f} km)")
    return {
        "title": f"GRID {data['formatted']}  ·  {theater}",
        "description": "\n".join(lines),
        "facts": "  ·  ".join(facts) or "No further information.",
        "colour": 0xD62A2A if data["inside_aos"] else QUIET_COLOUR,
    }


# --------------------------------------------------------------------------
# Discord client
# --------------------------------------------------------------------------
class FrontlineBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.http_session: Optional[aiohttp.ClientSession] = None
        self._last_auto_was_quiet = False

    async def setup_hook(self) -> None:
        self.http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        if GUILD_ID:
            guild = discord.Object(id=GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("slash commands registered in guild %s", GUILD_ID)
        else:
            await self.tree.sync()
            log.info("slash commands registered globally (can take up to an hour to appear)")
        if SITREP_CHANNEL_ID:
            self.auto_sitrep.start()

    async def close(self) -> None:
        if self.http_session:
            await self.http_session.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("logged in as %s; backend %s; default server %s", self.user, API_URL, DEFAULT_SERVER)

    # ---- backend calls ----
    async def _get(self, path: str, *, binary: bool = False) -> Any:
        assert self.http_session is not None
        try:
            async with self.http_session.get(API_URL + path) as resp:
                if resp.status == 404:
                    raise BackendError("That game server has not reported in yet.")
                if resp.status == 422:
                    detail = (await resp.json()).get("detail", "Invalid request.")
                    raise BackendError(str(detail))
                if resp.status != 200:
                    raise BackendError(f"Backend answered HTTP {resp.status}.")
                return await resp.read() if binary else await resp.json()
        except aiohttp.ClientError as exc:
            raise BackendError("Cannot reach the Frontline backend right now.") from exc

    async def build_sitrep(self, server_id: str) -> tuple[discord.Embed, discord.File, bool]:
        state = await self._get(f"/api/v1/theater/{server_id}/state")
        png = await self._get(f"/api/v1/theater/{server_id}/map.png", binary=True)
        s = sitrep_summary(state)
        embed = discord.Embed(title=s["title"], description=s["description"], colour=s["colour"])
        for name, value in s["fields"]:
            embed.add_field(name=name, value=value[:1024], inline=False)
        embed.set_image(url="attachment://sitrep.png")
        embed.set_footer(text=FOOTER)
        return embed, discord.File(io.BytesIO(png), filename="sitrep.png"), s["quiet"]

    # ---- automatic SITREP ----
    @tasks.loop(minutes=SITREP_INTERVAL_MIN)
    async def auto_sitrep(self) -> None:
        channel = self.get_channel(SITREP_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.fetch_channel(SITREP_CHANNEL_ID)
            except discord.DiscordException:
                log.warning("SITREP_CHANNEL_ID %s is not reachable by this bot", SITREP_CHANNEL_ID)
                return
        try:
            embed, file, quiet = await self.build_sitrep(DEFAULT_SERVER)
        except BackendError as exc:
            log.warning("auto SITREP skipped: %s", exc)
            return
        # Say "all quiet" once, then stay silent until something happens.
        if quiet and self._last_auto_was_quiet:
            return
        self._last_auto_was_quiet = quiet
        try:
            await channel.send(embed=embed, file=file)
        except discord.DiscordException as exc:
            log.warning("could not post SITREP: %s", exc)

    @auto_sitrep.before_loop
    async def _wait_until_ready(self) -> None:
        await self.wait_until_ready()


bot = FrontlineBot()


def _clean_server(server: Optional[str]) -> str:
    server_id = (server or DEFAULT_SERVER).strip()
    if not SERVER_ID_RE.match(server_id):
        raise BackendError("That does not look like a server id.")
    return server_id


@bot.tree.command(name="sitrep", description="Current situation report with the tactical map.")
@app_commands.describe(server="Game server id (leave empty for the default)")
async def sitrep(interaction: discord.Interaction, server: Optional[str] = None) -> None:
    await interaction.response.defer(thinking=True)
    try:
        embed, file, _ = await bot.build_sitrep(_clean_server(server))
    except BackendError as exc:
        await interaction.followup.send(f"SITREP unavailable: {exc}", ephemeral=True)
        return
    await interaction.followup.send(embed=embed, file=file)


@bot.tree.command(name="grid", description="What does the S-2 know about a grid square?")
@app_commands.describe(
    reference="Grid reference, 4 to 10 digits. Example: 0482 0619",
    server="Game server id (leave empty for the default)",
)
async def grid(interaction: discord.Interaction, reference: str, server: Optional[str] = None) -> None:
    digits = re.sub(r"[\s\-_/.,]", "", reference)
    if not digits.isdigit() or len(digits) not in (4, 6, 8, 10):
        await interaction.response.send_message(
            "Give me a grid like `0482 0619` (8 digits) or `048 061` (6 digits): easting first, then northing.",
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True)
    try:
        server_id = _clean_server(server)
        data = await bot._get(f"/api/v1/theater/{server_id}/grid/{digits}")
        state = await bot._get(f"/api/v1/theater/{server_id}/state")
    except BackendError as exc:
        await interaction.followup.send(f"Grid check unavailable: {exc}", ephemeral=True)
        return
    g = grid_summary(state["theater"], data)
    embed = discord.Embed(title=g["title"], description=g["description"], colour=g["colour"])
    embed.add_field(name="Around it", value=g["facts"][:1024], inline=False)
    embed.set_footer(text=f"Box size {data['precision_m']:g} m  ·  DTG {state['dtg']}  ·  {FOOTER}")
    await interaction.followup.send(embed=embed)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        log.error("DISCORD_TOKEN is empty. Put your bot token in .env and start again. Exiting.")
        return 0   # exit cleanly so Docker does not restart us in a loop
    bot.run(token, log_handler=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
