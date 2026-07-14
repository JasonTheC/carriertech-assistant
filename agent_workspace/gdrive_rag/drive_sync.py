"""
Google Drive authentication and file sync module.
Handles OAuth2 credentials, Drive API access, and file change detection.
"""

import os
import io
import json
import pickle
import logging
from datetime import datetime, timezone
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
from google.auth.exceptions import RefreshError

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
]

CREDENTIALS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "credentials.json")
TOKEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "token.pkl")


def get_credentials():
    """Get Google Drive API credentials, prompting for OAuth if needed."""
    creds = None

    # Check for saved token
    if os.path.exists(TOKEN_PATH):
        try:
            with open(TOKEN_PATH, "rb") as f:
                creds = pickle.load(f)
            if creds and creds.valid:
                return creds
            if creds and not creds.valid and creds.expired and creds.refresh_token:
                creds.refresh(Request())
                save_token(creds)
                return creds
        except Exception as e:
            logger.warning(f"Failed to load saved token: {e}")

    # Check for service account or installed app credentials
    if os.path.exists(CREDENTIALS_PATH):
        with open(CREDENTIALS_PATH, "r") as f:
            cred_data = json.load(f)

        # Service account flow (headless/server)
        if "project_id" in cred_data or "client_email" in cred_data:
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_file(
                CREDENTIALS_PATH, scopes=SCOPES
            )
            return creds

        # Installed app flow (interactive - needs browser)
        print("\n=== Google Drive OAuth Setup Required ===")
        print("Opening browser for authentication...")
        flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
        creds = flow.run_local_server(port=0)
        save_token(creds)
        print("Authentication successful!")
        return creds

    # Fallback: use environment variables or application default
    from google.oauth2 import service_account
    service_account_path = os.environ.get("GOOGLE_SERVICE_ACCOUNT_KEY")
    if service_account_path and os.path.exists(service_account_path):
        creds = service_account.Credentials.from_service_account_file(
            service_account_path, scopes=SCOPES
        )
        return creds

    raise FileNotFoundError(
        "No credentials found. Please place a 'credentials.json' file in the config/ folder.\n"
        "Download from: https://console.cloud.google.com/apis/credentials\n"
        "Or set GOOGLE_SERVICE_ACCOUNT_KEY environment variable."
    )


def save_token(creds):
    """Save OAuth token to disk."""
    os.makedirs(os.path.dirname(TOKEN_PATH), exist_ok=True)
    with open(TOKEN_PATH, "wb") as f:
        pickle.dump(creds, f)


def get_drive_service():
    """Get an authenticated Google Drive API service object."""
    creds = get_credentials()
    return build("drive", "v3", credentials=creds)


def list_files(service, folder_id=None, page_size=100):
    """List files in a folder (or root if no folder specified)."""
    results = []
    query = "mimeType != 'application/vnd.google-apps.folder' and trashed = false"

    if folder_id:
        query += f" and '{folder_id}' in parents"
    else:
        query += " and trashed = false"

    page_token = None
    while True:
        response = service.files().list(
            q=query,
            pageSize=page_size,
            fields="nextPageToken, files(id, name, mimeType, modifiedTime, size, parents)",
            pageToken=page_token,
        ).execute()

        items = response.get("files", [])
        results.extend(items)

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return results


def list_folders(service, folder_id=None):
    """List folders in a given folder or root."""
    query = "mimeType = 'application/vnd.google-apps.folder' and trashed = false"

    if folder_id:
        query += f" and '{folder_id}' in parents"

    results = []
    page_token = None
    while True:
        response = service.files().list(
            q=query,
            pageSize=100,
            fields="nextPageToken, files(id, name, modifiedTime, parents)",
            pageToken=page_token,
        ).execute()

        results.extend(response.get("files", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return results


def _download_with_downloader(request):
    """Helper: download media from a Google API request using MediaIoBaseDownload.

    The correct API is downloader.next_chunk() -- no arguments, returns (status, done).
    """
    fh = io.BytesIO()
    downloader = MediaIoBaseDownload(fh, request)
    done = False
    while not done:
        try:
            _, done = downloader.next_chunk()
        except StopIteration:
            # Some edge-cases raise StopIteration instead of setting done=True
            break
    fh.seek(0)
    return fh.read()


def download_file(service, file_id):
    """Download a file from Google Drive.

    Returns:
        tuple: (file_data_bytes, file_name) or (None, None) if unsupported/skipped.
    """
    # Get file metadata
    file_metadata = service.files().get(
        fileId=file_id, fields="name, mimeType"
    ).execute()

    mime_type = file_metadata.get("mimeType", "")
    file_name = file_metadata.get("name", "unknown")

    logger.info(f"Downloading: {file_name} ({mime_type})")

    # --- Google Workspace types need export ---

    if mime_type == "application/vnd.google-apps.spreadsheet":
        request = service.files().export(
            fileId=file_id,
            mimeType="text/csv",
        )
        data = _download_with_downloader(request)
        return data, file_name

    elif mime_type == "application/vnd.google-apps.document":
        request = service.files().export(
            fileId=file_id,
            mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        data = _download_with_downloader(request)
        return data, file_name

    elif mime_type == "application/vnd.google-apps.presentation":
        logger.info(f"Skipping presentation: {file_name}")
        return None, None

    elif mime_type == "application/vnd.google-apps.folder":
        logger.debug(f"Skipping folder: {file_name}")
        return None, None

    elif mime_type == "application/vnd.google-apps.form":
        logger.info(f"Skipping form: {file_name}")
        return None, None

    else:
        # Regular file download
        request = service.files().get_media(fileId=file_id)
        data = _download_with_downloader(request)
        return data, file_name


def get_file_change_tag(service):
    """Get the current change tag for incremental sync."""
    tag_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", ".change_tag")

    if os.path.exists(tag_path):
        with open(tag_path, "r") as f:
            return f.read().strip()
    return None


def save_change_tag(tag):
    """Save the change tag for incremental sync."""
    tag_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", ".change_tag")
    with open(tag_path, "w") as f:
        f.write(tag)
