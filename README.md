# Events Validator (Core)

A scalable, serverless solution for real-time JSON event validation on Google Cloud Platform. It allows anyone to easily validate the quality of any in-app event data (e.g., coming from server-side Google Tag Manager) before it hits your analytics or marketing destinations.

## 🏗️ Architecture

```mermaid
graph TD
    %% Actors
    User((User))
    Source((Event Source))

    %% UI Path
    IAP{Identity-Aware Proxy}
    WebUI[Streamlit UI<br/>Cloud Run]
    Repo[(GitHub schema repository<br/>optional, GitOps)]

    %% API Path
    APIGW[API Gateway]
    CF[Validator Function<br/>Cloud Functions]

    %% Data
    GCS[(GCS Schema Bucket)]
    BQ[(BigQuery Logs)]

    %% UI Flow
    User -->|HTTPS| IAP
    IAP -->|Authorized| WebUI
    WebUI <-->|Read / Write, GitOps| Repo
    Repo -->|Sync on main| GCS
    WebUI <-->|Read, and write without GitOps| GCS
    WebUI -->|Read logs| BQ

    %% API Flow
    Source -->|REST + API Key| APIGW
    APIGW --> CF
    CF -->|Fetch Schema| GCS
    CF -->|Write Logs| BQ
```

IAP runs directly on Cloud Run by default. A Classic Load Balancer in front of it is an option (`use_classic_load_balancer`).

## 📁 Project Structure

- **`validator_src/`**: Node.js source code for the Cloud Function.
- **`terraform_backend/`**: Infrastructure as Code (Terraform) for backend services - Cloud Function, BigQuery, GCS buckets, API Gateway.
- **`terraform_ui/`**: Infrastructure as Code (Terraform) for UI services - Streamlit Cloud Run, IAP authentication, optional Load Balancer.
- **`streamlit_ev/`**: (Optional) UI for schema management and parameter building.
- **`install.sh`** (new installations), **`upgrade.sh`** (existing ones), **`update-workflows.sh`** (schema repository workflows and README).

## 🚀 Key Features

*   **Dynamic Schema Loading**: Loads JSON schemas from GCS based on event names.
*   **BigQuery Logging**: Automatically logs validation results and processing errors for auditing.
*   **Performance Optimized**: Parallel fetching and analysis (GCS + Health checks) ensures a snappy UI even with 100+ schemas.
*   **API Gateway Secured**: Protected by API Keys with automated managed service activation.
*   **Fully Automated**: One-click deployment with built-in propagation delays for stability.
*   **GA4 Ready**: Pre-loaded with 35 recommended GA4 event schemas and a master parameter repository.
*   **Workspaces**: Separate schema sets (one per website or app) in one installation, each with its own endpoint. See [Workspaces](#-workspaces).
*   **Access Lists (UI)**: Optionally limit what each person can see and change in the web app. See [Access Control](#-access-control).

## 🏷️ Sample GTM Setup

To validate data from Server-Side Google Tag Manager (sGTM), send the entire Event Data object to the validator function, eg. using the **"JSON HTTP Request"** tag (e.g., the popular template by stape.io) following the following steps:

1.  **Tag Type**: Use the **JSON HTTP Request** tag.
2.  **Destination URL**: Set to your `https://<API_GATEWAY_URL>/eventsValidator?key=<API_KEY>`. For another [workspace](#-workspaces), use `/eventsValidator/<id>`.
3.  **Body**: Select the "Include in the body all Event Data" option.
4.  **Triggering**: It is **highly recommended** to sample incoming data based on volume to manage costs.
    *   *Option*: Use a specific Trigger in GTM to select only certain event types (e.g., `purchase`, `sign_up`) or validation-prone events.

## 📋 Event Schema & Validation

The validator expects a JSON body with a `data` object containing the event details.

### Expected Format
```json
{
  "data": {
    "event_name": "your_event_name",
    "param_1": "value_1",
    "param_2": 123
  }
}
```

### ✅ Validation Capabilities

The validator supports two levels of features: those accessible via the **Streamlit UI** (for easy management) and the full set supported by the **Cloud Function** (for advanced use cases via manual schema editing).

#### 1. Streamlit UI (No-Code)
The UI allows you to define these validations visually:
*   **Structure Validation**: Automatically checks if required parameters are present in the event.
*   **Optional Fields**: Mark fields as Optional (validation is skipped if the field is missing).
*   **Conditional Validation**: Validate a field ONLY if another specific parameter is present (e.g., `item_id` required only if `item_list_name` exists).
*   **Type Checking**: `string`, `number`, `boolean`, `array`.
*   **Exact Match**: Enforce a specific value (e.g., `event_name` must be `purchase`).
*   **Contains Match**: Require a string to contain a substring (e.g., `page_location` contains `/checkout`). Case-sensitive by default; untick **Case sensitive** to ignore case (`value_contains_case_sensitive` in JSON).
*   **Type Only**: Turn off **Check value** on a string field to validate only its type (any non-empty string passes).
*   **Regex Pattern**: Validate strings against a Regular Expression (e.g., `^user_\d+$`). Set it in **Params Repo** (Validation Type → Regex Pattern); schemas built from that parameter inherit it. The Builder has no regex input of its own: it shows the inherited pattern and turns off Exact/Contains for that field, so a field is validated by a pattern or by a value, not both.
*   **Array Items**: Define a schema for items within an array.
*   **"Any" Value**: Enforces the **Type** but ignores the specific value.
*   **Nullable Numbers**: In the UI, clearing a number field sets it to "empty" (null/undefined) rather than `0`.

Example of the resulting schema:

```json
{
  "event_name":    { "type": "string", "value": "page_view" },
  "page_title":    { "type": "string" },
  "page_location": { "type": "string", "value_contains": "/checkout", "value_contains_case_sensitive": false },
  "user_id":       { "type": "string", "regex": "^user_\\d+$" }
}
```
Above: `event_name` must equal `page_view` (Exact); `page_title` is type-only; `page_location` must contain `/checkout`, ignoring case (Contains); `user_id` must match the regex (in the UI, regexes are set in Params Repo; in the JSON file the backslash is escaped, `\\d`).

#### 2. Cloud Function (Full Engine)
The core validation engine (`validator_src`) supports additional advanced features if you edit JSON schemas manually:
*   **Object Type**: Validate nested JSON objects (not just arrays of objects).
*   **Exact Length**: Validate that an array or string has a specific exact length (via `length` property in JSON).



#### ℹ️ Supported Data Types
| Type | Description | UI Support | Code Support |
| :--- | :--- | :---: | :---: |
| `string` | Text values. | ✅ | ✅ |
| `number` | Integers or Floats. | ✅ | ✅ |
| `boolean` | `true` or `false`. | ✅ | ✅ |
| `array` | List of items (can have nested schemas). | ✅ | ✅ |
| `object` | Nested JSON object. | ❌ | ✅ |
| **regex** | Regular Expression Pattern. | ✅ (Params Repo) | ✅ |

> [!TIP]
> **Regex Best Practice**: For strict validation, always use start (`^`) and end (`$`) anchors. Without them, the validator accepts partial matches (e.g., pattern `\d+` will validly match `"abc123xyz"`).

### 🔧 Advanced Schema Configuration (Manual Edit)

To use features that are not yet in the UI (nested objects, exact length), edit the JSON schema file by hand. With GitOps, edit it in the schema repository and merge to `main`: a direct edit in the bucket is replaced by the next sync. Without GitOps, edit the file in the bucket.

#### 1. Nested Object Validation
Use this structure to validate a generic object (e.g. `user_info`) containing specific fields.

```json
"user_info": {
  "type": "object",
  "nestedSchema": {
    "user_id": { "type": "string" },
    "is_active": { "type": "boolean" }
  }
}
```

#### 2. Exact Length (`length`)
Validates that a **String** or **Array** has an exact specific length.
*(Note: This is strictly for exact length, not min/max).*

```json
"transaction_id": {
  "type": "string",
  "length": 10
},
"items": {
  "type": "array",
  "length": 3,
  "nestedSchema": { ... }
}
```

#### 3. Optional Fields
By default, the validator treats every field defined in the schema as **Required**. If a required field is missing or empty, validation fails.
Use `"optional": true` to allow a field to be missing, `null`, or an empty string.

```json
"promo_code": {
  "type": "string",
  "optional": true
}
```



## 💰 Cost Estimation

Running this setup on GCP is designed to be cost-effective for validation workloads.

*   **Approximate Cost**: ~$0.50 per day for ~50,000 processed events.
*   *Includes*: Cloud Functions invocations, Cloud Storage class A/B operations, and minimal BigQuery streaming ingestion.
*   *Not included*: the optional Streamlit UI (Cloud Run) and, if you choose the Classic Global Load Balancer for IAP, about $18/month for the load balancer.
*   *Note*: Costs may vary based on exact payload size and region.

### 📊 Granular Logging Control
Configure these flags in `terraform_backend/terraform.tfvars` to balance visibility with storage costs:

| Flag | Description |
| :--- | :--- |
| `LOG_VALID_FIELDS_FLAG` | Logs every single validated field (even if correct). |
| `LOG_PAYLOAD_WHEN_ERROR_FLAG` | Attaches the full JSON payload when an error is found. |
| `LOG_PAYLOAD_WHEN_VALID_FLAG` | Attaches the full JSON payload for successful events. |
| `LOG_ACTUAL_VALUES_FLAG` | Default `true`. With `false`, `value`, `value_contains` and `regex` errors log `[hidden]` in `actual` instead of the received value (type and length errors are unaffected). Does not affect the payload flags above: to keep received values out of BigQuery entirely, also set both payload flags to `false`. Not retroactive (existing rows keep their values). |

**Retention.** BigQuery rows are kept with no expiry. Each row has a `workspace` column. Deleting a workspace does not delete its rows (a known open point).

---

## 🛠 Prerequisites

1.  **GCP Project**: An active Google Cloud Project with **[Billing Account linked](https://console.cloud.google.com/billing)**.
    *   *Crucial*: Many APIs (Compute, Cloud Build, API Gateway) will fail to activate or describe without an active billing account, causing the installer to hang or error.
2.  **Tools**:
    *   [Terraform](https://developer.hashicorp.com/terraform/downloads) (>= 1.7, needed for the `removed` blocks)
    *   [gcloud CLI](https://cloud.google.com/sdk/docs/install) (authenticated: `gcloud auth application-default login`)
    *   [jq](https://jqlang.github.io/jq/) (required by `install.sh`)
    *   [GitHub CLI (`gh`)](https://cli.github.com/) (authenticated: `gh auth login`), only if you enable GitOps in the wizard
3.  **Local Node.js**: (Optional, for local testing) Node.js 20+.

## 🔑 Authentication Methods

You have two ways to authenticate Terraform:

### Standard Approach (Recommended)
Simply log in with your Google account in the terminal. Terraform will automatically pick up your permissions (ADC). No `.json` keys required!
```bash
gcloud auth application-default login
gcloud auth application-default set-quota-project YOUR_PROJECT_ID
```
*(Note: Your personal account must have sufficient permissions, ideally `Editor` + `Project IAM Admin`)*

### Legacy/CI Approach (Service Account Keys)
If you are deploying via an automated CI/CD pipeline or strictly require a Service Account:
1.  Create a Service Account in the IAM Console.
2.  **Assign Roles**:
    *   `Editor` (Fastest for testing) **OR** the following specific roles:
        *   `API Keys Admin` (For Gateway security)
        *   `ApiGateway Admin` (For the entry point)
        *   `Artifact Registry Administrator` (For UI images)
        *   `BigQuery Admin` (For logs)
        *   `Cloud Functions Admin` & `Cloud Run Admin` (For the validator function and UI)
        *   `Compute Admin` (For Load Balancer and Global IPs)
        *   `IAP Policy Admin` & `IAP Settings Admin` (For UI authentication)
        *   `Project IAM Admin` (To grant permissions to worker accounts)
        *   `Service Account Admin` & `Service Account Key Admin` (To manage identities)
        *   `Service Management Administrator` & `Service Usage Admin` (To enable APIs automatically)
        *   `Storage Admin` (For logs and schemas)
    *   `Service Account User` (Always required for Terraform to deploy resources)
3.  Generate a JSON key.
4.  Uncomment `credentials_file` inside your `terraform.tfvars` files and point it to the downloaded JSON key (e.g. `credentials_file = "credentials.json"`). **Never commit the `.json` key to Git.**

---

## 🔄 GitOps & CI/CD (GitHub Actions)

This project implements a secure **GitOps** workflow using **Workload Identity Federation** (Keyless Authentication).

1.  **Terraform Automation**:
    *   Creates a `Workload Identity Pool` & `Provider` for GitHub in GCP.
    *   Creates a dedicated Service Account for the CI/CD pipeline (`github-actions-uploader`).
    *   Adds the sync workflow and a README to your schema repository, and sets its secrets:
        *   `GCP_WORKLOAD_IDENTITY_PROVIDER`
        *   `GCP_SERVICE_ACCOUNT`
        *   `GCS_BUCKET_NAME`
    *   Does not load schemas. The wizard loads the sample schemas once, with `./seed-samples.sh`.

2.  **Workflow** (`sync-to-gcs.yml`):
    *   A push to `main` that changes `schemas/` uploads the changed JSON files to the bucket, and removes deleted ones.
    *   Authentication uses OIDC tokens (no long-lived JSON keys in secrets).
    *   **Validate Schemas** checks JSON syntax, workspace folder names and `workspaces.json`. Folder names and `workspaces.json` fail a pull request only; on `main` they are warnings, so the sync goes on (files in a badly named folder are not uploaded).
    *   **Check access lists** checks `access.json`. It fails on a pull request and only warns on `main`, so a broken list never holds up the schema sync.
    *   To bring an existing repository up to date, run `./update-workflows.sh` (`--apply` opens a pull request). It covers the workflow and the repository's `README.md`; a README whose first line is no longer the shipped title is left alone.

With `enable_branch_protection = true`, Terraform protects `main`: pull request required, **Validate Schemas** and **Check access lists** required, zero approvals. `upgrade.sh` does not change the protection of an existing installation: see [UPGRADING.md](UPGRADING.md#require-the-access-list-check). A full `terraform apply` in `terraform_backend` resets settings you changed by hand on this rule (see [CODEOWNERS](#protecting-the-schema-repository-codeowners)).

---

## 📂 File Ownership & Environment

To achieve a "Zero-Touch" experience, Terraform manages most configuration files.

| File | Component | Owned By | Description |
| :--- | :--- | :--- | :--- |
| `terraform_backend/credentials.json` | Backend | **User** | Optional deployer Service Account key, used only when `credentials_file` points to it; by default Terraform uses Application Default Credentials. |
| `terraform_backend/terraform.tfvars` | Backend | **User** | Backend project configuration (Manual). |
| `terraform_ui/credentials.json` | UI | **User** | Optional deployer Service Account key, used only when `credentials_file` points to it; by default Terraform uses Application Default Credentials. |
| `terraform_ui/terraform.tfvars` | UI | **User** | UI project configuration (Manual). |
| `streamlit_ev/.env` | UI | **Terraform** | App config: Bucket, Project, etc. |

> [!IMPORTANT]
> Files owned by **Terraform** are managed automatically. Do not edit them manually.

---

## 📦 Deployment Using Wizard (Recommended for Mac/Linux)

To make provisioning flawless and "Zero-Touch", we provide a unified Setup Wizard (`install.sh`) that dynamically configures endpoints, creates Git repositories, and runs Terraform for you without requiring JSON key downloads.

### Step 0: Initial Requirements
1.  **Authenticate your terminal users**:
    *   GCP: `gcloud auth application-default login`
    *   GitHub (only if you enable GitOps): `gh auth login`

### Step 1: Run the Wizard
Execute the installer from the root directory:
```bash
./install.sh
```

**The script will interactively:**
1. Verify access to your desired GCP Project and compute regions.
2. Bind Application Default Credentials to bypass limits safely (no `.json` required!).
3. Optionally (GitOps, you are asked `Enable GitOps? [Y/n]`) provision or connect a GitHub repository for schemas. If you decline, GitHub is skipped and schemas live in Cloud Storage only.
4. Auto-generate all required `.tfvars` securely without pushing them to Git.
5. Deploy the backend and retrieve Gateway URLs.
6. Ask for the **first admin** of the UI and whether to turn [access control](#-access-control) on (`[Y/n]`, on by default for new installations). It creates `access.json` with that admin.
7. Optionally (you are asked whether to deploy the UI) ask for an OAuth client and the `authorized_users`, build the UI image with Cloud Build and deploy it to Cloud Run. The wizard asks for the client in both IAP modes; see [Sign-in (IAP)](#1-sign-in-iap) for which mode uses it.

The wizard is for new installations only. To update an existing one, see [Upgrading](#-upgrading).

---

## 🚀 Manual Deployment (Alternative / Windows)

The infrastructure is split into two independent projects for flexibility:

> [!IMPORTANT]
> Before running `terraform apply`, you **must** create your own `terraform.tfvars` file from the provided example in each project directory. The `.tfvars` files contain sensitive configuration and are not committed to the repository.

### Step 0: GitHub Preparation (Optional, for GitOps)
1.  **Create a Repository**: Create a new, **empty** private repository on GitHub.com. Do not initialize with README/.gitignore.
2.  **Generate a Token**: Create a Personal Access Token (PAT).
    *   **Classic Token (Recommended)**: Select scopes `repo` (full control) and `workflow`.
    *   **Expiration**: GitHub proposes 30 days by default. When the token expires the UI stops working (`401`, "token is invalid or expired") until you create a new one, put it in `github_token` in `terraform_ui/terraform.tfvars` (and `terraform_backend/terraform.tfvars`) and run `terraform apply` in `terraform_ui`. Pick a longer expiration and set a reminder before the date.
    *   **Fine-grained Token**: Must have **Read and Write** access to:
        *   `Contents`
        *   `Secrets`
        *   `Workflows`
        *   `Administration` (Required for Branch Protection rules)

### Step 1: Deploy Backend (Required)

   ```bash
   cd terraform_backend

# Create your configuration file from the example
cp terraform.tfvars.example terraform.tfvars

# Edit terraform.tfvars with:
# 1. Project details (project_id, region, location)
# 2. GitHub Integration (Optional: github_token, schema_repo_owner, schema_repo_name)
#
# IMPORTANT: Update all placeholder values before proceeding

   terraform init
   terraform apply
   ```
*(Note: The deployment includes a 60s delay to allow Google's API Gateway to propagate. Terraform 1.7 or newer is required.)*

**Sample schemas (optional).** Terraform does not load the sample GA4 schemas: the wizard (`install.sh`) does, and in a manual deployment you do it yourself with `./seed-samples.sh` (needs bash: Git Bash or WSL on Windows). It loads them only into a repository or bucket that has no schemas yet and never overwrites anything:
```bash
# GitOps: BEFORE `terraform apply` (branch protection does not exist yet), into the empty repository
./seed-samples.sh repo <owner>/<repository>
# ... then, after `terraform apply`, run the "Sync Schemas to GCS" workflow once with "Force sync all files" ticked

# Without GitOps: AFTER `terraform apply`, into the schemas bucket
./seed-samples.sh bucket "$(cd terraform_backend && terraform output -raw schemas_bucket)"
```

**Save the outputs** - you'll need them for the UI deployment:
```bash
terraform output schemas_bucket
terraform output bq_dataset
terraform output bq_table
```

### Step 2: Deploy UI (Optional)

   ```bash
   cd terraform_ui

# Create your configuration file from the example
cp terraform.tfvars.example terraform.tfvars

# Edit terraform.tfvars with:
# 1. Project details (project_id, region)
# 2. schemas_bucket (from backend outputs)
# 3. authorized_users, iap_client_id, iap_client_secret (see "Sign-in (IAP)")
# 4. streamlit_image_tag (see "Build and Deploy")
# 5. GitHub Integration (Optional: github_token, schema_repo_owner, etc.)
# 6. Validator endpoint (Optional: validator_gateway_host, validator_api_key, validator_api_key_uid)
# 7. Access control (Optional: access_control, break_glass_admins)
# IMPORTANT: Update all placeholder values
   ```

Then build the image and apply, as in [Build and Deploy](#2-build-and-deploy).

With access control on, create the access list once, from the repository root. It never replaces an existing file:

```bash
./ui-setup.sh access-create repo <owner>/<repository> admin@example.com   # GitOps
./ui-setup.sh access-create bucket <schemas-bucket> admin@example.com     # without GitOps
```

---

## 🧪 Verification

1.  **Get Endpoint Details**:
    ```bash
    cd terraform_backend
    terraform output api_gateway_url
    
    # API Key is sensitive/hidden by default. Use -raw to reveal it:
    terraform output -raw api_key
    ```
2.  **Test the Validator**:
    ```bash
    curl -X POST "https://<URL>/eventsValidator?key=<KEY>" \
    -H "Content-Type: application/json" \
    -d '{
      "data": {
        "event_name": "example",
        "example_param": "success"
      }
    }'
    ```
    *Response:* `{"status":"event valid","eventsLogged":1}`

3.  **Responses**: the endpoint answers with:

    | HTTP | `status` | Meaning |
    | :--- | :--- | :--- |
    | `200` | `event valid` | The event matches its schema. |
    | `400` | `validation_failed` | At least one field failed. The response has `errorsLogged` (number of failed fields), and each failure is logged to BigQuery. |
    | `400` | `invalid_request` / `config_error` | No body, no event data at the configured path, missing or invalid event name, unknown path, or incomplete function configuration. |
    | `404` | `schema_not_found` | No schema file exists for that event name. **Nothing is logged to BigQuery** for such events. |
    | `500` | `error` | Internal error while loading the schema or validating. |

Add `&dry_run=true` to the URL to validate against the real schema without writing anything to BigQuery.

---

## 💡 Schema Management UI (Streamlit)

The `streamlit_ev/` application provides a "Parameter Repository" approach to schema management.

### Keyless Setup
If you deployed using the steps above:
- **Backend** (`terraform_backend`) has:
  1.  Created the schema bucket. On a first install, the 35 sample GA4 schemas and `repo.json` are loaded, but only into a repository or bucket that has no schemas yet (existing schemas are never overwritten).
  2.  Created the BigQuery dataset and table for validation logs.
- **UI** (`terraform_ui`) has:
  1.  Created a dedicated `streamlit-worker` Service Account.
  2.  Granted it `Storage Object Admin` permissions on the schema bucket.
  3.  Granted it `BigQuery Data Viewer` and `Job User` permissions for reading logs.
  4.  Generated `streamlit_ev/.env` with your project, bucket, and BigQuery details. When configured, it also contains the validator API key. When GitOps is enabled it also contains the GitHub settings (`GITHUB_TOKEN`, `SCHEMA_REPO_OWNER`, `SCHEMA_REPO_NAME`, ...), so the local app runs in GitHub mode like the Cloud Run one. Terraform rewrites this file on every `apply`; change these values in `terraform_ui/terraform.tfvars`, not in `.env`.
  5.  When GitOps is enabled, stored the GitHub token in **Secret Manager** (secret `event-validator-github-token`) and granted `Secret Manager Secret Accessor` on that one secret to the `streamlit-worker` Service Account. The Cloud Run service holds only a reference to the secret, so the token is not visible in the service configuration (console, `gcloud run services describe`). The app still reads it from the `GITHUB_TOKEN` environment variable. The token is still kept in plain text in `terraform.tfvars` and in the local Terraform state, so keep both private.
  6.  When `validator_api_key` is set, stored it in Secret Manager too (secret `event-validator-ui-api-key`). The app uses it to check the endpoint.

### Rotating the GitHub token
1.  Create a new token (same scopes as before) at https://github.com/settings/tokens/new?scopes=repo,workflow. Choose the **Expiration** you want in the form (GitHub proposes 30 days) and put the token in `github_token` in `terraform_ui/terraform.tfvars` (and in `terraform_backend/terraform.tfvars`).
2.  Run `terraform apply` in `terraform_ui`. Terraform adds a new secret version and rolls out a new Cloud Run revision that uses it. The UI image is not rebuilt, and the local `streamlit_ev/.env` is rewritten with the new token, so the local app picks it up too. In `terraform_backend` no apply is needed: no resource there stores the token, and `upgrade.sh`, `update-workflows.sh` and Terraform's GitHub provider read it from `terraform.tfvars` the next time they run.
3.  Revoke the old token on GitHub.

### Local Start
1.  **Authenticate**: `gcloud auth application-default login`
2.  `cd streamlit_ev`
3.  **Install Dependencies**:
    ```bash
    uv sync
    ```
4.  **Run**:
    ```bash
    uv run streamlit run app/app.py
    ```

### Production Deployment (Cloud Run + IAP)

#### 1. Sign-in (IAP)

Identity-Aware Proxy (IAP) decides who can open the app. List the people in `authorized_users` in `terraform_ui/terraform.tfvars`, then run `terraform apply` in `terraform_ui`:

| Entry | Example |
| :--- | :--- |
| One person | `user:name@example.com` |
| A group | `group:marketing@example.com` |
| A whole domain | `domain:example.com` |

In direct mode this list applies to all IAP web apps in the **project**. Terraform owns the project-level `IAP-secured Web App User` role: members added to it by hand are removed at the next apply.

| | Direct IAP (default) | Classic Load Balancer |
| :--- | :--- | :--- |
| Setting | `use_classic_load_balancer = false` | `true` |
| OAuth client | Google-managed | Your own |
| `iap_client_id`, `iap_client_secret` | Not used | Used |
| Who can sign in | Only accounts of the project's Google Workspace organization | Depends on your consent screen audience |

Terraform requires `iap_client_id` and `iap_client_secret` to be set in both modes, even where they are not used.

For the load balancer mode, create these in the Cloud console first:

1.  The **[OAuth consent screen](https://console.cloud.google.com/auth/branding)** (Google Auth Platform).
2.  A **[Web application OAuth client](https://console.cloud.google.com/auth/clients)** with the redirect URI `https://iap.googleapis.com/v1/oauth/clientIds/CLIENT_ID:handleRedirect`.

> **To be confirmed.** The launch stage of direct IAP on Cloud Run, and whether the Google-managed client needs a consent screen, are not confirmed here. A fresh-install test will confirm both.

##### Accounts outside your organization (direct mode, manual)

Neither the installer nor Terraform sets this up. The steps follow Google's documentation and **have not been tested with this project**.

1.  In Google Auth Platform, set **Audience** to **External** and publish the app. This affects every OAuth client that uses this project's consent screen.
2.  Create a **Web application** client. Add the redirect URI `https://iap.googleapis.com/v1/oauth/clientIds/CLIENT_ID:handleRedirect`.
3.  Attach the client to IAP. Save this as `iap_settings.yaml`, outside the repository:
    ```yaml
    access_settings:
      oauth_settings:
        client_id: CLIENT_ID
        client_secret: CLIENT_SECRET
    ```
    ```bash
    gcloud iap settings set iap_settings.yaml --project=PROJECT_ID
    ```
    This applies to every IAP resource in the project. To limit it to the app, add `--resource-type=cloud-run --region=REGION --service=event-validator-ui`. Delete the file afterwards.
    You can use a `google_iap_settings` resource in Terraform instead; the client secret then ends up in Terraform state.
4.  Add the outside accounts to `authorized_users` and apply. With access control on, list them by exact address on the Workspaces page: a personal Google account never matches a `*@domain` entry.

**To go back:** remove `oauth_settings` from the IAP settings at the level where you set it (or the `google_iap_settings` resource), set the audience back to **Internal** if it was, and check with `gcloud iap settings get` that no `clientId` is listed. The exact way to clear the setting is not tested.

If your organization restricts which domains can be granted access (domain restricted sharing), adding an outside account fails until the policy allows it.

#### 2. Build and Deploy

The UI image is tagged with the commit it is built from: `ui-multi-tenant-<short commit>`. `install.sh` and `upgrade.sh` build it for you. **To update a running UI, use [`./upgrade.sh`](#-upgrading).** (From a checkout with uncommitted changes, `install.sh` tags the image `ui-local-<time>`.)

By hand, for a new manual deployment, from the repository root:

1.  Get the tag and set it as `streamlit_image_tag` in `terraform_ui/terraform.tfvars`. Do not leave `latest`.
    ```bash
    echo "ui-multi-tenant-$(git rev-parse --short HEAD)"
    ```
2.  Create the image repository first:
    ```bash
    terraform -chdir=terraform_ui init
    terraform -chdir=terraform_ui apply \
      -target=google_artifact_registry_repository.streamlit_repo \
      -target=google_project_iam_member.cloudbuild_artifact_writer
    ```
3.  Build the image, with the region from your tfvars:
    ```bash
    gcloud builds submit --region=europe-west1 --tag europe-west1-docker.pkg.dev/PROJECT_ID/event-validator-ui-repo/event-validator-ui:TAG ./streamlit_ev
    ```
4.  Apply everything:
    ```bash
    terraform -chdir=terraform_ui apply
    ```

### Features
- **Params Repo**: Centralized database of parameters with strict type validation.
- **Smart Sync & Diff Review**: See exactly what changed (JSON diff) before syncing Repo updates to GCS.
- **Performance Caching**: Session-based memoization for instant tab switching and bulk operations.
- **Overridable Values**: Assign specific values in the Builder while staying synced with Repo metadata.
- **Empty vs Zero Support**: Robust handling of numeric fields—set fields to "empty" (null) instead of forcing 0.0.
- **Explorer**: Direct visibility and health-check analysis for your GCS schema bucket.
- **Auto-Sync**: Propagate changes from the Repo to all GCS schemas with one click.
- **Health Checks**: Automatically detect when GCS schemas are out of sync with your repository.
- **Workspaces page**: Create, rename and delete workspaces, and manage who can open them.
- **IAP sign-in**: Only the people you list can open the app.

---

## 🗂 Workspaces

A workspace is a separate set of schemas with its own parameter repository (`repo.json`), one per website or app. All workspaces are in one installation and use the same API key.

The `default` workspace always exists. It is permanent: it cannot be renamed or deleted, and it works as installations did before workspaces.

| Workspace | Endpoint | Repository (GitOps) | Bucket |
| :--- | :--- | :--- | :--- |
| `default` | `/eventsValidator` | `schemas/*.json` | bucket root |
| `demo-a` | `/eventsValidator/demo-a` | `schemas/demo-a/*.json` | `demo-a/` |

**Id rules:** lowercase letters, digits, `-` and `_`, starting with a letter or digit, at most 63 characters. `default`, `workspace` and `access` are reserved. The id is part of the endpoint and cannot change.

### Managing workspaces in the app

Admins create and delete workspaces on the **Workspaces** page. A new workspace starts empty or with a one-time copy of `default`. Events sent to a workspace without schemas are rejected.

| | GitOps (GitHub mode) | Without GitHub (GCS mode) |
| :--- | :--- | :--- |
| How a change applies | The app opens a pull request; it applies when merged | Immediately |
| Display name and rename | Yes | No: the name is the folder |
| Waiting requests | One at a time (workspaces and access together) | None |
| Undo | Repository history | None in the app; see [bucket versioning](#-schema-bucket-versioning) |

In GitHub mode, `workspaces.json` in the repository root holds the list and the display names. Only the UI reads it: the sync and the validator use the folders.

### Without the UI

A workspace is just a folder. Add `schemas/<id>/` with your JSON files to the repository and merge to `main`, or, without GitHub, copy the files to `gs://BUCKET/<id>/`. Its endpoint is `/eventsValidator/<id>`. You do not need `workspaces.json`. If you also use the UI in GitHub mode, the folder appears there only once it is listed:

```json
{ "workspaces": [ { "id": "demo-a", "name": "Demo A" } ] }
```

---

## 🌿 Branches (GitOps)

The UI saves to the branch selected in the app. A change reaches the validator only after it is on `main`.

*   **Saving straight to `main` is blocked**, unless you set `allow_save_to_default_branch = true` in `terraform_ui/terraform.tfvars` (the wizard asks).
*   **Workspace prefix.** Working branches start with the workspace id, for example `demo-a/new-checkout-event`. With access control enforced, members can create and save only `<workspace>/...` branches of their workspaces. They see those and `main`, and cannot save to `main`. Admins can use any branch. With access control off, the prefix is only a suggestion.
*   **Pull requests for schema changes are opened by hand in GitHub.** The app has no button for this, on purpose.
*   **Request branches.** `workspace/...` and `access/...` hold admin requests (the app opens their pull requests itself). They are hidden in the branch list and nothing can be saved to them.
*   **Who changed what.** Commits made by the UI carry a `Changed-by: <email>` line. The Git author is still the owner of the UI's token.

The prefix does not protect members of the same workspace from each other.

---

## 🔐 Access Control

Access has two layers. **Adding a person takes both steps.**

| Layer | Decides | Where | Takes effect |
| :--- | :--- | :--- | :--- |
| 1. IAP | Who can open the app | `authorized_users` in `terraform_ui/terraform.tfvars` ([Sign-in](#1-sign-in-iap)) | After `terraform apply` |
| 2. `access.json` | Who sees which workspace, and who is an admin | **Workspaces** page | GitHub mode: when the pull request is merged. GCS mode: immediately |

The app rereads the list every 60 seconds, so a change can take up to a minute to show.

### Turning it on or off

| Variable (`terraform_ui`) | Meaning |
| :--- | :--- |
| `access_control` | `"off"`: everyone who passes IAP can open and change everything. `"enforced"`: the access list applies. |
| `break_glass_admins` | Addresses that are always admins, even when the list is missing or broken. They cannot be changed in the UI. At least one is required with `enforced`, and each must also pass IAP. |

*   **New installations:** `install.sh` asks, and the default is on.
*   **Upgrades** never change the setting, unless you pass `--enable-access-control`. A missing setting becomes `"off"`.
*   **Manual deployments:** the Terraform default is `"off"`.
*   **Classic Load Balancer:** access control is **not tested** there, and `--enable-access-control` refuses.

With `enforced`, the app identifies people by the signed IAP token. Before you turn it on, check that the app recognises you: see [UPGRADING.md](UPGRADING.md#turning-on-access-control). If the IAP audience is wrong, nobody gets in, break-glass admins included. To recover, set `access_control = "off"` and apply.

**It fails closed.** A missing or invalid list lets in only break-glass admins. If the list cannot be read, the app uses the last good copy for at most 5 minutes.

### Roles

| Role | Can |
| :--- | :--- |
| **Admin** | Open and change every workspace; create, rename and delete workspaces; change members and admins. |
| **Member** | Open, edit and save schemas in the workspaces they are listed in. |

Admins are the addresses in `admins` in `access.json`, plus `break_glass_admins`.

*   You cannot remove yourself from the admins.
*   The last admin on the list cannot be removed.
*   An admin is one person, never a whole domain.

**Handing over the admin role:**

1.  Make sure your successor passes IAP (`authorized_users`).
2.  Add them as an admin on the Workspaces page (GitHub mode: merge the pull request).
3.  The operator replaces your address with theirs in `break_glass_admins`, and applies.
4.  Your successor removes you from the admins. Remove your IAP access too if you are leaving.

### The list: `access.json`

In GitHub mode it is in the repository root, read from `main`. In GCS mode it is `_access/access.json` in the bucket, and previous versions are kept in `_access/history/`. The installer creates it once, with the first admin, and never overwrites it.

```json
{
  "version": 1,
  "admins": ["admin@example.com"],
  "workspaces": {
    "default": { "members": [] },
    "demo-a": { "members": ["anna@example.com", "*@agency.example.com"] }
  }
}
```

A workspace with no members is for admins only.

| Entry | Matches |
| :--- | :--- |
| `anna@example.com` | Exactly that address |
| `*@agency.example.com` | Accounts of that exact domain (no subdomains) that Google Workspace or Cloud Identity manages for it |

*   **Why `*@domain` needs a managed account:** anyone can create a consumer Google account with an address of any domain they can receive mail at. So a domain entry also requires the sign-in's `hd` (hosted domain) to equal the domain. Exact addresses need no `hd`.
*   `*@gmail.com` and `*@googlemail.com` are refused. So are groups.
*   Addresses must be ASCII. Write an internationalised domain in punycode (`xn--…`); this has not been tested with a real sign-in.
*   Unknown or repeated keys, or one invalid entry, make the whole file invalid. The **Check access lists** workflow job checks this on pull requests.

### What access lists protect

They control what people see and change **inside the Events Validator web app**. They do not protect data reached any other way: BigQuery, Looker Studio reports, the Google Cloud console, the bucket, the schema repository, or the validation endpoint (anyone with the API key can send events to any workspace). The app's service account can read and write every workspace. If two clients must be strictly isolated, use separate installations.

**Personal data.** In GitHub mode the list, with email addresses, is stored in the schema repository and its history. In GCS mode, saved objects get `changed-by` / `changed-at` metadata and changes are written to Cloud Logging. With access control off, an unidentified person is recorded as `unknown (access control off)`.

### Protecting the schema repository (CODEOWNERS)

Anyone with write access to the repository can change schemas and `access.json` without the UI. To require approval, add `.github/CODEOWNERS` to the schema repository yourself (the installer does not create it). Replace the organisation and teams with your own:

```
# the last matching line wins
*                      @example-org/validator-admins
/schemas/*             @example-org/validator-admins
/schemas/demo-a/       @example-org/team-demo-a @example-org/validator-admins
/access.json           @example-org/validator-admins
/workspaces.json       @example-org/validator-admins
/.github/              @example-org/validator-admins
```

*   Turn on for `main`: **Require a pull request**, **Require review from Code Owners**, **Require status checks** ("Validate Schemas" and "Check access lists") and **Do not allow bypassing the above settings**.
*   With `enable_branch_protection = true` Terraform manages this rule: a full `terraform apply` in `terraform_backend` (also `./install.sh --reinstall`) turns **Require review from Code Owners** and **Do not allow bypassing** off again. Turn them back on afterwards.
*   For a **private repository this needs a paid GitHub plan** (Pro or Team; team owners require an organisation).
*   Owners need write access; approval by any one of them is enough. Nobody can approve their own pull request, and the author of a UI pull request is the owner of the UI's token, so that account must not be the only approver.
*   Add a line by hand after creating a workspace. CODEOWNERS (GitHub accounts) and `access.json` (email addresses) are independent.

---

## 🗄 Schema Bucket Versioning

The schema bucket keeps old versions of overwritten and deleted files (schemas, `repo.json`, access lists) for 30 days. Change this with `schema_version_retention_days` in `terraform_backend`. The live version is never removed by this rule.

To restore a file, see [UPGRADING.md](UPGRADING.md#the-schema-bucket-keeps-old-versions). In GitHub mode, fix the file in the repository too, or the next sync replaces what you restored.

---

## ⬆️ Upgrading

Use `./upgrade.sh`, not `install.sh`. Read [UPGRADING.md](UPGRADING.md) first.

| Command or flag | Effect |
| :--- | :--- |
| `./upgrade.sh` | Checks and shows the plans; changes nothing |
| `--apply` | Makes the changes, after confirmation |
| `--yes` | Does not ask for confirmation |
| `--admin=<email>` | First admin, when `access.json` or `break_glass_admins` is missing |
| `--skip-ui` | Upgrades the backend only |
| `--enable-access-control` | Turns access control on |

In GitHub mode the upgrade opens a pull request with the new workflow. Merge it, or workspace folders are not synced, then run `gh workflow run "Sync Schemas to GCS" -R <owner>/<repository> -f force_sync=true` once to upload the folders already in the repository.

---

## 📄 License & Maintainers

*   **License**: This project is licensed under the **GNU General Public License (GPL)**. It is free to use, fork, and modify.
*   **Contributions**: We encourage contributions! Please fork the repository and submit pull requests.
*   **Roadmap**: View the public roadmap at [github.com/orgs/defuseddata/projects/1](https://github.com/orgs/defuseddata/projects/1).
*   **Maintainer**: Maintained by [Defused Data](https://defuseddata.com).
