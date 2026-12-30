# The validator's API key, which the UI uses for its endpoint check. As the GitHub token
# (github_token_secret.tf), it lives in Secret Manager and Cloud Run only holds a reference.
# The key itself belongs to terraform_backend; this is a copy for the UI.
#
# The secret is created only when validator_api_key is not empty.
# `nonsensitive` is applied to the boolean only: count cannot depend on a sensitive value.
locals {
  validator_api_key_enabled = nonsensitive(var.validator_api_key != "")
}

resource "google_secret_manager_secret" "validator_api_key" {
  count     = local.validator_api_key_enabled ? 1 : 0
  project   = var.project_id
  secret_id = "event-validator-ui-api-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.required_services]
}

# Rotation: change validator_api_key in terraform.tfvars and run `terraform apply`.
# A new version is created and Cloud Run is pointed at it (a new revision).
resource "google_secret_manager_secret_version" "validator_api_key" {
  count       = local.validator_api_key_enabled ? 1 : 0
  secret      = google_secret_manager_secret.validator_api_key[0].id
  secret_data = var.validator_api_key

  lifecycle {
    create_before_destroy = true
  }
}

# Only the UI's service account may read the value, and only this one secret.
resource "google_secret_manager_secret_iam_member" "streamlit_validator_api_key_accessor" {
  count     = local.validator_api_key_enabled ? 1 : 0
  project   = var.project_id
  secret_id = google_secret_manager_secret.validator_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.streamlit_worker.email}"
}
