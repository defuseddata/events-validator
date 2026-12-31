# Upgrading

Notes for people who already run Events Validator. This file grows with each release; the sections
below cover what is settled so far.

## How to upgrade: `upgrade.sh`

```bash
./upgrade.sh                                   # checks and shows the plans, changes nothing
./upgrade.sh --apply --admin=admin@example.com # backs up, then applies after confirmation
./upgrade.sh --apply --skip-ui                 # backend only, the UI stays as it is
./upgrade.sh --apply --enable-access-control   # also turns access control on (see below)
```

It updates the backend (log table before the function, targeted resources only), opens a pull request
with the new workflows in GitHub mode (merge it, or workspace folders are not synced), and then, if
there is a UI, updates it as step 8. Merging does not upload the workspace folders already in the
repository: after it, run `gh workflow run "Sync Schemas to GCS" -R <owner>/<repository> -f force_sync=true`
once.

- **The UI image is built with Cloud Build**, tagged `ui-multi-tenant-<commit>`, and
  `streamlit_image_tag` in `terraform_ui/terraform.tfvars` is changed to that tag. It is built right
  after the confirmations, before anything else changes; an image that already exists is not built
  again. The checkout must be a git checkout without uncommitted changes, the Cloud Build API must be
  enabled and your gcloud account must be allowed to run builds.
- **`access.json` is created once**, only when it is missing, with the first admin from `--admin` or
  the prompt. An existing file is never changed, even if it is broken. With `--apply`, a missing file
  and no admin stops the run.
- The UI has a **second confirmation**. After it, the UI settings are written to
  `terraform_ui/terraform.tfvars` and the full `terraform_ui` plan shown before is applied.
- **Access control is not turned on** unless you pass `--enable-access-control`; without it a missing
  setting is added as `access_control = "off"`.
- **The old gateway configuration and old function archives are deleted** after the final check, with
  a second saved plan that may hold nothing else. Before this release the gateway configuration held
  the API key in plain text, so the old one should not stay. They are deleted only when the gateway
  serves the new configuration and its last change is 15 minutes old: the script waits for the rest
  of that time. Your gcloud account needs `apigateway.gateways.get` (for example the ApiGateway
  Viewer role). If they cannot be deleted, the script says so at the end and exits with an error.
  The rest of the upgrade is already done.

**If the UI cannot be upgraded, nothing is upgraded.** All UI checks run before the first change, and
the script stops with the reason. Run it from the directory the UI was installed from (the one with
`terraform_ui/terraform.tfstate` and `terraform.tfvars`), or use `--skip-ui` to upgrade the backend
only and do the UI later with a run without that flag. An installation without a UI needs no flag.

Note that `./install.sh --reinstall` is not an upgrade: it rewrites the `terraform.tfvars` files.

## Require the access list check

New installations with `enable_branch_protection = true` require both **Validate Schemas** and
**Check access lists** on `main`. `upgrade.sh` does not touch branch protection, so add the second
one by hand: first merge the workflow pull request, then in the schema repository open Settings,
Branches, edit the rule for `main` and add **Check access lists** under the required status checks.

The same pull request updates the repository's `README.md` when its first line is still the shipped
title. It overwrites the whole file, so check the diff for text of your own before merging.

## The schema bucket keeps old versions

The upgrade turns on object versioning for the schema bucket: overwritten and deleted files
(schemas, `repo.json`, access lists) are kept for 30 days (Terraform variable
`schema_version_retention_days`), and the live version is never removed by that rule. To restore a
file, list its versions with `gcloud storage ls --all-versions gs://BUCKET/path` and copy the one you
want over it: `gcloud storage cp "gs://BUCKET/path#GENERATION" gs://BUCKET/path`. In GitHub mode the
repository history is the main undo and the bucket versions are a second net: fix the file in the
repository too, or the next sync replaces what you restored.

## Turning on access control

Read "Access Control" in the README first. Then:

1. Upgrade (this builds and deploys the new UI), with `access_control = "off"`.
2. Make sure `access.json` exists and fill in members on the Workspaces page (merge the pull requests).
3. Confirm that the IAP audience the app expects (`IAP_AUDIENCE`, set by Terraform) is the one IAP
   really sends for your setup (direct IAP or load balancer). If it is wrong, **nobody** gets in,
   break-glass admins included. A way to check while access control is still off: save something on a
   test branch and look at the commit; its `Changed-by:` line must show your address, not
   `unknown (access control off)`. (GCS mode: the `changed-by` metadata of a saved object.)
4. Run `./upgrade.sh --apply --enable-access-control --admin=<email>` and sign in. It needs an
   `access.json` with at least one admin (or creates it from `--admin`) and `break_glass_admins`
   (set from `--admin` when missing; list that person in `authorized_users` too). By hand instead:
   set both in `terraform_ui/terraform.tfvars` and run `terraform apply` there. To go back, set
   `"off"` and apply again. With the Classic Load Balancer (`use_classic_load_balancer = true`) the
   flag refuses: access control has been tested with direct IAP only, so turn it on by hand there,
   after step 3 shows that the app recognises you.

New installations have access control on by default (`install.sh` asks).

## Reserved workspace ids and branch prefixes

`workspace` and `access` cannot be used for new workspaces, and branches starting with `workspace/` or
`access/` are reserved for admin requests. With access control enforced, members can save only to
`<workspace>/...` branches, so older branches without that prefix are for admins only.

## Sample schemas are loaded once and never updated

The sample GA4 schemas and their `repo.json` are a starting point, not managed content. They are
loaded when a new installation is created, and only into a schema repository or bucket that has no
schemas at all (in the default workspace or in any other workspace).

- **Existing installations are never given newer sample schemas.** After the first install your
  schemas belong to you; no upgrade step touches them.
- **`./install.sh --reinstall` does not overwrite schemas.** It regenerates the configuration and runs
  Terraform; if the repository or bucket already holds schemas, nothing is loaded.
- **Terraform no longer manages them.** Earlier versions kept the samples as Terraform resources,
  so a full `terraform apply` (or a lost Terraform state) could overwrite edited schemas. The
  configuration now contains `removed` blocks with `destroy = false`: an existing state forgets
  the samples and leaves the files in your repository and bucket untouched.
- **If you deploy without the wizard** (manual `terraform apply`), the samples are not loaded for
  you. Load them yourself, once, with `./seed-samples.sh`: see "Sample schemas" in the manual
  deployment section of the README. The script refuses to do anything when schemas already exist.

## Terraform 1.7 or newer

The `removed` blocks need Terraform 1.7+. `install.sh` checks the version before it writes
anything. If you run Terraform yourself with an older version, it stops with a syntax error in
`storage.tf` / `github_sync.tf`.

## Event names must be strings

The event name (the field set by `EVENT_NAME_ATTRIBUTE`, `event_name` by default) is now part of
the schema's object name inside a workspace folder, so it is checked before any schema is read: it
must be a non-empty string of at most 200 characters, without `/`, `\`, control characters or a
leading `.`. **A number or `true` is rejected with `400 Invalid event name`**, where earlier
versions turned it into text (`123` looked up `123.json`); `0`, `false` and an empty string count
as a missing event name (`400 Missing eventNameAttribute ...`). Senders that put a number there must
send it as a string (`"123"`).

## Requests to an unknown path are refused

The validator answers `POST /eventsValidator` (default workspace) and
`POST /eventsValidator/<workspace>`. Any other path now gets `400 Unknown path` instead of being
served by the default workspace. Through the API Gateway nothing changes. It matters only if
something calls the function's own URL directly (with an IAM identity) on a different path.

## Schemas in nested folders are flagged

Only `schemas/*.json` (default workspace) and `schemas/<workspace>/*.json` are synced; files in
deeper folders never were. They may stay there (an archive folder, for example), but the updated
sync workflow (`./update-workflows.sh`) now shows a warning for each of them, so nobody expects
them to reach the validator. The check does not fail and the sync of the other files runs.

## Reserved event name `repo`

`repo.json` is the parameter registry, not a schema. The UI no longer saves a schema named `repo`
(it would have overwritten the registry), and the validator answers `400 Invalid event name` for an
event called `repo` instead of reading the registry as its schema. The UI also refuses new names the
validator cannot use (`/`, `\`, control characters, a leading `.`, more than 200 characters), and
names with spaces at either end: the validator accepts those (`"purchase "` looks up
`purchase .json`), but they are almost always a typing mistake, so spaces typed at either end of a
new name are dropped. Schemas that already exist under such a name can still be edited and synced;
fix the senders and rename them when convenient.
