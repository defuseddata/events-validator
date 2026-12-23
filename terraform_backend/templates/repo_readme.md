# Event Validator Schema Repository

This repository contains event validation schemas for the Events Validator platform.

## Quick Start
Since this repository is managed via Terraform, all CI/CD workflows and secrets are pre-configured.

### Structure

```
schemas/
  ├── repo.json          # Parameter repository (master definitions)
  ├── purchase.json      # Schema for purchase events
  ├── add_to_cart.json   # Schema for add_to_cart events
  └── ...                # Other event schemas
```

## How It Works

1. **Schemas are the source of truth**: All event schemas live in this repository
2. **GitHub Actions sync to GCS**: When schemas are pushed to `main`, they're automatically synced to Google Cloud Storage
3. **UI reads from this repo**: The Events Validator UI reads schemas directly from this repository
4. **Validator function reads from GCS**: The Cloud Function validator reads from GCS for low-latency validation

## Branch Strategy

| Branch | Purpose | In GCS |
|--------|---------|--------|
| `main` | Production schemas | Bucket root, read by the validator |
| any other branch | Work in progress | Not synced; it reaches GCS only after a merged pull request |

## Authentication (Workload Identity Federation)
This repository is configured to use **Keyless Authentication** (Workload Identity Federation) for security.

> **Note**: If you deployed using Terraform, all necessary secrets and Workload Identity pools have been configured automatically.

Required Secrets (User-Managed or Terraform-Managed):
- `GCS_BUCKET_NAME`: Target GCS bucket.
- `GCP_WORKLOAD_IDENTITY_PROVIDER`: Full path to the WIF Provider.
- `GCP_SERVICE_ACCOUNT`: Service Account email used for impersonation.

**Legacy Authentication (JSON Keys)** is disabled by default for security reasons.

## UI Configuration

In the Events Validator UI environment:

```bash
GITHUB_TOKEN=ghp_xxxxx              # Personal access token or GitHub App token
SCHEMA_REPO_OWNER=your-org          # GitHub org or username
SCHEMA_REPO_NAME=event-schemas      # This repository name
SCHEMA_REPO_PATH=schemas            # Path to schemas folder
SCHEMA_REPO_DEFAULT_BRANCH=main     # Default branch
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

The `repo.json` file is a centralized parameter repository that:
- Defines reusable parameters with their types, descriptions, and categories
- Tracks which schemas use each parameter (`usedInSchemas` lists schemas where the parameter is a top-level field)
- Enables bulk updates across all schemas using a parameter

Example:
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

## Workflows

### Main Sync Workflow (`sync-to-gcs.yml`)

- Syncs to GCS only on push to `main`; the validator reads the bucket root
- On pull requests to `main` it validates JSON syntax and comments with the changed schemas (no sync)
- Detects changed files (incremental sync) and removes schemas deleted from the repo. The root `repo.json` is never deleted; a workspace's `schemas/<ws>/repo.json` is removed from the bucket only together with the whole workspace (no `schemas/<ws>/*.json` left in the repo and nothing else under `<ws>/` in the bucket)
- A manual run (`workflow_dispatch`) syncs only from `main` and always re-uploads every schema (there is no previous commit to diff against), with or without `force_sync`; it does not remove schemas deleted from the repo. With `force_sync` it also removes registries (`<ws>/repo.json`) left in the bucket by workspaces that no longer exist in the repo

## Local Development

To test schemas locally:

```bash
# Validate JSON syntax
for f in schemas/*.json; do python3 -c "import json; json.load(open('$f'))"; done
```

## Contributing

1. Create a feature branch: `git checkout -b feature/new-event-schema`
2. Add or modify schemas in the `schemas/` directory: directly in `schemas/` for the default workspace,
   or in `schemas/<workspace>/` (lowercase letters, digits, `-`, `_`) for another workspace. Deeper
   folders (an archive, say) are allowed, but their files are never synced or read by the validator;
   the "Validate Schemas" check shows a warning for each of them
3. Ensure JSON is valid and follows the schema format
4. Create a pull request
5. After review and merge, schemas are automatically synced to GCS
