# Dashboard operations

Commands are for PowerShell in the `secure-token-rust` folder on the pilot laptop. They keep `.env.smoke`, the encrypted credentials and both volumes. Never use `down -v`, and do not bootstrap again.

Set this once in each window. Run `docker compose ls` first: if it lists more than one configuration file for `secure-token-smoke`, add each as `-f <file>` at the start of the list, or the containers will lose settings.

```powershell
$dc = @('--env-file', '..\.env.smoke', '-p', 'secure-token-smoke', '--profile', 'memory')
```

## Start and check

```powershell
docker compose @dc up -d --no-build
docker compose @dc ps
(Invoke-WebRequest http://127.0.0.1:8080/health/ready -UseBasicParsing).StatusCode   # 204
```

## Back up

The dump contains private notes and hashed keys. Keep it out of the repository.

```powershell
$stamp = Get-Date -Format yyyyMMdd-HHmmss
$backup = "$HOME\secure-token-backups\$stamp.dump"
New-Item -ItemType Directory -Force "$HOME\secure-token-backups" | Out-Null
docker compose @dc exec -T postgres sh -c 'pg_dump -U $POSTGRES_USER -d $POSTGRES_DB -Fc -f /tmp/st.dump'
docker compose @dc cp postgres:/tmp/st.dump $backup
docker compose @dc exec -T postgres sh -c 'pg_restore -l /tmp/st.dump > /dev/null && echo readable; rm /tmp/st.dump'
(Get-Item $backup).Length
```

Continue only if it prints `readable` and a size above zero.

## Update to the dashboard

1. From the monorepo root, commit your own changes, then run `git switch -c dashboard` and `git apply --check --ignore-whitespace <path>\dashboard.patch`. If it prints nothing, run it again without `--check`. If it reports a conflict, stop: the laptop has changes that the uploaded copy did not.
2. Keep the running images under a second name:

   ```powershell
   foreach ($s in 'api', 'worker') { docker tag (docker inspect -f '{{.Image}}' (docker compose @dc ps -q $s)) "secure-token-smoke-${s}:before-dashboard" }
   ```
3. Build. This does not touch the running containers: `docker compose @dc build api worker`
4. Stop writers, so the backup is complete: `docker compose @dc stop api worker`
5. Back up as above.
6. Start: `docker compose @dc up -d --no-build`. The API applies migrations 5 and 6 at startup. They only add tables, columns and indexes.
7. Check readiness, then open `http://127.0.0.1:8080/` and sign in with your own key.

To make invitation links and IDE settings use your Tailscale address, set `ST_PUBLIC_URL=https://<device>.<tailnet>.ts.net` in `.env.smoke` and repeat step 6. If you do not set it, open the dashboard through that address when you invite someone.

## Roll back

The previous API refuses to start on the upgraded database, so changing the image alone is not enough. Work saved after the backup is lost.

```powershell
docker compose @dc stop api worker
docker compose @dc cp $backup postgres:/tmp/st.dump
docker compose @dc exec -T postgres sh -c 'createdb -U $POSTGRES_USER st_restore && pg_restore -U $POSTGRES_USER --no-owner --exit-on-error -d st_restore /tmp/st.dump && echo restored'
```

Continue only if it prints `restored`. The upgraded database is kept under another name.

```powershell
docker compose @dc exec -T postgres sh -c 'echo ALTER DATABASE $POSTGRES_DB RENAME TO st_upgraded | psql -U $POSTGRES_USER -d template1 -v ON_ERROR_STOP=1 && echo ALTER DATABASE st_restore RENAME TO $POSTGRES_DB | psql -U $POSTGRES_USER -d template1 -v ON_ERROR_STOP=1'
foreach ($s in 'api', 'worker') { docker tag "secure-token-smoke-${s}:before-dashboard" "secure-token-smoke-$s" }
docker compose @dc up -d --no-build
```

If your Compose files set another image name, use that name in the last `docker tag`. To restore the same version instead, skip the `docker tag` line.

Records in Qdrant that were added after the backup are ignored, because a search returns only records that PostgreSQL knows.

## Clean machine

This creates a new, empty organization. It is not for the pilot.

1. Install Docker Desktop and Ollama. Pull a coding model and `nomic-embed-text`.
2. Copy `.env.example` to `.env`, set a new `POSTGRES_PASSWORD`, and add the memory settings from the [handbook](../handbook/operations.md).
3. `docker compose --env-file .env --profile memory up -d --build`
4. `docker compose --env-file .env exec api st-cli bootstrap --organization "Your organization"`. Save the key it prints once.
5. Sign in at `http://127.0.0.1:8080/`. Create a team, a project and a model, then fund wallets under Usage and wallet.

## When something is wrong

| What you see | Do this |
| --- | --- |
| Status 402 in the IDE | Usage and wallet, Limits. Enter the prompt and output size to see which limit refuses it |
| Status 429 | A minute or daily limit. The same page shows the reset time |
| Status 404 in the IDE | Keys and IDE setup, Connection check. It separates a wrong header from missing project access |
| Claims stay submitted | Services. The worker is silent if it has not reported for a minute |
| Memory finds nothing | Services shows the embedding model and vector size. Project records shows if anything is indexed at the current commit |
| API stops with a message about a modified migration | A migration file changed, often in its line endings. Restore the original file. Do not edit the database |
