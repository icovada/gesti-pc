# gesti-pc

Management tool for a group of "Protezione Civile" volunteers (Italian civil protection).

The system is administered via the **Django Admin** pages, but its primary interface for
laypeople is the **Telegram Bot** — its crown jewel. Every volunteer (Volontario) interacts
with the system through their linked Telegram account.

Two main functions:
- **Calendar / sign-up** — `Servizio` and `ScheduledTask` alert volunteers about upcoming
  events and tasks; sign-up happens through a Telegram poll.
- **Time-keeping** — volunteers clock in and out (`Timbratura`).

Volunteers are tracked by their Italian **Codice Fiscale** (tax code). All UI, data, and
messages are in **Italian** (locale `it-it`, timezone `Europe/Rome`).

## Tech stack

- **Python** ≥ 3.13 (`.python-version`)
- **Django** ≥ 6.0.1
- **python-telegram-bot[job-queue]** ≥ 22.5 — async bot framework; in-process `job_queue`
  handles all scheduling (no Celery)
- **python-codicefiscale** — Italian tax-code validation
- **gunicorn** — production WSGI server
- **Package manager: `uv`** (`uv.lock`). Use `uv run`, `uv add`, etc.
- **Linter/formatter: `ruff`**
- **Database: SQLite** (`src/db.sqlite3`)
- **Nix flake** for NixOS deployment (`flake.nix`, `nix/`); no Docker, no CI workflows yet.

## Layout

```
src/
├── manage.py
├── gesti_pc/          # Django project config (settings.py, urls.py, wsgi/asgi)
├── volontario/        # Volunteers, organizations, certifications, vehicles, objects
├── servizio/          # Services/events, scheduled tasks, checklists, time tracking
├── tg_bot/            # Telegram bot — primary user interface
│   ├── bot.py         # Core bot logic (~1800 lines): handlers + scheduled jobs
│   ├── models.py      # TelegramUser, LoginToken, AllertaMeteoStato
│   ├── oidc.py        # "Log in with Telegram" (OpenID Connect) client
│   ├── notify.py      # Telegram messages sent from the web process
│   ├── views.py       # Web login flow
│   └── management/commands/runbot.py
├── magazzino/         # Warehouse (3D rooms, stock, movements) + personal gear (dotazioni)
├── webapp/            # Web app at /app/ — browser + Telegram Mini App (reports)
└── campo/             # Placeholder app (no models yet)
```

## Models by app

**volontario** (`src/volontario/models.py`)
- `Volontario` — volunteer; PK is `codice_fiscale`; linked to an org and a Django user.
  `attivo = False` (admin checkbox or "Disattiva" action) = left the organization: `save()`
  emits `volontario_disattivato` / `volontario_riattivato` (`volontario/signals.py`) and
  each app cleans up its own data — Django user `is_active=False`, badges revoked,
  `TelegramUser` unlinked + kicked from the survey group (ban+unban, `notify.py`; the bot
  must be a group admin), future availabilities / incarichi / open tasks removed, push and
  iCal deleted. `Timbratura` rows are never touched, so hours stay in reports. `/start` refuses
  an inactive codice fiscale; reactivating re-enables the user, then the volunteer runs `/start` again
- `Organizzazione` — organization/group
- `Certificazione` / `CertificazioneVolontarioMap` — certifications and their M2M mapping
- `TipoVeicolo` / `Veicolo` — vehicles (PK = targa/plate)
- `Badge` — a volunteer's ID badge; its 10-char Crockford-base32 `token` is the public QR URL
  `/QR/<token>` (uppercase so the QR uses alphanumeric mode → version 2, 25×25). Generated via
  the "Genera nuovo badge" action on Volontario (revokes older ones); QR SVG/PNG downloaded
  from the Badge admin page (`segno`). The public page (`volontario/views.py`) needs no login
  and shows only name, organization, qualifications and `Organizzazione.telefono`; revoked
  badges answer 410 "Badge non valido".

**servizio** (`src/servizio/models.py`)
- `Servizio` — an event volunteers sign up for; sends a Telegram availability poll once it is
  due: at `poll_send_date`, or 14 days before the start when empty (`ANTICIPO_SONDAGGIO`,
  `Servizio.invio_sondaggio`). Due on save → sent by the post_save signal; otherwise the
  bot's `send_scheduled_polls` job sends it later, so a whole year can be loaded in advance.
  End time is required and servizi may not overlap (`Servizio.sovrapposti()`, enforced in
  `Servizio.clean()` — so admin and web forms); the error links the clashing
  servizio's admin page. Old rows without an end occupy the rest of their day
- `ServizioType` — service category (equipment requirements + checklist templates)
- `VolontarioServizioMap` — M2M of volunteer ↔ service with poll response (Sì/No)
- `ChecklistTemplateItem` — template checklist items for a service type
- `ScheduledTask` — a task with a deadline and assigned volunteers
- `ChecklistItem` — checklist item for a `ScheduledTask` (tracks who/when completed)
- `Incarico` — a standing role (e.g. warehouse management), assigned to volunteers directly or
  via Django groups (`Incarico.per_volontario()`); volunteers log time against it any time
- `Timbratura` — clock in/out entry; links to at most one of `Servizio`, `ScheduledTask` or
  `Incarico` (`attivita` gives the linked name); `inserita_manualmente`
  / `modificata_at` flag entries a volunteer added or corrected from the web app

**tg_bot** (`src/tg_bot/models.py`)
- `TelegramUser` — 1:1 link between Telegram ID and `Volontario`; tracks linking status
- `LoginToken` — one-time web-login token (10-min expiry)
- `AllertaMeteoStato` — last notified AllertaLOM alert level per (comune, category); used
  to de-duplicate weather-alert notifications

**webapp** (`src/webapp/models.py`)
- `PushSubscription` — a device's Web Push subscription, linked to a `Volontario`
- `CalendarioToken` — secret token for a volunteer's iCal feed (regenerable)

**magazzino** (`src/magazzino/models.py`)
- `TipoDotazione` — equipment type
- `Dotazione` — equipment assigned to a volunteer (size, issue/return dates, active flag)
- `RequisitoServizioType` — equipment required per service type (drives reminders)
- `Locale` — a warehouse room (metres; origin in a corner, x = larghezza, y = profondità)
- `Mobile` — furniture block in a room (scaffale/armadio/cassettiera/area): centre `x`,`y`,
  `rotazione` 0/90/180/270 (0 = front faces +y, 90 = +x), size, `righe` × `colonne`.
  `clean()` keeps it inside the walls and off other mobili; `save()` syncs its `Vano` grid
  (shrinking is refused while a removed cell holds stock)
- `Vano` — one cell (riga 1 = bottom, colonna 1 = left seen from the front); 8-char Crockford
  `token` (`gesti_pc/tokens.py`, shared with `Badge`) printed as a QR label → `/M/<TOKEN>`
- `Categoria`, `Articolo` — catalogue entry (unità, optional `scorta_minima`; `tipo_dotazione`
  set = personal gear that can be handed to a volunteer)
- `Giacenza` — a quantity of an articolo in a vano (no vano = "da collocare"); taglia,
  matricola (serial ⇒ qty 1), scadenza. Old `volontario.Oggetto` rows were migrated here
- `Movimento` — append-only log (carico, prelievo, reso, spostamento, rettifica, consegna,
  restituzione). **Always change stock via `magazzino/operazioni.py`** (atomic, writes the
  log; consegna creates a `Dotazione`, ritiro closes it and can put it back in stock).
  Permissions: `magazzino.movimenta` (stock ops), `magazzino.gestisci_layout` (rooms/furniture);
  viewing needs only login
- `Prestito` — a loan: items out of a vano on a volunteer's name, optionally for a `Servizio`,
  `ScheduledTask` or `Incarico`, until `operazioni.rientra()` (partial returns; `persi` closes
  missing pieces as `Movimento` "perso"). Stock is removed at loan time; the row keeps taglia/
  matricola/scadenza to recreate it. `Articolo.da_restituire` makes "Prendi" default to loan.
  Taking items needs `add_prestito` (loan to yourself) or `movimenta` (consume); lending to
  someone else needs `presta_ad_altri`. The **Magazziniere** group (created by migration 0005)
  has movimenta + add/change_prestito + presta_ad_altri + manutieni. A loan is returned by its
  borrower or by anyone with movimenta / presta_ad_altri
- `Oggetto` — one physical item of an `Articolo` with `tracciato=True` (hedge trimmer,
  generator): own QR `token` (same 8-char namespace and `/M/<TOKEN>` route as `Vano` —
  `vano_qr` resolves both), `posto` (usual cell), `vano` (current cell; null = on loan or to be
  placed), `stato` pronto / da_sistemare / fuori_uso + `nota_stato`. Tracked articles have no
  `Giacenza`: `_aggiungi()` creates Oggetti instead; the admin action "Traccia singolarmente"
  (`operazioni.traccia_articolo`) converts existing stock. Ops: `presta_oggetto`,
  `riponi_oggetto` (closes the open loan, or moves; first cell becomes its `posto`), `segnala`,
  `registra_manutenzione` (perm `magazzino.manutieni`). `Articolo.manutenzione_dopo_uso` +
  `istruzioni_manutenzione`: every return marks the item da_sistemare. Taking an item that is not
  ready needs an explicit confirmation; fuori_uso items can't be lent

Side effects (e.g. sending/updating polls when a `Servizio` is created or changed) are
wired through Django **signals** — see `src/servizio/signals.py`.
When due, the availability poll is sent *during* the save (not `on_commit`) and a Telegram error
propagates: callers create a `Servizio` inside `transaction.atomic()` so a failed poll rolls
the servizio back (admin saves are already atomic).

## Telegram bot

Core logic lives in `src/tg_bot/bot.py`. `create_application()` registers all handlers.
Run with:

```bash
uv run src/manage.py runbot     # polling mode
```

**Commands:** `/start` (account linking via codice fiscale), `/help`,
`/entrata` (clock in — auto-links to active Servizio), `/uscita` (clock out),
`/agenda` (next 14 days), `/calendario` (personal iCal link; private chats only), `/login` (one-time web-login token),
`/dove <testo>` (warehouse search incl. items out on loan, buttons open the vano page — Mini App in private chats; texts in `magazzino/avvisi.py`).
Profile, hours and servizio creation live in the web app (chat menu button "App").

**Callback handlers:** poll answers → `VolontarioServizioMap`; clock-in/clock-out buttons; task-start and checklist-toggle (broadcasts updates to all
task volunteers).

**Scheduled jobs (job_queue):** delayed availability polls (`send_scheduled_polls`, every
minute, `Servizio.sondaggi_da_inviare()`), service reminders (~30 min before, with clock-in button),
close expired polls, scheduled-task reminders (48h before), clock-out reminders (at end
time), equipment reminders (day before, 8 PM), weekly summary (Monday 9 AM Rome),
warehouse alerts (`send_magazzino_alerts`, 8 AM Rome: Oggetti da sistemare / fuori uso,
expiring/expired giacenze and articoli
under `scorta_minima`, private message to linked users with `magazzino.movimenta` or `manutieni`; de-duplicated
via `Giacenza.avviso_scadenza*` and `Articolo.avviso_scorta_at`; also loans open longer than
`MAGAZZINO_PRESTITO_GIORNI`, once each), loan reminders (`send_prestiti_reminders`, every 5 min:
borrowers whose servizio ended or task is due/completed, once per loan),
AllertaLOM weather-alert checks (per-category polling; see `src/tg_bot/allertalom.py`).

**AllertaLOM weather alerts** (`src/tg_bot/allertalom.py`): the `check_allerte` job polls the
Regione Lombardia AllertaLOM portal (XML endpoint) for the configured comune and posts a
message to `TELEGRAM_ALLERTALOM_CHAT_ID` (default: the survey chat) when an alert appears, escalates, improves, or clears (giallo/
arancione/rosso). Polling categories and their intervals are set via `ALLERTALOM_MONITOR`;
last-notified levels are stored in `AllertaMeteoStato` to avoid duplicate messages.

## Web access

`/` is a public homepage (logo + "Accedi con Telegram"). Web login (`src/tg_bot/views.py`):
- **Log in with Telegram (OpenID Connect)**: `/login/` → `oauth.telegram.org` (authorization
  code + PKCE) → `/auth/telegram/callback/`. `tg_bot/oidc.py` reads the discovery document,
  exchanges the code and verifies the `id_token` against Telegram's JWKS (iss, aud = bot ID,
  exp, nonce); the `id` claim (Telegram user ID) is matched to `TelegramUser`. Unlinked
  accounts are told to `/start` the bot. Needs `TELEGRAM_OIDC_CLIENT_SECRET` from @BotFather
  and the redirect URL `{SITE_URL}/auth/telegram/callback/` registered there.
- One-time token link from `/login` in the bot (`/auth/login/<token>/`).
- Inside the Telegram Mini App, `initData` login (see below).
All land on the web app (or the `?next=` page given to `/login/`).
Routes: `/`, `/QR/<token>` (public badge page, also `/qr/`), `/M/<token>` (vano QR label → vano page, also `/m/`), `/admin/`, `/app/`, `/login/`, `/auth/telegram/callback/`, `/auth/login/<token>/`.

## Web app (`src/webapp/`)

Server-rendered Django templates, mobile-first, usable both in a browser and as a
**Telegram Mini App**. Pages: `/app/` (clock in/out — volunteers with an `Incarico` can pick it when clocking in —,
notification setup, personal hours), `/app/profilo/<sezione>/`
(the volunteer's own data, one page per section with a side menu that becomes a scrollable
tab bar on phones: `dati`, `dotazioni`, `formazione`, `servizi`, `ore`; see `profilo.py`, add a
section to `SEZIONI` + `_LOADERS` + a template in `templates/webapp/profilo/`),
`/app/profilo/ore/nuova/` and `/app/profilo/ore/<pk>/modifica/` (volunteers add a forgotten
presence — must be linked to a `Servizio`, or to one of their `Incarico` — or correct their own entries; rules in
`webapp/forms.py`: last 60 days only, no future times, max 24h, no overlaps, times must fall
near the chosen servizio), members of the `Coordinatore` group see the servizi with volunteers
still clocked in on `/app/` and can terminate one (`/app/servizi/<pk>/termina/`, confirmation
`<dialog>`): everyone is clocked out, the servizio ends now and each volunteer gets a Telegram
message; `/app/servizi/nuovo/` (staff users — `is_staff` — create a `Servizio` — name, type, start,
end, plus two pre-checked checkboxes, "Invia ora sondaggio" and "Chiudi sondaggio 12 ore prima
dell'inizio": unchecking one asks for `poll_send_date` / `poll_close_date`
(`_check_field.html`); the post_save signal or the bot job sends the poll;
linked from home and the profile's `servizi` section; form `ServizioForm`),
`/app/report/ore/` (hours report,
requires the `servizio.view_report_ore` permission; Chart.js charts, per-volunteer CSV via `?formato=csv`, every `Timbratura` of the period as Excel via `?formato=xlsx`).
- Auth: unauthenticated requests get `gate.html`. Inside Telegram it POSTs the signed
  `initData` to `/app/auth/telegram/` (validated in `telegram_auth.py`, HMAC with the bot
  token) and logs in the linked `Volontario.user`; in a browser it redirects to the homepage.
- Use the `webapp_view` decorator for new pages (login gate + iframe-embeddable for
  Telegram Web); add `permission_required(<perm>)` to restrict a page (shows the app's
  403 page). The hours report needs `servizio.view_report_ore` (custom permission on
  `Timbratura`, assigned to users or groups in the admin; superusers have it implicitly).
- Theme: CSS tokens in `static/webapp/app.css`; inside Telegram `app.js` adds `.tg` to
  `<html>` and the tokens follow the client's `--tg-theme-*` colors.
- Aggregations live in `reports.py` (hours computed in Python; a `Timbratura` counts in the
  month of its clock-in; open entries are excluded).
- **PWA**: installable (`/app/manifest.webmanifest`, service worker at `/app/sw.js` served
  with scope `/`). Web Push via `pywebpush` (`push.py`): `PushSubscription` stores each
  device; keys from `manage.py genvapid` → `VAPID_*` env vars (no keys = push disabled).
  A `Timbratura` post_save signal (`signals.py`) pushes the "in servizio" notification on
  clock-in (from any channel: app, bot, admin) and replaces it with a summary on clock-out.
  The bot's 30-min clock-in reminder and end-of-servizio clock-out reminder also go out
  as push. Notification buttons call `/app/push/azione/` with a signed token (no session).
  Push is unavailable inside Telegram's webview; on iOS only once added to the Home Screen.
- **iCal feed** (`ical.py`): `/app/calendario/<token>.ics`, no session — the token is the
  credential. Contains servizi answered Sì, servizi with an open poll and no answer
  (`TENTATIVE`, ❓), and assigned `ScheduledTask` deadlines; last 90 days onward. Link shown
  in the profile's `servizi` section (regenerate via `/app/calendario/rigenera/`).
- **Magazzino** (`src/magazzino/`, mounted at `/app/magazzino/`): index with search, expiring,
  under-minimum and "da collocare" lists; `locale/<pk>/` is the **3D view**
  (`static/magazzino/magazzino3d.js`, Three.js 0.170 ES modules from jsDelivr via import map,
  no build step; scene data from `locale/<pk>/dati.json`). Tapping a cell opens
  `vano/<token>/` in a side panel / bottom sheet: pages requested with the `X-Frammento` header
  render with `magazzino/_frammento.html` instead of the full base (`_render()` in `views.py`),
  and the panel intercepts links and form posts, so every action is a normal server-rendered
  Django form (`forms.py`) that also works standalone (QR scan, no WebGL). Selects marked
  `data-scegli-vano` get a "Scegli nel 3D" button. Users with `gestisci_layout` get an editor:
  add / drag (10 cm snap) / rotate / resize / delete mobili via JSON endpoints that re-run
  `Mobile.clean()`. `prestiti/` lists open loans (`?miei=1`), `prestiti/<pk>/rientro/`
  returns them; your open loans also show on `/app/` and in the profile's `dotazioni`. Inside
  Telegram a 📷 button (`scansiona.js`, `showScanQrPopup`) scans a label. `oggetto/<token>/`
  is the item page (one big contextual button: "Prendilo" / "Rimettilo in <posto>"), actions at
  `oggetto/<token>/<prendi|riponi|segnala|manutenzione>/`; `vano/<token>/metti/` puts the item
  with the posted code in that cell ("Metti qui": typed code, or continuous scanning in Telegram,
  JSON with `Accept: application/json`). `etichette/` also takes `?oggetti=` (needs movimenta).
  `etichette/?mobili=<pk,…>` is the A4 QR label sheet (also an admin action).
  Deep links: `locale/<pk>/#vano=<TOKEN>`, `?cerca=<testo>`.
- Clock-in/out logic shared with the app lives in `servizio/timbrature.py`. A clock-in made
  outside the bot (app button, notification action) also sends the volunteer a Telegram
  message with the "Registra uscita" button (`tg_bot/notify.py`, background thread).
- Mini Apps require HTTPS: the chat menu button is enabled only
  when `SITE_URL` is `https://…`, which also switches session/CSRF cookies to
  `SameSite=None; Secure` and sets `CSRF_TRUSTED_ORIGINS`.

## Environment variables

| Variable | Purpose |
|----------|---------|
| `TELEGRAM_BOT_TOKEN` | Bot token (required) |
| `TELEGRAM_SURVEY_CHAT_ID` | Group chat for polls/summaries (required) |
| `TELEGRAM_SURVEY_THREAD_ID` | Forum topic ID (optional) |
| `TELEGRAM_LOCKED_THREAD_IDS` | Comma-separated topic IDs kept closed |
| `TELEGRAM_NO_MESSAGE_THREAD_IDS` | Comma-separated topic IDs where only the bot may post |
| `TELEGRAM_OIDC_CLIENT_SECRET` | Client secret for "Log in with Telegram", from @BotFather (required for web login) |
| `TELEGRAM_OIDC_CLIENT_ID` | Optional; defaults to the bot's numeric ID (prefix of `TELEGRAM_BOT_TOKEN`) |
| `SITE_URL` | Base URL for login links and the Mini App (default `http://localhost:8000`); must be HTTPS for the Mini App |
| `ALLERTALOM_COMUNE_ISTAT` | ISTAT code of the comune to monitor (default `108055`) |
| `ALLERTALOM_MONITOR` | `cat:seconds` pairs, comma-separated (default `7:600,9:600,10:600,3:3600,8:3600`); empty disables the feature. Categories: 7=temporali, 9=idrogeologico, 10=idraulico, 8=vento forte, 2=neve, 3=incendi boschivi |
| `ALLERTALOM_HORIZON_HOURS` | Look-ahead window for an "active" alert (default `24`) |
| `ALLERTALOM_MIN_LEVEL` | Minimum level that triggers a notification (default `1`=giallo) |
| `TELEGRAM_ALLERTALOM_CHAT_ID` | Chat for weather alerts; empty (default) uses `TELEGRAM_SURVEY_CHAT_ID` |
| `ALLERTALOM_THREAD_ID` | Forum topic ID for weather alerts; empty (default) posts to the main "General" topic |
| `MAGAZZINO_PRESTITO_GIORNI` | Days after which an open loan is reported to the magazzinieri (default `14`) |
| `MAGAZZINO_PREAVVISO_SCADENZA_GIORNI` | Days before a giacenza's `scadenza` that it counts as expiring (default `30`) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` | Web Push keys, from `manage.py genvapid`; empty disables push. Never rotate (existing devices stop receiving) |
| `VAPID_SUBJECT` | Contact for push services (`mailto:` or `https:`) |
| `DEBUG` | `"True"` to enable Django debug |
| `DJANGO_SECRET_KEY` / `DJANGO_SECRET_KEY_FILE` | Django secret key, or a file holding it (production); dev falls back to an insecure key |
| `DATABASE_PATH` | SQLite file (default `src/db.sqlite3`) |
| `BEHIND_PROXY` | `"True"` behind a reverse proxy that sets `X-Forwarded-Proto` (enables `SECURE_PROXY_SSL_HEADER`) |
| `ALLOWED_HOSTS` | Comma-separated hosts (default `*`) |
| `STATIC_ROOT` / `MEDIA_ROOT` | File dirs |

See `.env.example`.

## NixOS deployment

`flake.nix` builds the app with **uv2nix** (Python deps straight from `uv.lock`; sdist-only
packages missing a declared build system need an entry in `buildSystemOverrides`). The
package ships the code, `collectstatic` output (built at build time) and two wrappers:
`gesti-pc-manage` (manage.py) and `gesti-pc-gunicorn`.

`nixosModules.default` (`nix/module.nix`) provides `services.gesti-pc`: user `gesti-pc`, state
in `/var/lib/gesti-pc` (DB, auto-generated `secret_key`), units `gesti-pc-setup` (secret key +
`migrate`), `gesti-pc-web` (gunicorn on 127.0.0.1:8000), `gesti-pc-bot` (`runbot`), and an
nginx virtual host (`/static/` served from the store). No TLS here: HTTPS is terminated
by an upstream proxy. nginx listens on port 80 only (opened by `nginx.openFirewall`) and
forwards the upstream `X-Forwarded-Proto` to Django (`BEHIND_PROXY`), so `SITE_URL`
defaults to `https://<hostName>`. The upstream proxy must send that header and the
`Host`. gunicorn's access log shows the real client IP and `proto=` (config file in the module). Non-secret env vars go in
`settings`, secrets (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_OIDC_CLIENT_SECRET`, `VAPID_PRIVATE_KEY`)
in `environmentFile`. On the server, `sudo gesti-pc-manage <cmd>` runs manage.py with the
service environment as the service user.

```nix
# flake.nix of the NixOS host
inputs.gesti-pc.url = "github:icovada/gesti-pc";
# nixosConfigurations.<host>.modules:
gesti-pc.nixosModules.default
{
  services.gesti-pc = {
    enable = true;
    hostName = "pc.example.org";
    environmentFile = "/run/secrets/gesti-pc.env";
    settings = { TELEGRAM_SURVEY_CHAT_ID = "-100..."; VAPID_PUBLIC_KEY = "..."; };
  };
}
```

VM test of the module (incl. firewall, from a second VM): `nix build .#checks.x86_64-linux.nixos`. After changing dependencies
(`uv add`), commit `uv.lock`: the flake only sees tracked files.

## Common commands

```bash
uv run src/manage.py migrate
uv run src/manage.py createsuperuser
uv run src/manage.py runbot          # start the Telegram bot
uv run src/manage.py runserver       # dev web server (admin)
uv run src/manage.py test            # Django tests
uv run ruff check src/ && uv run ruff format src/
uv run pylint src/gesti_pc src/volontario src/servizio src/tg_bot src/magazzino src/webapp
```

## Tests

Standard Django `TestCase` per app (`src/<app>/tests.py`). Coverage is sparse and growing.
