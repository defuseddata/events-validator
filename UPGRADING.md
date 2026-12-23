# Upgrading

Notes for people who already run Events Validator. This file grows with each release; the sections
below cover what is settled so far.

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
leading `.`. **A number or boolean is rejected with `400 Invalid event name`**, where earlier
versions turned it into text (`123` looked up `123.json`). Senders that put a number there must
send it as a string (`"123"`).
