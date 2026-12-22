resource "random_id" "bucket_suffix" {
  byte_length = 4
}

resource "google_storage_bucket" "eventvalidatorfunction_bucket" {
  name     = "event_validator_function_source_bucket-${random_id.bucket_suffix.hex}"
  location = var.location
  provider = google

}

resource "google_storage_bucket" "eventvalidator_schemas_bucket" {
  name     = "event_validator_schemas_bucket-${random_id.bucket_suffix.hex}"
  location = var.location
  provider = google
  force_destroy = var.force_destroy_buckets

}

resource "google_storage_bucket_object" "eventvalidatorfunction_object" {
  name   = "cf-${archive_file.function_zip.output_sha}.zip"
  bucket = google_storage_bucket.eventvalidatorfunction_bucket.name
  source = archive_file.function_zip.output_path
  provider = google
}


# 3. Initial Data (GA4 Recommended)

# The sample GA4 schemas and repo.json are no longer Terraform resources: a full apply (or a lost
# state) must never overwrite schemas people have edited. ./seed-samples.sh uploads them once, into
# an installation that has no schemas yet. These blocks only make an existing state forget the old
# resources; destroy = false keeps the objects in the bucket.
removed {
  from = google_storage_bucket_object.initial_schemas
  lifecycle {
    destroy = false
  }
}

removed {
  from = google_storage_bucket_object.ga4_repo_json
  lifecycle {
    destroy = false
  }
}
