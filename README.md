# Events Validator (Core)

A scalable, serverless solution for real-time JSON event validation on Google Cloud Platform. It allows anyone to easily validate the quality of any in-app event data (e.g., coming from server-side Google Tag Manager) before it hits your analytics or marketing destinations.

## 🏗️ Architecture

```mermaid
graph TD
    %% Actors
    User((User))
    Source((Event Source))

    %% UI Path
    LB[HTTPS Load Balancer]
    IAP{Identity-Aware Proxy}
    WebUI[Streamlit UI<br/>Cloud Run]

    %% API Path
    APIGW[API Gateway]
    CF[Validator Function<br/>Cloud Functions]

    %% Data
    GCS[(GCS Schema Bucket)]
    BQ[(BigQuery Logs)]

    %% UI Flow
    User -->|HTTPS| LB
    LB --> IAP
    IAP -->|Authorized| WebUI
    WebUI <-->|Read / Write| GCS

    %% API Flow
    Source -->|REST + API Key| APIGW
    APIGW --> CF
    CF -->|Fetch Schema| GCS
    CF -->|Write Logs| BQ
```

## 📁 Project Structure

- **`validator_src/`**: Node.js source code for the Cloud Function.
- **`terraform_backend/`**: Infrastructure as Code (Terraform) for backend services - Cloud Function, BigQuery, GCS buckets, API Gateway.
- **`terraform_ui/`**: Infrastructure as Code (Terraform) for UI services - Streamlit Cloud Run, Load Balancer, IAP authentication.
- **`streamlit_ev/`**: (Optional) UI for schema management and parameter building.

## 🚀 Key Features

*   **Dynamic Schema Loading**: Loads JSON schemas from GCS based on event names.
*   **BigQuery Logging**: Automatically logs validation results and processing errors for auditing.
*   **Performance Optimized**: Parallel fetching and analysis (GCS + Health checks) ensures a snappy UI even with 100+ schemas.
*   **API Gateway Secured**: Protected by API Keys with automated managed service activation.
*   **Fully Automated**: One-click deployment with built-in propagation delays for stability.
*   **GA4 Ready**: Pre-loaded with 35 recommended GA4 event schemas and a master parameter repository.
*   **Workspaces**: Separate schema sets (for example one per website or app) in one installation, each with its own endpoint. See [Workspaces](#-workspaces).
*   **Access Lists (UI)**: Optionally limit what each person can see and change in the web app. See [Access Control](#-access-control).

## 🏷️ Sample GTM Setup

To validate data from Server-Side Google Tag Manager (sGTM), send the entire Event Data object to the validator function, eg. using the **"JSON HTTP Request"** tag (e.g., the popular template by stape.io) following the following steps:

1.  **Tag Type**: Use the **JSON HTTP Request** tag.
2.  **Destination URL**: Set to your `https://<API_GATEWAY_URL>/eventsValidator?key=<API_KEY>`.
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

To utilize features not yet available in the UI (like nested Objects or exact length checks), you can manually edit the JSON schema file in your Google Cloud Storage bucket.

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

---

## 🛠 Prerequisites

1.  **GCP Project**: An active Google Cloud Project with **[Billing Account linked](https://console.cloud.google.com/billing)**.
    *   *Crucial*: Many APIs (Compute, Cloud Build, API Gateway) will fail to activate or describe without an active billing account, causing the installer to hang or error.
2.  **Tools**:
    *   [Terraform](https://developer.hashicorp.com/terraform/downloads) (>= 1.5.0)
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
    *   Populates your GitHub Repository with initial schemas and configure secrets automatically:
        *   `GCP_WORKLOAD_IDENTITY_PROVIDER`
        *   `GCP_SERVICE_ACCOUNT`
        *   `GCS_BUCKET_NAME`

2.  **Workflow**:
    *   Any push to `main` in your schema repository triggers a GitHub Action.
    *   Authentication is handled via OIDC tokens (No long-lived JSON keys stored in secrets!).
    *   Changed JSON schemas are validated and instantly synced to the GCS bucket.

---

## 📂 File Ownership & Environment

To achieve a "Zero-Touch" experience, Terraform manages most configuration files.

| File | Component | Owned By | Description |
| :--- | :--- | :--- | :--- |
| `terraform_backend/credentials.json` | Backend | **User** | Deployer Service Account key (Manual). |
| `terraform_backend/terraform.tfvars` | Backend | **User** | Backend project configuration (Manual). |
| `terraform_ui/credentials.json` | UI | **User** | Deployer Service Account key (Manual). |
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
6. Optionally (you are asked whether to deploy the UI) gather OAuth credentials and deploy the UI via Cloud Build + Cloud Run. The wizard asks for OAuth credentials, which you create beforehand in the Cloud console (see *Manual Prerequisites* below).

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
# 3. IAP credentials (iap_client_id, iap_client_secret)
# 4. GitHub Integration (Optional: github_token, schema_repo_owner, etc.) for UI capabilities
# IMPORTANT: Update all placeholder values

   terraform init
   terraform apply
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
    | `400` | `invalid_request` / `config_error` | No body, no event data at the configured path, missing event name, or incomplete function configuration. |
    | `404` | `schema_not_found` | No schema file exists for that event name. **Nothing is logged to BigQuery** for such events. |
    | `500` | `error` | Internal error while loading the schema or validating. |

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
  4.  Generated `streamlit_ev/.env` with your project, bucket, and BigQuery details. When GitOps is enabled it also contains the GitHub settings (`GITHUB_TOKEN`, `SCHEMA_REPO_OWNER`, `SCHEMA_REPO_NAME`, ...), so the local app runs in GitHub mode like the Cloud Run one. Terraform rewrites this file on every `apply`; change these values in `terraform_ui/terraform.tfvars`, not in `.env`.
  5.  When GitOps is enabled, stored the GitHub token in **Secret Manager** (secret `event-validator-github-token`) and granted `Secret Manager Secret Accessor` on that one secret to the `streamlit-worker` Service Account. The Cloud Run service holds only a reference to the secret, so the token is not visible in the service configuration (console, `gcloud run services describe`). The app still reads it from the `GITHUB_TOKEN` environment variable. The token is still kept in plain text in `terraform.tfvars` and in the local Terraform state, so keep both private.

### Rotating the GitHub token
1.  Create a new token (same scopes as before) at https://github.com/settings/tokens/new?scopes=repo,workflow. Choose the **Expiration** you want in the form (GitHub proposes 30 days) and put the token in `github_token` in `terraform_ui/terraform.tfvars` (and in `terraform_backend/terraform.tfvars`).
2.  Run `terraform apply` in `terraform_ui`. Terraform adds a new secret version and rolls out a new Cloud Run revision that uses it. The UI image is not rebuilt, and the local `streamlit_ev/.env` is rewritten with the new token, so the local app picks it up too.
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

#### 1. Manual Prerequisites
Before deploying to the cloud, you **must** configure the following using Google Cloud Console:
1.  **[OAuth Consent Screen](https://console.cloud.google.com/apis/credentials/consent)**: Set to "Internal" and add `iap.googleapis.com` scope.
2.  **[OAuth Client ID](https://console.cloud.google.com/apis/credentials)**: Create a "Web application" ID.
3.  **Update Config**: Add `iap_client_id`, `iap_client_secret`, and the list of `authorized_users` to your **`terraform_ui/terraform.tfvars`** file.

> [!WARNING]
> **Important for Direct IAP (Cloud Run Preview)**:
> This project uses the new Identity-Aware Proxy integration directly on Cloud Run (Preview feature).
> If you encounter `Error 400: redirect_uri_mismatch` after logging in, you **MUST** add the following to your OAuth Client ID's **Authorized redirect URIs**:
> `https://<YOUR-CLOUD-RUN-URL>/_gcp_iap/authenticate`
>
> *(If you switched back to `use_classic_load_balancer = true`, use: `https://iap.googleapis.com/v1/oauth/clientIds/<YOUR_CLIENT_ID>:handleRedirect`)*

> [!TIP]
> **User Identity Format**: In the `authorized_users` list (within `terraform.tfvars`), ensure you use the proper prefix:
> - Individual: `user:name@example.com`
> - Group: `group:marketing@example.com`

#### 2. Build and Deploy
1.  **Build Image**:
    ```bash
    # Ensure you match the region defined in terraform.tfvars (e.g., europe-west1)
    gcloud builds submit --region=europe-west1 --tag europe-west1-docker.pkg.dev/[PROJECT_ID]/event-validator-ui-repo/event-validator-ui:latest ./streamlit_ev
    ```
2.  **Terraform Apply**:
    ```bash
    cd terraform_ui
    terraform apply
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
- **Direct IAP Integration**: Secure access using Google's native Cloud Run authentication (Preview).

---

## 🗂 Workspaces

A workspace is a separate set of schemas and its own parameter repository within one installation, for example one per website or app. The `default` workspace always exists and works as before.

| Workspace | Repository (GitHub mode) | Bucket | Endpoint |
| :--- | :--- | :--- | :--- |
| `default` | `schemas/*.json` | bucket root | `/eventsValidator` |
| `<ws>` | `schemas/<ws>/*.json` | `<ws>/` | `/eventsValidator/<ws>` |

All endpoints use the same API key. You create, rename and delete workspaces on the **Admin** page of the UI.

*   **Id**: lowercase letters, digits, `-` and `_`, starting with a letter or digit, at most 63 characters (`[a-z0-9][a-z0-9_-]{0,62}`). `default`, `workspace` and `access` are reserved. The id is part of the endpoint and never changes.
*   **GitHub mode**: the list of workspaces, with their display names, is in `workspaces.json` in the repository root. Create, rename and delete are pull requests; they take effect when merged. One request can wait at a time. A folder added by hand appears in the UI only once it is listed in `workspaces.json`.
*   **Without GitHub (GCS mode)**: the workspaces are the folders in the bucket, so there are no display names and no rename. Changes and saves are **live immediately**. There is no history and no undo (including a deleted workspace), unless you turn on object versioning on the bucket yourself.

### Branch names (GitHub mode)

Working branches start with the workspace id: `<ws>/<name>`, for example `demo-a/new-checkout-event`. With access control enforced, members can create branches and save only under the prefix of their workspace, and see only those branches and the default branch. Admins can use any branch; a branch without a workspace prefix is for admins only. With access control off, the prefix is only suggested. Branches starting with `workspace/` and `access/` hold admin requests and cannot be saved to. The prefix does not protect members of the same workspace from each other.

---

## 🔐 Access Control

Identity-Aware Proxy (IAP) stays the gate: it decides who can sign in to the web app at all (`authorized_users` in `terraform_ui/terraform.tfvars`). Access lists add a second level inside the app: who can open which workspace.

**Roles**
*   **Admin**: everything in every workspace, including the access lists and creating and deleting workspaces.
*   **Member**: views, edits and saves the schemas of the workspaces they are listed in.

**Setting** (`terraform_ui/terraform.tfvars`, then `terraform apply`)

| Variable | Meaning |
| :--- | :--- |
| `access_control` | `"off"` (default): everyone who can sign in can open and change everything. `"enforced"`: the access lists apply. |
| `break_glass_admins` | Addresses that are always admins, also when the list is missing or broken. They cannot be changed in the UI. Required with `enforced`, and each must also be in `authorized_users`. |

With `enforced`, the app identifies people by the signed IAP token. If the list cannot be read, the app uses the last copy for at most 5 minutes and then lets only break-glass admins in. Before you turn it on, check that you can sign in and that the app recognises you (IAP audience); if it does not, set `access_control = "off"` and apply again.

**The list: `access.json`**

In GitHub mode it is in the repository root (read from the default branch; the UI changes it through a pull request). In GCS mode it is `_access/access.json` in the bucket (changes apply immediately; previous versions are kept in `_access/history/`). The installer creates it once, with the first admin, and never overwrites it.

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

*   `admins` needs at least one complete address. A workspace without an entry, or with no members, is for admins only.
*   `members` takes complete addresses or `*@domain` (that exact domain, no subdomains). A `*@domain` entry matches only accounts managed by Google Workspace or Cloud Identity for that domain (the `hd` claim of the sign-in); list other people one by one. Public domains (`gmail.com`, `googlemail.com`) and groups are refused.
*   Addresses are ASCII. Unknown or repeated keys and any invalid entry make the whole file invalid. In GitHub mode the "Validate Schemas" check verifies it on pull requests.

**What access lists protect.** Access lists control what people can see and change **inside the Events Validator web app**. They do not protect data reached any other way: BigQuery, Looker Studio reports, the Google Cloud console, the storage bucket, the GitHub schema repository, or the validation endpoint (anyone with the API key can send events to any workspace). The app's own service account can read and write every workspace. If two clients must be strictly isolated, use separate installations.

**Adding a person takes two steps.** The operator gives them sign-in access (IAP, in Terraform). An admin then adds them to a workspace on the Workspaces page.

**Personal data.** In GitHub mode the lists, with email addresses, are stored in the schema repository and its history.

**Who changed what.** Commits made by the UI carry a `Changed-by: <email>` line (the Git author remains the owner of the UI's token). In GCS mode, saved objects get `changed-by` / `changed-at` metadata and each change is written to Cloud Logging. When the person cannot be identified with access control off, the value is `unknown (access control off)`.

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

*   Turn on for `main`: **Require a pull request**, **Require review from Code Owners**, **Require status checks** ("Validate Schemas") and **Do not allow bypassing the above settings**.
*   For a **private repository this needs a paid GitHub plan** (Pro or Team; team owners require an organisation).
*   Owners need write access; approval by any one of them is enough. Nobody can approve their own pull request, and the author of a UI pull request is the owner of the UI's token, so that account must not be the only approver.
*   Add a line by hand after creating a workspace. CODEOWNERS (GitHub accounts) and `access.json` (email addresses) are independent.

---

## 📄 License & Maintainers

*   **License**: This project is licensed under the **GNU General Public License (GPL)**. It is free to use, fork, and modify.
*   **Contributions**: We encourage contributions! Please fork the repository and submit pull requests.
*   **Roadmap**: View the public roadmap at [github.com/orgs/defuseddata/projects/1](https://github.com/orgs/defuseddata/projects/1).
*   **Maintainer**: Maintained by [Defused Data](https://defuseddata.com).
