from google.cloud import storage, bigquery
from google.oauth2 import service_account
from dotenv import load_dotenv
import json
import os
import streamlit as st
from concurrent.futures import ThreadPoolExecutor
from helpers import audit, authz
from helpers.workspace import folder as workspace_folder, get_current_workspace
load_dotenv()

bucket_name = os.getenv("BUCKET_NAME")
project = os.getenv("GCP_PROJECT")
credentials_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
repo_file_name = os.getenv("REPO_JSON_FILE") or "repo.json"

_bucket_ref = None
_bq_client = None


def get_bucket():
    global _bucket_ref
    if _bucket_ref:
        return _bucket_ref
        
    try:
        # If the env var points to a missing file (like in Cloud Run), 
        # we must unset it so storage.Client() can fall back to IAM/ADC.
        creds_env = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        if creds_env and not os.path.exists(creds_env):
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]

        # storage.Client() automatically handles the fallback:
        # 1. Environment variable (GOOGLE_APPLICATION_CREDENTIALS) - if valid
        # 2. Attached Service Account (Cloud Run / IAM)
        # 3. Local gcloud credentials
        client = storage.Client(project=project)
        _bucket_ref = client.bucket(bucket_name)
    except Exception as e:
        st.error(f"GCP Init Error: {e}")
        print(f"Warning: Could not initialize GCP client: {e}")
        return None
        
    return _bucket_ref

def get_bq_client():
    global _bq_client
    if _bq_client:
        return _bq_client

    try:
        creds_env = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        if creds_env and not os.path.exists(creds_env):
            del os.environ["GOOGLE_APPLICATION_CREDENTIALS"]

        _bq_client = bigquery.Client(project=project)
    except Exception as e:
        st.error(f"BigQuery Init Error: {e}")
        print(f"Warning: Could not initialize BigQuery client: {e}")
        return None
        
    return _bq_client

def _blob_name(name, folder=None):
    """Object name in the bucket: `<name>` for the default workspace (bucket root),
    `<ws>/<name>` otherwise. `folder` must be passed explicitly from worker threads."""
    if folder is None:
        folder = workspace_folder()
    return f"{folder}/{name}" if folder else name


def _write_json(blob, text):
    """Every JSON write of a schema or the registry: signed metadata and an audit line."""
    ok = False
    try:
        blob.metadata = audit.blob_metadata()
        blob.upload_from_string(data=text, content_type='application/json')
        ok = True
    finally:
        audit.log("schema.write", get_current_workspace(), ok, object=blob.name if isinstance(blob.name, str) else None)

from helpers.workspace import WORKSPACE_CHECK_FAILED_MESSAGE, WORKSPACE_DELETED_MESSAGE  # noqa: E402,F401


def deleted_workspace_refusal():
    """Why nothing may be written to the current workspace because it is gone, or None.

    In the bucket a workspace is its folder, so a write from a session that still has a deleted one
    open would create it again. Listed uncached on purpose; a failed listing refuses too."""
    folder = workspace_folder()
    if not folder:
        return None
    try:
        if folder in listWorkspaceFolders():
            return None
    except Exception as e:
        print(f"Could not check that workspace folder {folder} still exists: {e}")
        return WORKSPACE_CHECK_FAILED_MESSAGE
    return WORKSPACE_DELETED_MESSAGE

def uploadJson(data, destination_blob_name, silent=False):
    refusal = authz.write_refusal() or deleted_workspace_refusal()
    if refusal:
        st.session_state.upload_status = False
        st.session_state.upload_error = refusal
        if not silent:
            st.error(refusal)
        return

    bucket = get_bucket()
    if not bucket:
        if not silent:
            st.error("GCP not initialized (check credentials)")
        return

    blob = bucket.blob(_blob_name(destination_blob_name))
    try:
        _write_json(blob, json.dumps(data))
        st.session_state.upload_status = True
    except Exception as e:
        st.session_state.upload_status = False
        st.session_state.upload_error = str(e)
    
    if silent:
        return

    if st.session_state.upload_status:
        st.success("Upload completed successfully!")
        del st.session_state.upload_status
    else:
        st.error(f"Upload failed: {st.session_state.get('upload_error', '')}")
        del st.session_state.upload_status
        st.session_state.pop("upload_error", None)
    return

def listAllSchemas():
    # Raises on failure (like listWorkspaceFolders): a failed listing must not look like "no schemas",
    # or the Builder would let a new schema overwrite a live one.
    bucket = get_bucket()
    if not bucket:
        raise RuntimeError("GCP not initialized (check credentials)")
    folder = workspace_folder()
    if folder:
        prefix = f"{folder}/"
        blobs = bucket.list_blobs(prefix=prefix, delimiter="/")
        names = [blob.name[len(prefix):] for blob in blobs]
    else:
        # Default workspace = bucket root. The delimiter keeps the listing to root objects
        # instead of paging through every workspace folder.
        names = [blob.name for blob in bucket.list_blobs(delimiter="/")]
    return [n for n in names if n.endswith('.json') and '/' not in n]

def listWorkspaceFolders():
    """Top-level folders of the bucket (candidate workspaces; names are validated by the caller)."""
    # Raises on failure: a failed listing must not look like
    # "no workspaces" (the chooser would offer only default and a save could land there).
    bucket = get_bucket()
    if not bucket:
        raise RuntimeError("GCP not initialized (check credentials)")
    blobs = bucket.list_blobs(delimiter="/")
    list(blobs)  # prefixes are filled in while the listing is consumed
    return sorted(p.rstrip("/") for p in blobs.prefixes)

def readSchemaToJson(schema_name, folder=None):
    bucket = get_bucket()
    if not bucket: return {}
    try:
        blob = bucket.blob(_blob_name(schema_name, folder))
        schema_data = json.loads(blob.download_as_string())
        return schema_data
    except Exception as e:
        print(f"Error reading schema {schema_name}: {e}")
        return {}

def read_schemas_parallel(schema_names):
    """
    Reads multiple schemas in parallel using ThreadPoolExecutor.
    Returns a dict { schema_name: schema_data }.
    """
    # Resolve the workspace folder here: worker threads have no session state.
    folder = workspace_folder()
    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(lambda n: readSchemaToJson(n, folder), schema_names))
    
    return dict(zip(schema_names, results))

def readRepoFromJson():
    bucket = get_bucket()
    if not bucket: return {}
    blob = bucket.blob(_blob_name(repo_file_name))

    if not blob.exists():
        if workspace_folder():
            # Reading must not write: a mistyped or unprovisioned workspace would otherwise
            # get a phantom `<ws>/repo.json` in the bucket.
            return {}
        if authz.write_refusal():
            return {}
        _write_json(blob, json.dumps({}))
        st.info(f"Repo file '{repo_file_name}' not found. Created a new one.")
        return {}

    try:
        raw = blob.download_as_string()
        decoded = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        return json.loads(decoded) if decoded.strip() else {}
    except Exception as e:
        st.error(f"Failed to load repo JSON: {e}")
        return {}

def writeRepoToJson(repo_data):
    """False when nothing was written."""
    refusal = authz.write_refusal() or deleted_workspace_refusal()
    if refusal:
        st.error(refusal)
        return False
    bucket = get_bucket()
    if not bucket:
        st.error("GCP not initialized")
        return False
    blob = bucket.blob(_blob_name(repo_file_name))
    try:
        _write_json(blob, json.dumps(repo_data))
        st.success(f"Repository '{repo_file_name}' updated successfully.")
    except Exception as e:
        st.error(f"Failed to write repo JSON: {e}")
        return False
    return True