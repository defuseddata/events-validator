# Event Validator Schema Repository

Event validation schemas for Events Validator. This guide is for people who edit them.

## Layout

```
schemas/
  repo.json            # parameter repository of the default workspace
  purchase.json        # default workspace: endpoint /eventsValidator
  demo-a/
    repo.json          # parameter repository of the workspace demo-a
    purchase.json      # workspace demo-a: endpoint /eventsValidator/demo-a
workspaces.json        # workspace list and names, used by the app only
access.json            # who can open what in the app
```

`workspaces.json` and `access.json` appear only when they are used.

- A workspace folder name uses lowercase letters, digits, `-` and `_`, starts with a letter or digit, and has at most 63 characters. Do not create `schemas/default/`: the default workspace is `schemas/` itself. The app also reserves `workspace` and `access`.
- Files in deeper folders (an archive, say) are never synced or read.
- The file name is the event name: `purchase.json` validates `purchase`. `repo` is reserved.

## How a change goes live

1. Create a branch. Use `<workspace>/<name>`, for example `demo-a/new-checkout-event` (`default/<name>` for the default workspace). If access control is on, members can save from the app only to such branches.
2. Edit the schemas, in the app or by hand.
3. Open a pull request to `main` here in GitHub. The app has no button for this.
4. Merge it. The sync copies the changed files to Google Cloud Storage, and the validator reads them from there.

Branches starting with `workspace/` or `access/` are requests made by the app. Review and merge them, or close them to cancel.

## The sync (`sync-to-gcs.yml`)

- Runs on `main` for changes in `schemas/`. It uploads changed files and removes schemas deleted from the repository. Other branches are never synced.
- The root `repo.json` is never removed from the bucket. A workspace's `repo.json` is removed only with the whole workspace.
- A manual run works on `main` only and uploads every schema again. With **Force sync all files**, it also removes parameter repositories left by deleted workspaces.

## Checks on pull requests

| Check | Fails when |
| --- | --- |
| **Validate Schemas** | A JSON file does not parse, or, on a pull request, a workspace folder name is not allowed or `workspaces.json` is broken (on `main` these two are warnings). It only warns about a missing `event_name` and about files in deeper folders. |
| **Check access lists** | `access.json` is invalid. On a direct commit to `main` it only warns, and the schema sync goes on. |

The checks run when a pull request changes `schemas/`, `workspaces.json`, `access.json`, `.github/` or `README.md`.

With branch protection from the installer, both checks are required. If only **Validate Schemas** is required (an older installation), add **Check access lists**, so that a broken access list cannot be merged.

## `workspaces.json` and `access.json`

Manage them from the app's **Workspaces** page, which opens a pull request. Edit them by hand only through a pull request. A broken `workspaces.json` hides the workspaces from the app. With access control on, a broken `access.json` locks out everyone except the operator's emergency admins.

`access.json` holds email addresses, and they stay in the Git history.

## Undo

Use the Git history: revert the change and merge. As a second safety net, the bucket keeps old versions of overwritten and deleted files for 30 days by default. If you restore a file in the bucket, fix it here too, or the next sync replaces it.

## CODEOWNERS (optional)

To require approval, add `.github/CODEOWNERS` and turn on **Require review from Code Owners** for `main`. A private repository needs a paid GitHub plan for this. If Terraform manages the protection rule, a full apply of the backend turns that setting off again. Use your own organisation and teams:

```
# the last matching line wins
*                      @example-org/validator-admins
/schemas/demo-a/       @example-org/team-demo-a @example-org/validator-admins
/access.json           @example-org/validator-admins
/workspaces.json       @example-org/validator-admins
/.github/              @example-org/validator-admins
```

## Schema Format

Each schema file defines the expected structure for an event:

```json
{
  "event_name": {
    "type": "string",
    "value": "purchase"
  },
  "version": {
    "type": "number",
    "value": 1
  },
  "currency": {
    "type": "string",
    "description": "Currency code in ISO 4217 format"
  },
  "value": {
    "type": "number",
    "description": "Total transaction value"
  },
  "items": {
    "type": "array",
    "description": "Product items",
    "nestedSchema": {
      "item_id": {"type": "string"},
      "item_name": {"type": "string"},
      "price": {"type": "number"},
      "quantity": {"type": "number"}
    }
  }
}
```

### Field Types

| Type | Description |
|------|-------------|
| `string` | Text values |
| `number` | Numeric values (integers or decimals) |
| `boolean` | True/false values |
| `array` | Lists with `nestedSchema` for item structure |

### Field Properties

| Property | Required | Description |
|----------|----------|-------------|
| `type` | Yes | The data type |
| `value` | No | Fixed expected value (omit for type-only validation) |
| `value_contains` | No | Substring the value must contain (alternative to `value`) |
| `value_contains_case_sensitive` | No | Set to `false` to ignore case for `value_contains` (default: `true`) |
| `regex` | No | Pattern for validation (alternative to `value`/`value_contains`; the UI doesn't combine them) |
| `description` | No | Documentation |
| `nestedSchema` | For arrays | Schema for array items |

Example:

```json
{
  "event_name":    { "type": "string", "value": "page_view" },
  "page_title":    { "type": "string" },
  "page_location": { "type": "string", "value_contains": "/checkout", "value_contains_case_sensitive": false },
  "user_id":       { "type": "string", "regex": "^user_\\d+$" }
}
```
Above: `event_name` must equal `page_view` (Exact); `page_title` is type-only; `page_location` must contain `/checkout`, ignoring case (Contains); `user_id` must match the regex (in the JSON file the backslash is escaped, `\\d`; in the UI regexes are set in Params Repo).

## Parameter Repository (repo.json)

`repo.json` holds the reusable parameters of one workspace: types, descriptions and categories. `usedInSchemas` lists the schemas where a parameter is a top-level field.

```json
{
  "currency": {
    "type": "string",
    "description": "Currency in ISO 4217 format",
    "category": "GA4 Recommended",
    "usedInSchemas": ["purchase", "add_to_cart", "checkout"]
  }
}
```

## Secrets used by the sync

Terraform sets them: `GCS_BUCKET_NAME`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`. The sync signs in with Workload Identity Federation, so no JSON keys are stored.
