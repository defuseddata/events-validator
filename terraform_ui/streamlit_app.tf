resource "google_artifact_registry_repository" "streamlit_repo" {
  location      = var.region
  repository_id = "event-validator-ui-repo"
  description   = "Docker repository for Streamlit UI"
  format        = "DOCKER"
  depends_on    = [google_project_service.required_services]
}

locals {
  # A literal shared with the serverless NEG: referring to the service there would make a
  # cycle (service -> IAP_AUDIENCE -> backend service -> NEG -> service).
  ui_service_name = "event-validator-ui"

  # The audience of the IAP token, which the UI verifies. It differs between the two IAP modes.
  iap_audience = var.use_classic_load_balancer ? (
    "/projects/${data.google_project.project.number}/global/backendServices/${google_compute_backend_service.streamlit_backend[0].generated_id}"
    ) : (
    "/projects/${data.google_project.project.number}/locations/${var.region}/services/${local.ui_service_name}"
  )
}

resource "google_cloud_run_v2_service" "streamlit_ui" {
  name     = local.ui_service_name
  location = var.region
  provider = google-beta
  ingress      = var.use_classic_load_balancer ? "INGRESS_TRAFFIC_INTERNAL_LOAD_BALANCER" : "INGRESS_TRAFFIC_ALL"
  launch_stage = "GA" # IAP directly on Cloud Run is GA (since 2026-03-13)
  iap_enabled  = var.use_classic_load_balancer ? false : true
  depends_on = [
    google_artifact_registry_repository.streamlit_repo,
    # The first revision must be able to read the secret when it starts.
    google_secret_manager_secret_iam_member.streamlit_github_token_accessor,
    google_secret_manager_secret_iam_member.streamlit_validator_api_key_accessor,
  ]

  lifecycle {
    # The API reports service-level scaling defaults (manual_instance_count = 0).
    # Instance limits are set in template.scaling; without this every plan wants to
    # drop the reported block. Never set manual_instance_count here: 0 disables the service.
    ignore_changes = [scaling]

    precondition {
      condition     = var.access_control != "enforced" || length(var.break_glass_admins) > 0
      error_message = "access_control = \"enforced\" needs at least one address in break_glass_admins, or nobody could repair the access list."
    }
  }

  template {
    scaling {
      min_instance_count = var.ui_min_instances
      max_instance_count = var.ui_max_instances
    }
    service_account = google_service_account.streamlit_worker.email
    containers {
      image = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.streamlit_repo.repository_id}/event-validator-ui:${var.streamlit_image_tag}"
      ports {
        container_port = 8080
      }
      env {
        name  = "BUCKET_NAME"
        value = var.schemas_bucket
      }
      env {
        name  = "GCP_PROJECT"
        value = var.project_id
      }
      env {
        name  = "REPO_JSON_FILE"
        value = "repo.json"
      }
      env {
        name  = "BQ_DATASET"
        value = var.bq_dataset
      }
      env {
        name  = "BQ_TABLE"
        value = var.bq_table
      }
      # The token comes from Secret Manager (github_token_secret.tf), pinned to one version.
      dynamic "env" {
        for_each = local.github_token_enabled ? [1] : []
        content {
          name = "GITHUB_TOKEN"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.github_token[0].secret_id
              version = google_secret_manager_secret_version.github_token[0].version
            }
          }
        }
      }
      env {
        name  = "SCHEMA_REPO_OWNER"
        value = var.schema_repo_owner
      }
      env {
        name  = "SCHEMA_REPO_NAME"
        value = var.schema_repo_name
      }
      env {
        name  = "SCHEMA_REPO_PATH"
        value = var.schema_repo_path
      }
      env {
        name  = "SCHEMA_REPO_DEFAULT_BRANCH"
        value = var.schema_repo_branch
      }
      env {
        name  = "ALLOW_SAVE_TO_DEFAULT_BRANCH"
        value = var.allow_save_to_default_branch ? "true" : "false"
      }
      # Validator endpoint, for the Workspaces page and the health check. Each is set only when configured.
      dynamic "env" {
        for_each = var.validator_gateway_host != "" ? [1] : []
        content {
          name  = "VALIDATOR_GATEWAY_HOST"
          value = var.validator_gateway_host
        }
      }
      # The key comes from Secret Manager (validator_api_key_secret.tf), pinned to one version.
      dynamic "env" {
        for_each = local.validator_api_key_enabled ? [1] : []
        content {
          name = "VALIDATOR_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.validator_api_key[0].secret_id
              version = google_secret_manager_secret_version.validator_api_key[0].version
            }
          }
        }
      }
      dynamic "env" {
        for_each = var.validator_api_key_uid != "" ? [1] : []
        content {
          name  = "VALIDATOR_API_KEY_UID"
          value = var.validator_api_key_uid
        }
      }
      # Access control. IAP_AUDIENCE is always set, so that turning enforcement on is one variable.
      env {
        name  = "ACCESS_CONTROL"
        value = var.access_control
      }
      dynamic "env" {
        for_each = length(var.break_glass_admins) > 0 ? [1] : []
        content {
          name  = "BREAK_GLASS_ADMINS"
          value = join(",", var.break_glass_admins)
        }
      }
      env {
        name  = "IAP_AUDIENCE"
        value = local.iap_audience
      }
    }
  }
}



# Reserved Global static IP
resource "google_compute_global_address" "streamlit_lb_ip" {
  count = var.use_classic_load_balancer ? 1 : 0
  name  = "event-validator-lb-ip"
}

# Serverless NEG (Network Endpoint Group) points to Cloud Run
resource "google_compute_region_network_endpoint_group" "streamlit_neg" {
  count                 = var.use_classic_load_balancer ? 1 : 0
  name                  = "streamlit-neg"
  network_endpoint_type = "SERVERLESS"
  region                = var.region
  cloud_run {
    service = local.ui_service_name
  }
}

# Backend Service with IAP
resource "google_compute_backend_service" "streamlit_backend" {
  count                 = var.use_classic_load_balancer ? 1 : 0
  name                  = "streamlit-backend-service"
  protocol              = "HTTPS"
  load_balancing_scheme = "EXTERNAL_MANAGED"

  backend {
    group = google_compute_region_network_endpoint_group.streamlit_neg[0].id
  }

  iap {
    enabled              = true
    oauth2_client_id     = var.iap_client_id
    oauth2_client_secret = var.iap_client_secret
  }
}

# URL Map
resource "google_compute_url_map" "streamlit_lb_url_map" {
  count           = var.use_classic_load_balancer ? 1 : 0
  name            = "streamlit-url-map"
  default_service = google_compute_backend_service.streamlit_backend[0].id
}

# Managed SSL Certificate (Requires a domain)
# We use [IP].sslip.io for easy automation
resource "google_compute_managed_ssl_certificate" "streamlit_cert" {
  count = var.use_classic_load_balancer ? 1 : 0
  name  = "streamlit-ssl-cert"
  managed {
    domains = ["${google_compute_global_address.streamlit_lb_ip[0].address}.sslip.io"]
  }
}

# HTTPS Proxy
resource "google_compute_target_https_proxy" "streamlit_https_proxy" {
  count            = var.use_classic_load_balancer ? 1 : 0
  name             = "streamlit-https-proxy"
  url_map          = google_compute_url_map.streamlit_lb_url_map[0].id
  ssl_certificates = [google_compute_managed_ssl_certificate.streamlit_cert[0].id]
}

# Global Forwarding Rule
resource "google_compute_global_forwarding_rule" "streamlit_forwarding_rule" {
  count                 = var.use_classic_load_balancer ? 1 : 0
  name                  = "streamlit-forwarding-rule"
  target                = google_compute_target_https_proxy.streamlit_https_proxy[0].id
  port_range            = "443"
  ip_address            = google_compute_global_address.streamlit_lb_ip[0].address
  load_balancing_scheme = "EXTERNAL_MANAGED"
}

# 4. IAP Access Control

# Allow specific users to access through IAP at the Backend Service level
resource "google_iap_web_backend_service_iam_binding" "iap_access_lb" {
  count               = var.use_classic_load_balancer ? 1 : 0
  project             = var.project_id
  web_backend_service = google_compute_backend_service.streamlit_backend[0].name
  role                = "roles/iap.httpsResourceAccessor"
  members             = var.authorized_users
}

# Ensure Cloud Run service is accessible from the LB
resource "google_cloud_run_v2_service_iam_member" "lb_access" {
  count    = var.use_classic_load_balancer ? 1 : 0
  location = google_cloud_run_v2_service.streamlit_ui.location
  name     = google_cloud_run_v2_service.streamlit_ui.name
  role     = "roles/run.invoker"
  member   = "allUsers" # Limited by IAP at the LB level
}
