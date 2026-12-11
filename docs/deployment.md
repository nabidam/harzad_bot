# Deployment

Production host: **nl** (`185.214.10.121`, Ubuntu 24.04, user `navid`, root for system changes).
Deploy target: `main` branch — GitHub Actions (`.github/workflows/deploy.yml`) runs the test
suite, then SSHes to the box and runs `scripts/deploy.sh`.

## Topology

| Component | Where | Notes |
|---|---|---|
| Bot (PTB polling + embedded mini-app web server) | systemd `harzad-bot`, user `navid`, `uv run` | `127.0.0.1:8377` for the web server |
| Postgres 18 | docker container `harzad-pg`, volume `harzad_pg_data` | `127.0.0.1:5432`, db `harzad_db`, user `baaham` |
| Mini App HTTPS | nginx vhost `harzad.navidam.ir` → `127.0.0.1:8377` | cert in `/etc/letsencrypt/live/harzad.navidam.ir` |
| `.env` | `/home/navid/projects/harzad_bot/.env` (gitignored) | provisioned once, **never touched by deploys** |

The VPS has direct egress for Telegram (`TG_PROXY` empty). YouTube does **not** accept
that datacenter IP: requests are answered with "Sign in to confirm you're not a bot"
(the visitor-only cookie file cannot fix that). The VPS must, therefore, set
`YT_PROXY` — on `nl` that is the root-owned xray inbound on `127.0.0.1:45000`
(Cloudflare WARP egress). `utils.youtube_dl.proxy_opts()` passes it to every
yt-dlp path: chat video, chat mp3 and the Mini App probe/download. The dev box
uses its own xray on `127.0.0.1:10808`.

yt-dlp 2026 also needs an external JavaScript runtime to solve YouTube's player
JS (EJS). Without one it warns "extraction without a JS runtime has been
deprecated, and some formats may be missing" and YouTube intermittently answers
"Video unavailable" (incident 2026-12-10 18:10, one Spotify track). `nl` keeps
Deno outside the service PATH, so `.env` must point at it explicitly:

```
YT_JS_RUNTIMES=deno:/home/navid/.local/bin/deno
```

`utils.youtube_dl.js_runtime_opts()` feeds it to chat video/mp3 and the Mini App
paths; `main.py` appends `--js-runtimes …` to spotdl's `yt_dlp_args`. The dev box
may leave it empty (yt-dlp falls back to `deno` on `PATH`).

**Fallback links (>50 MB).** `prepare_link` builds
`<MINIAPP_URL>/downloads/<path relative to HOST_ROOT>`; the Mini App server
serves `HOST_ROOT` at `/downloads/` (`handle_download_file`, Range support), and
nginx proxies everything to it. `MINIAPP_URL` must therefore be the public HTTPS
origin (`https://harzad.navidam.ir` on `nl`) — `HOSTNAME` is only the legacy
fallback when the Mini App is disabled. `DOWNLOAD_MP3_PATH` /
`DOWNLOAD_VIDEO_PATH` no longer need a trailing slash (`outtmpl` uses
`os.path.join`), so files always land inside those directories.

The AI chat's `LLM_BASE_URL` points at the dev box's local LLM and is unreachable from the
VPS — AI chat tasks fail gracefully until it is pointed at a real OpenAI-compatible endpoint.

## One-time setup (already done on 2026-11-24)

1. `uv` installed for `navid` (`~/.local/bin/uv`).
2. Postgres container (volume mounts at `/var/lib/postgresql`, the PG18 layout —
   mounting at `.../data` crash-loops):
   `docker run -d --name harzad-pg --restart unless-stopped -e POSTGRES_USER=baaham \
   -e POSTGRES_PASSWORD=... -e POSTGRES_DB=harzad_db -v harzad_pg_data:/var/lib/postgresql \
   -p 127.0.0.1:5432:5432 postgres:18`
3. Initial data migrated from the dev box via `pg_dump -Fc` → `pg_restore`.
4. `/etc/sudoers.d/harzad-bot`: `navid` may `systemctl restart harzad-bot` / `is-active`
   (passwordless, nothing else).
5. Systemd unit — install `deploy/systemd/harzad-bot.service` to
   `/etc/systemd/system/harzad-bot.service`, then `systemctl daemon-reload && systemctl enable harzad-bot`.
   `Restart=always`; `ExecStart` uses `--no-sync` (the venv is owned by
   `scripts/deploy.sh`'s `uv sync --frozen --no-dev`; the service must not re-sync on start).
6. nginx vhost: `deploy/nginx/harzad.navidam.ir.conf` → `/etc/nginx/sites-available/` +
   symlink in `sites-enabled`, `nginx -t && systemctl reload nginx`.
7. SSH: repo deploy key `gh-actions-nl` (read-only) → `navid`'s `authorized_keys`;
   GitHub secrets `NL_DEPLOY_KEY` (private key) and `NL_HOST_KEY` (host key).
8. Deno for yt-dlp's YouTube challenge solving (2026-12-11): install the binary
   for `navid` (no root needed):
   ```bash
   curl -fsSL https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
     -o /tmp/deno.zip && unzip -o /tmp/deno.zip -d ~/.local/bin && deno --version
   ```
   Then set `YT_JS_RUNTIMES=deno:/home/navid/.local/bin/deno` in `.env` and
   restart the service. Spotdl checks the same runtime (its log warning
   `Some YouTube downloads require Deno` disappears).

## Routine operations

```bash
# deploy is automatic on push to main; manually:
ssh navid@185.214.10.121 'bash ~/projects/harzad_bot/scripts/deploy.sh'

# logs
ssh root@185.214.10.121 'journalctl -u harzad-bot -f'

# DB
ssh navid@185.214.10.121 'docker exec -it harzad-pg psql -U baaham -d harzad_db'

# backup
ssh root@185.214.10.121 'docker exec harzad-pg pg_dump -U baaham harzad_db -Fc' > harzad_db.dump
```

New release branch / host: create the systemd unit + sudoers + nginx vhost there first,
then push. Deploys never create the `.env` — copy one and adjust paths.
