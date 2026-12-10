# Excalibur access on the VPS

The Moscow game region is `2.152.87.133:7910`. Discord sign-in uses the separate
web endpoint configured as `public_url` and the redirect `<public_url>/callback`.
Register the exact redirect in the Discord Developer Portal. Configure
`discord_client_secret` in the VPS environment or `config.local.json`.

To grant the project owner moderation rights on the current server, merge
these settings into the existing `config.local.json` and restart the server:

```json
{
  "admin_discord_ids": ["297992053999271938"],
  "discord_client_id": "1580084682681225248"
}
```

`admin_discord_ids` uses personal Discord user IDs verified by login, never
display names or the application ID. Check the configured IDs with `admins`
in the server console. In the game, the account's Moderation panel manages
reports, bans, mutes, ratings and announcements. The server checks the
account's permissions again on every moderation request.

| VPS console command | What it does |
| --- | --- |
| `who`, `admins` | Show online players or configured Discord admin IDs |
| `say <text>`, `popup <text>` | Send a notice or popup |
| `kick <name> [reason]` | Sign the player out of the game |
| `ban <name> [minutes] [reason]`, `unban <name>`, `bans` | Manage bans. Omit the duration for a permanent ban |
| `mute <name> [minutes] [reason]`, `unmute <name>`, `mutes` | Manage chat restrictions |
| `reports [all]`, `dismiss <id>` | Review or dismiss reports |
| `announce <text>`, `unannounce <id>`, `announcements` | Manage persistent announcements |
| `resetrating <name> [ladder]`, `backup` | Reset ratings or make a database backup |

Existing bans are written to the server database and sign out connected
players. They need no Git push and no client download. Existing
`whitelist_file` can be used as a temporary allowlist after Discord login is
verified. Include the owner's ID in that file when enabling it.

The future launcher access screen needs a shared account authority for all
regions. Requests, roles and revocations belong there. Each region must still
verify admission and reject guest access. Launcher visibility alone cannot
enforce those rules. A launcher reinstall may clear local sign-in, but the
server's rejection or ban must survive it until an administrator permits
another attempt.

The shared admission API can be enabled on the designated login host with
`"shared_access_owner": "297992053999271938"`. It stores requests and
roles in `data/access.sqlite` by default. Back up that file alongside
`accounts.sqlite`. Set `shared_access_db` if the service uses a different
data directory. The existing OAuth sessions authenticate the API and the
owner ID is checked on the server. Set the launcher repository variable
`EXCALIBUR_ACCESS_URL` to that host's HTTPS origin before building the
gated launcher. For local development, the launcher accepts a loopback
HTTP origin via the environment variable of the same name.

For the first region, run the web and game services with the same account
store and access database. After verifying the launcher sign-in, enable
`"require_shared_access": true` in that region's server configuration. The
game server will then reject guests and accept only a valid single-use
game ticket issued to an approved account. A new game connection after a
disconnect currently requires a fresh launch from the app. For additional regions, set `shared_access_url` to
`https://auth.excaliburlogin.xyz` in each regional server's local configuration.
Set `region_access_key` on the authority and regional servers to the same
random secret (generate it with `python -c "import secrets; print(secrets.token_hex(32))"`).
Keep this secret in server-local configuration. Restart the affected services.
The authority consumes each ticket once across all regions and checks the same
Discord/device binding before issuing it. Regions cache admission for five seconds
and keep local game accounts and progress.

Before choosing where to run sign-in, check outbound DNS and HTTPS on
that VPS with `curl --fail --max-time 10 https://discord.com/api/v10/gateway`.
The Discord redirect hostname can stay the same if the service moves to
another VPS.
