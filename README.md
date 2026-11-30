# Clash of Clans CWL Discord Sync

This Python project posts daily CWL progress and a weekly ranking to a Discord
webhook using formatted Discord embeds. The first message is a clean,
monospaced daily table of attacks, stars, destruction, and missed attacks for
only the most recently finished CWL war day. It fits up to 50 participants in
one embed. The weekly ranking is rendered as a separate monospaced table with
one column per war day and a cumulative total. Long rankings are split across
embed pages. A dated snapshot is kept for each day so progress can be reviewed
throughout the week.

## Weekly ranking

The daily Discord post also includes a CWL leaderboard. It totals each player's
unrounded daily attack and defense scores across the season, then displays
scores rounded to two decimals. A daily score is the player's attack score plus
their defense score:

- Attack: star points (0/10/26/40 for 0/1/2/3 stars), destruction percentage
  divided by 10, target Town Hall difficulty (`target TH base - 92`, clamped to
  0–15), target position bonus (`15 - 0.5 × (position - 1)`), and Town Hall
  matchup (`5 × target TH difference`, clamped to -10–10). Each missed attack
  in an ended war subtracts 20 points. No bonus uses the attacker's own map
  position.
- Defense: star points against (12.50/8.33/4.17/0 for 0/1/2/3 stars), prevented
  destruction `(100 - destruction) / 20` capped at 5 (zero for a 3-star
  defense), defender Town Hall difficulty (`max(0, min(15, own TH base - 92)) /
  3`), enemy attacker position (`5 - 0.15 × (position - 1)`), and Town Hall
  matchup (`3.75 × enemy TH difference`, clamped to -7.5–7.5). A player's
  defense score is the average of their defenses; players not attacked receive
  the average of the defense scores of players who were attacked that day.

Town Hall base values used are TH8–TH19: 67, 70, 73, 76, 79, 82, 85, 88, 91,
94, 97, and 100. The bot validates the required war results, Town Hall levels,
positions, and timestamps; it reports an error instead of estimating missing
scoring data. Daily scores are keyed by the CWL war's local start date. Each
sync recalculates those dates from the full API results, so updated/corrected
war data replaces that day's scores before cumulative totals are rebuilt.

## Quick start

Requires Python 3.11 or newer. Create a Clash of Clans API key at
[developer.clashofclans.com](https://developer.clashofclans.com/) and a Discord
webhook for the channel where updates should appear. The API key's allowed IP
address must match the machine making requests.

Copy `.env.example` to `.env` and fill in `CLAN_TAG`, `CLASH_API_TOKEN`, and
`DISCORD_WEBHOOK_URL`. `TIMEZONE=LOCAL` uses your computer's configured local
timezone and `STATE_FILE` has a usable default. The script reads `.env`
automatically; it is excluded from Git, so keep your credentials there and do
not commit it.

### Windows (PowerShell)

```powershell
git clone https://github.com/Schelhare/clash_discord_messager.git
Set-Location clash_discord_messager
py -3.11 --version
Copy-Item .env.example .env
notepad .env
py -3.11 cwl_sync.py --force
```

Install Git and Python 3.11 or newer first if needed. Create a Clash of Clans
API key and Discord webhook, then enter their values in `.env`.

Set the Windows timezone in **Settings → Time & language → Date & time**.
`TIMEZONE=LOCAL` uses that timezone without installing extra Python packages.

### WSL (Ubuntu)

```sh
sudo apt update
sudo apt install -y git python3
cd ~
git clone https://github.com/Schelhare/clash_discord_messager.git
cd clash_discord_messager
python3 --version
cp .env.example .env
nano .env
python3 cwl_sync.py --force
```

Create a Clash of Clans API key and a Discord webhook, then enter their values
in `.env`. Use Python 3.11 or newer.

`--force` runs immediately. Without it, the script posts once per local date
during the 10 PM hour, using `TIMEZONE` from `.env`. You can use an IANA
timezone name instead of `LOCAL` when timezone data is available.

Run the test suite with:

```sh
python -m unittest discover -s tests -v
```
