# Delivery photo release: dev testing and production handoff

Use this guide when testing the delivery photo changes or promoting them from
`dev` to `main`. Read it alongside [deployment setup](deployment.md) and the
deployment instructions for any other changes included in the merge.

## What changed and what is confirmed

The release preserves JPEG compression in PDFs, retains confirmed photo uploads
before rebuilding the document bundle, and recovers saved uploads after some
network/5xx errors without automatically uploading the photos again. Inflow
Proof of Delivery URL updates now run through a durable scheduler retry queue
instead of extending the delivery HTTP request. Run completion retries Inflow
confirmation reads; it still requires the normal fulfillment checks.

As of **December 2, 2026**:

- Dev's checkout was `dev` at `056ab37d` during the runtime change.
- Dev's web command was changed to `gthread`, 32 threads, one worker, timeout 120.
- Logs showed `Using worker: gthread`; after a normal reload, both the console
  and browser health checks reported a healthy app and database (HTTP 200).
- Team acceptance testing and the dev scheduler task were **not yet verified**.
- Production's startup command and scheduler restart for this release were
  **not yet verified or performed in this handoff**.

These are historical observations, not proof of today's server settings. Verify
the deployed commits and runtime configuration again at release time. The
November 30 emergency run closure was already completed and reconciled; do not
rerun `backend/scripts/recover_morning_run_20261130.py` during this deployment.

## Before approving the dev-to-main merge

Record the tested commit, test orders, results, deployment owner, and recovery
contact in the pull request. Use approved test orders and integration targets:
the dev URL alone does not establish that Inflow, SharePoint, notifications, or
printers are sandboxed. Check the configured targets privately without copying
credentials or private environment files into the PR or an AI chat.

- [ ] Sign in and confirm Delivery loads and ordinary API reads work.
- [ ] Submit representative delivery photos, including large phone photos;
      confirm the saved proof and generated PDF contain the right photos.
- [ ] If testing an interrupted upload, check the saved order/proof before
      manually resubmitting; confirm recovery does not duplicate evidence.
- [ ] Complete a test delivery/run and confirm the expected local state,
      fulfillment state in Inflow, and runner/vehicle accountability.
- [ ] Confirm live updates in another signed-in browser and that HTTP reads
      still work when a socket connection drops.
- [ ] Confirm a running dev scheduler processes the pending Inflow proof link;
      verify the link opens the correct document. A healthy web app alone does
      not test this feature.
- [ ] Report unresolved errors with time/timezone, test order, action, HTTP
      status, and relevant log excerpts. Do not approve based only on `/health`.

The photo changes themselves introduce no new database migration or dependency.
The **full merge may include other migrations or dependencies**. Review those
changes separately. The current deployment script runs migrations and builds
the frontend, but does not install backend requirements automatically; ensure
required packages are available in the target virtualenv as part of the release
plan. A web-command rollback does not undo code, migrations, or data changes.

## Production startup change

GitHub Actions deploys pushes to `dev` and `main` to their respective checkouts
and reloads the target web app. It **does not change the Web startup command or
restart the Always-on scheduler**. Merging and deploying code alone therefore
does not complete this release's runtime changes.

Coordinate a brief production interruption and keep a deployment owner available
for verification and recovery. Tell operators when the interruption starts and
when the app is verified online; ask them to report further errors.

1. Follow the normal reviewed `dev` -> `main` merge/push process and wait for
   the corresponding GitHub Actions **deploy-prod** job to succeed.
   Confirm the job name in the current workflow if it has changed.
2. In a PythonAnywhere Bash console, verify the deployed production commit:

   ```bash
   cd /home/techhub/techhub-dns/backend
   git branch --show-current
   git log -1 --oneline
   ```

   Expect `main` and the approved deployment commit.

3. Save the current production configuration to a new backup filename; keep
   earlier backups if this example filename already exists:

   ```bash
   set -o pipefail
   pa website get --domain techhub.pythonanywhere.com | tee ~/techhub-website-before-photo-release.txt
   ```

   Confirm the command succeeds and displays the **production** domain and its
   exact current command. Prepare and save the restore command from that value
   before deleting anything (see rollback below). If the command already matches
   the target below, skip deletion/recreation and proceed with verification.

4. Check dependencies, then check that the current application imports with
   the proposed settings. The second command loads application configuration
   and may make normal startup database reads; it does not start another server:

   ```bash
   /home/techhub/techhub-dns/backend/.venv/bin/python -B -c "from importlib.metadata import version; import gunicorn.workers.gthread; import simple_websocket; print('Gunicorn:', version('gunicorn')); print('simple-websocket:', version('simple-websocket')); print('Threaded worker imports OK')"
   ```

   ```bash
   /home/techhub/techhub-dns/backend/.venv/bin/gunicorn --check-config --worker-class gthread --threads 32 -w 1 --timeout 120 --chdir /home/techhub/techhub-dns/backend --bind 127.0.0.1:0 app.main:app
   echo "Configuration check exit code: $?"
   ```

   Continue only if dependency imports succeed and the configuration check
   returns `0`. Resolve failures while the existing hosting entry remains intact.

5. PythonAnywhere's experimental Web page displays a read-only command. Its
   [documented API procedure](https://help.pythonanywhere.com/pages/ASGIAPI#disabling-and-enabling)
   requires deleting and recreating the **website hosting entry** to change it.
   Execute the following commands individually; create only after delete succeeds:

   ```bash
   pa website delete --domain techhub.pythonanywhere.com
   ```

   ```bash
   pa website create --domain techhub.pythonanywhere.com --command '/home/techhub/techhub-dns/backend/.venv/bin/gunicorn --worker-class gthread --threads 32 -w 1 --timeout 120 --chdir /home/techhub/techhub-dns/backend --bind unix:${DOMAIN_SOCKET} app.main:app'
   ```

   Keep the single quotes: `${DOMAIN_SOCKET}` must remain literal until the host
   starts the server. The project files, virtualenv, and database are not targets
   of this operation. Keep one worker unless a shared Socket.IO broker is added;
   extra workers require separate capacity and real-time compatibility review.

6. Verify the new entry, both logs, and health:

   ```bash
   pa website get --domain techhub.pythonanywhere.com
   tail -n 80 /var/log/techhub.pythonanywhere.com.error.log
   tail -n 80 /var/log/techhub.pythonanywhere.com.server.log
   curl -sS --max-time 20 -w '\nHTTP %{http_code}\n' https://techhub.pythonanywhere.com/health
   ```

   Expect the exact target command, a fresh `Using worker: gthread`/worker boot,
   and HTTP 200 with `status: healthy` and `database: ok`. Also verify in a browser.
   PythonAnywhere's creation success message is not an application health check.

7. Once the web app is healthy, restart the **existing production scheduler**
   as described below, then verify sign-in, Delivery, live updates, and the
   proof-link queue with an approved production verification order. Preserve
   normal fulfillment and QA checks; do not complete real orders just to test.
8. Record deployed SHA, verified startup command, scheduler restart and queue
   result, health response, functional results, and any follow-up in the PR.

## Scheduler verification is required

In PythonAnywhere **Tasks -> Always-on tasks**, identify the existing task by its
full checkout path and environment, not only by its label. Production's runner
should use the equivalent of:

```bash
cd /home/techhub/techhub-dns/backend && /home/techhub/techhub-dns/backend/.venv/bin/python run_scheduler.py
```

Preserve any existing environment setup in the task command. Use the Tasks UI's
restart control and inspect that task's log. Expect `Background scheduler runner
started` and the registered job `Retry pending Inflow Proof of Delivery updates`.
Verify `SCHEDULER_ENABLED=true` privately and keep exactly one scheduler process
per environment. The web app's `scheduler_enabled=True` log does not establish
that the separate process is running. If the task is missing, configure it with
the deployment owner and confirm integration targets before starting it; starting
this runner can also trigger polling, webhook reconciliation, and other jobs.

For dev, use the `techhub-dns-dev` checkout and its own environment. The hourly
`run_sync_once.py` task only syncs orders: it **does not process the proof-link
queue** and cannot substitute for this acceptance test.

The `delivery_proof_sync` job checks every 60 seconds, attempts up to five jobs
per pass, and retries integration failures with backoff up to 300 seconds. Queue
rows use `__delivery_pod_sync:` keys in the existing `system_settings` table.
`proof_of_delivery_pending` can legitimately be true while an update is waiting.
Successful updates produce the order audit action `inflow_pod_updated`; failures
retain the job and log `Inflow proof update pending`. These jobs update document
links, not fulfillment. Investigate jobs that keep retrying; do not delete queue
rows to make the screen look complete.

## Startup troubleshooting and rollback

During the December 2 dev change, the initial health request timed out. A normal
reload followed by fresh logs and health checks confirmed `gthread` and HTTP 200.
This is a tested recovery step, not a guarantee that every timeout has that cause.

If startup is delayed, reload the current entry once, allow about 30 seconds,
then repeat the logs and health checks in step 6:

```bash
pa website reload --domain techhub.pythonanywhere.com
```

`HTTP 000` means curl received no HTTP response, not an API status. Compare a
browser request and inspect both logs with timestamps. Old shutdown tracebacks
may remain in the error log: dev showed a missing socket while the old process
handled `term`. Check fresh worker startup and health instead of assuming such
a traceback either proves a new crash or is always harmless.

If creation fails or the app remains unavailable after the normal reload, use
the exact original command captured in step 3. Prepare this template with the
real saved command **before** the cutover; never execute the placeholder:

```bash
pa website create --domain techhub.pythonanywhere.com --command 'REPLACE WITH THE EXACT SAVED ORIGINAL COMMAND'
```

If the replacement hosting entry exists, delete that production entry first,
then run the prepared restore command. If creation failed and no entry exists,
run only the restore command. Verify logs, health, and sign-in again. This restores
the web command only; code, schema, and operational data need the release's
separate recovery plan. Avoid repeated recreation attempts without reviewing
the failure and preserve the backup and relevant logs for the recovery contact.

## Prompt for the next AI assistant

> Read AGENTS.md, docs/setup/delivery-proof-production-handoff.md, and
> docs/setup/deployment.md. Help us verify dev acceptance results and prepare
> the dev-to-main production release, including all other changes in the merge.
> Verify current PythonAnywhere configuration instead of assuming historical
> observations are current. Prepare the exact startup change and rollback from
> the captured production command, scheduler restart, and verification steps.
> Tell us which manual runtime steps GitHub Actions does not perform. We will
> provide server output and carry out the authorized server operations.
