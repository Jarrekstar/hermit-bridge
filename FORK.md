# Jarrekstar/hermit-bridge fork

Personal fork of [ellingtonsp/hermit-bridge](https://github.com/ellingtonsp/hermit-bridge) (`MIT`), porting all 21 custom proactive intelligence modules from [Jarrekstar/redde](https://github.com/Jarrekstar/redde) natively into Hermit—so everything runs on your **Linux** Hermes host while you keep using the **stock signed Hermit app** (APNs push via `hermit-relay.vercel.app` works with zero Xcode builds).

## What's included (in priority order)

1. **Location-based parcel pickups & errands** (`places.py`, `parcels.py`, `parcellayouts.py`, `parcelrepair.py` + `assets/mini-apps/home-hub/` + `parcel-pickup` / `arrival-errands` Card Designs):
   - Reads Gmail courier emails via Hermit's `gog` CLI (AlzaBox, FOXPOST A-BOX/Z-BOX, GLS, Packeta, DPD, MPL, forwarded mails) with validated layout self-repair.
   - Multi-source location fusion (Home Assistant `person.*`, Life360, TeslaMate GPS, plus Hermit's `device-data.json` hints) with verified dwell/arrival detection.
   - Interactive **Home Hub** Mini App (Parcels tab with large Opening Code copy button, distance badge, and one-tap **Mark Collected**; Place-Pinned Errands tab) + live Pinned Chat Status Bar (`📦 AlzaBox 482910 · 🚗 82% · 🏠 OK`).
2. **Background thinking, discovery & idea gating** (`gate.py`, `judge.py`, `redact.py`, `trace.py`, `mind.py`, `briefings.py`, `receipts.py`):
   - Grounds Hermit's **Tidings** and **Overview** runs with live sensed home/car/people/parcel/town/health context (`tidings_material()` + `overview_material()`).
   - Screens discovered Tidings & Live Signals cards through `gate.py` (daily budget, 72h repeat dedup, learning lean, standing wishes) + `judge.py` (with PII redaction `redact.py`). Gated cards are never dropped—they go quietly to **Held Back** in the Home Hub Mini App.
   - Thumbs up/down & Done taps in Tidings feed `gate.py`'s learning loop automatically.
   - Push delivery outcomes are logged to `receipts.py`.
3. **Home, Car, Rules, Household, People & Watch Health** (`home.py`, `car.py`, `rules.py`, `household.py`, `people.py`, `watchrules.py`, `recipes.py`, `watchhealth.py`, `status.py`):
   - Home Assistant sensing + 22 deterministic rules (`rules_default.json`) with auto-clearing Tidings cards.
   - TeslaMate MQTT connector (`car.py`), 14-day HA household routine learner (`household.py`), shared people & contact-cadence tracker (`people.py`), and watch `FACTS:` verification / token caps / failure-streak alerts.
4. **Linux Host Compatibility:**
   - Automatic Pillow (`PIL.Image`) fallback for Tidings photo resizing (`keep_photo`) and push avatar resizing (`small_avatar`) when macOS `sips` is absent.

## Install on your Linux Hermes host

```bash
hermes plugins install Jarrekstar/hermit-bridge --enable
hermes hermit setup
```

- **State isolation:** Custom state lives in `~/.hermes/app-bridge/redde-push/` so you can run `hermit-bridge` side-by-side with `redde-push` safely during migration.
- **One-shot migration from Redde** (non-destructive copy):
  ```bash
  python3 -m bridge.custom.migrate_redde
  ```
- **Home Hub Mini App:** Auto-installed into `~/.hermes/hermit/apps/home-hub/` and symlinked into every named profile under `~/.hermes/profiles/*/hermit/apps/home-hub/` on bridge start. Open **Home Hub** in Hermit once and tap **Allow server** to enable the local API, parcel drift monitor, alert snooze, household routine controls, and pinned Status Bar.
- **Linux optional dependency:** `pip install pillow` (in Hermes's Python env) enables Tidings photos & push avatars without macOS `sips`.

### Optional: managed bridge on a private IPv4 LAN

For an already-supervised bridge (for example, in Docker), put a LAN-only HTTP reverse proxy in front of it. Route `/app/` to the bridge on port `8650`, stripping the `/app` prefix; route `/health` and `/v1/` to the default Hermes API on port `8642`. Preserve auth and streaming. Bind just to the LAN interface and limit clients to the trusted subnet; HTTP sends credentials unencrypted. Do not forward this listener from the WAN.

```bash
hermes hermit setup --managed-service --allow-lan-http --url http://192.168.1.10:8650 --check
hermes hermit setup --managed-service --allow-lan-http --url http://192.168.1.10:8650 --yes
```

This path checks the existing bridge, requires an existing default API key and no other profile keys, and does not install services, modify profiles, or restart the gateway. Use a Hermit build that shows **Allow HTTP for this server**. Host proxy and service files are deployment-specific and are not installed by the plugin. For an existing pairing, an operator can provide `HERMIT_ALLOWED_PROFILES` (comma-separated profile names) in the bridge service environment; the default profile is always included. `HERMIT_DEFAULT_ONLY=1` overrides that list. Each additional bot needs its own working Hermes API configuration.

### Tidings helper credentials

Tidings creates its helper under the bridge's selected `HERMES_HOME`. It initializes the helper with the default model and provider without cloning the owner's credentials, skills, or connectors. If the provider requires a profile-local key, provision only that model provider credential for `tidings` through your deployment's secret-management flow. Gmail authorization is separate: configure the bridge's `gog` store with the Gmail read-only scope for live mail notices, then turn on **Notice as it happens** and **Watching → Mail**. Do not copy the default profile's `.env` into the helper.

## Where the fork touches upstream files

All custom logic lives in `bridge/custom/` and `assets/`. Upstream edits are marked `# fork:`:

| File | Touchpoint |
|---|---|
| `bridge/hermes_app_bridge.py` | `_fork_custom()` helper; `close_tiding` & `rate_tiding` feedback; `tidings_material` & `overview_material` context; `run_tidings` & `run_signals` gate screening; `keep_photo` & `small_avatar` Linux Pillow fallback; `push` delivery receipts; `__main__` calls `custom.start()` |
| `__init__.py` | `on_pre_llm_call` calls `custom.on_turn()` (app & routine turns); `on_post_llm_call` calls `custom.on_reply()` (`watchrules` + `watchhealth`); `register(ctx)` registers custom tools (`redde_why`, `redde_wish`, `redde_errand`, `redde_person`, `hermit_parcel_collect`, `hermit_home_status`, `hermit_fork_cmd`) plus `llm_request` token caps and `post_tool_call` save receipts |

## Syncing with upstream, testing & judge evals

```bash
git fetch upstream && git merge upstream/main
python3 -m unittest discover -s tests -v
python3 scripts/fork-eval.py --min 0.8   # run rubric judge against your auxiliary model
```
