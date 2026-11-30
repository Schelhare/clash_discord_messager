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

Town Hall base values used are TH8–TH18: 70, 73, 76, 79, 82, 85, 88, 91, 94,
97, and 100. The bot validates the required war results, Town Hall levels,
positions, and timestamps; it reports an error instead of estimating missing
scoring data. Daily scores are keyed by the CWL war's local start date. Each
sync recalculates those dates from the full API results, so updated/corrected
war data replaces that day's scores before cumulative totals are rebuilt.

## Setup

1. Create a Clash of Clans API key at
   [developer.clashofclans.com](https://developer.clashofclans.com/). The API
   requires the key's allowed IP address to match the machine making requests.
   For that reason, the included GitHub Actions workflow uses a self-hosted
   runner with a stable public IP. Register a Linux runner for this repository
   and ensure that runner's public IP is allowed by the API key.
2. Create a Discord webhook for the channel where updates should appear.
3. Add these repository secrets in **Settings → Secrets and variables →
   Actions**:
   - `CLASH_API_TOKEN` — the Clash of Clans API key.
   - `DISCORD_WEBHOOK_URL` — the Discord webhook URL.
   - `CLAN_TAG` — your clan tag, including the leading `#`.
4. Add these repository variables in **Settings → Secrets and variables →
   Actions → Variables**:
   - `TIMEZONE` — an IANA timezone, such as `Europe/Amsterdam`.
   - `STATE_FILE` — an absolute path for the progress state on the persistent
     self-hosted runner, outside the repository checkout.
5. Enable Actions and run **Sync Clash of Clans CWL → Run workflow** once to
   verify the configuration. The scheduled job checks hourly and sends at
   10:00 PM in the configured timezone.

The workflow stores its progress history on the self-hosted runner and does
not commit clan data to the repository. Keep the runner and `STATE_FILE` path
stable between runs so daily snapshots remain available. Do not add webhook
or API credentials to the repository.

## Run locally

Requires Python 3.11 or newer. Copy `.env.example` to `.env` and set your clan
tag, Clash API token, and Discord webhook URL. The `.env` file is loaded
automatically and is excluded from Git:

```sh
cp .env.example .env
python cwl_sync.py --force
```

Set `TIMEZONE` to an IANA timezone and `STATE_FILE` to the state JSON path in
`.env` as well. A normal run only posts once per local date during the 10 PM
hour; `--force` bypasses that schedule check. The scheduled workflow runs at
the start of each UTC hour because GitHub cron uses UTC and does not adjust
for daylight saving time. The script applies the configured timezone and
prevents duplicate daily posts.

Run the test suite with:

```sh
python -m unittest discover -s tests -v
```
