variable "project_id" {
  description = "The ID of the project in which to create the resources."
  type        = string
}

variable "region" {
  description = "The region in which to create the resources."
  type        = string
}

variable "credentials_file" {
  description = "Path to the service account JSON key for manual deployments. If empty, Application Default Credentials will be used."
  type        = string
  default     = ""
}

# --- Backend Integration ---

variable "schemas_bucket" {
  description = "The GCS bucket name for event schemas (from terraform_backend output)"
  type        = string
}

variable "bq_dataset" {
  description = "The BigQuery dataset ID (from terraform_backend output)"
  type        = string
  default     = "event_data_dataset"
}

variable "bq_table" {
  description = "The BigQuery table ID (from terraform_backend output)"
  type        = string
  default     = "event_data_table"
}

# --- IAP & Cloud Run Variables ---

variable "iap_client_id" {
  description = "OAuth 2.0 Client ID for IAP"
  type        = string
  sensitive   = true
}

variable "iap_client_secret" {
  description = "OAuth 2.0 Client Secret for IAP"
  type        = string
  sensitive   = true
}

variable "authorized_users" {
  description = "List of users authorized to access the app via IAP (e.g. user:email@example.com)"
  type        = list(string)
}

variable "streamlit_image_tag" {
  description = "Tag of the Streamlit Docker image to deploy"
  type        = string
  default     = "latest"
}

# --- GitHub Integration ---
variable "github_token" {
  description = "GitHub Personal Access Token for schema sync"
  type        = string
  sensitive   = true
  default     = ""
}

variable "schema_repo_owner" {
  description = "Owner of the schema repository (user or org)"
  type        = string
  default     = ""
}

variable "schema_repo_name" {
  description = "Name of the schema repository"
  type        = string
  default     = ""
}

variable "schema_repo_path" {
  description = "Path to schemas within the repository"
  type        = string
  default     = "schemas"
}

variable "schema_repo_branch" {
  description = "Default branch for the schema repository"
  type        = string
  default     = "main"
}

variable "allow_save_to_default_branch" {
  description = "Allow the UI to save schemas straight to the default branch (production). When false, saving there is blocked and changes go through a branch and a pull request."
  type        = bool
  default     = false
}

variable "use_classic_load_balancer" {
  description = "If true, creates a classic Global Load Balancer (costly). If false, uses Direct IAP Integration (Preview) or pure Proxy/IAM."
  type        = bool
  default     = false
}

variable "ui_min_instances" {
  description = "Minimum number of instances for the Streamlit UI"
  type        = number
  default     = 0
}

variable "ui_max_instances" {
  description = "Maximum number of instances for the Streamlit UI"
  type        = number
  default     = 2
}

# --- Validator Endpoint (Workspaces page and health check) ---

variable "validator_gateway_host" {
  description = "Host name of the validator's API Gateway (terraform_backend output api_gateway_url). Empty: the UI shows no endpoint address and skips the endpoint check."
  type        = string
  default     = ""
}

variable "validator_api_key" {
  description = "API key of the validator's API Gateway (terraform_backend output api_key), used by the UI's endpoint check. Stored in Secret Manager. Empty: the check is skipped."
  type        = string
  sensitive   = true
  default     = ""
}

variable "validator_api_key_uid" {
  description = "uid of that API key in Google Cloud (not the key itself), for a console link to the key."
  type        = string
  default     = ""
}

# --- Access Control ---

variable "access_control" {
  description = "\"off\": everyone who passes IAP can use every workspace. \"enforced\": the UI applies the access lists and needs break_glass_admins."
  type        = string
  default     = "off"

  validation {
    condition     = contains(["off", "enforced"], var.access_control)
    error_message = "access_control must be \"off\" or \"enforced\"."
  }
}

variable "break_glass_admins" {
  description = "Email addresses that are always admins in the UI, e.g. [\"admin@example.com\"] (no \"user:\" prefix). They also need to be in authorized_users."
  type        = list(string)
  default     = []

  # The UI silently ignores entries it cannot use, so reject them here.
  validation {
    condition     = alltrue([for a in var.break_glass_admins : can(regex("^[^@:,/*\\s]+@[^@:,/*\\s.]+(\\.[^@:,/*\\s.]+)+$", a))])
    error_message = "break_glass_admins takes complete email addresses only: no \"user:\" prefix, groups or \"*@domain\"."
  }
}
