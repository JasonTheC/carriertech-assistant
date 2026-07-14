"""
GDrive RAG System - Configuration
"""
import os

WORKSPACE = os.environ.get("WORKSPACE", os.path.dirname(os.path.abspath(__file__)))

# Google Drive
GDRIVE_CREDENTIALS_PATH = os.path.join(WORKSPACE, "service_account.json")
GDRIVE_SCOPE = ["https://www.googleapis.com/auth/drive.readonly"]

# Local storage paths
LOCAL_STORE = os.path.join(WORKSPACE, "local_store")
DOCUMENTS_DIR = os.path.join(LOCAL_STORE, "documents")
INDEXES_DIR = os.path.join(LOCAL_STORE, "indexes")
SYNC_STATE_FILE = os.path.join(LOCAL_STORE, "sync_state.json")

# File sync
SYNCED_FILES = os.path.join(LOCAL_STORE, "synced_files.json")
FOLDER_MAPPING = os.path.join(LOCAL_STORE, "folder_mapping.json")

# Vector DB
CHROMA_PERSIST_DIR = os.path.join(INDEXES_DIR, "chroma_db")
COLLECTION_NAME = "gdrive_docs"

# Embedding model
EMBEDDING_MODEL = "text-embedding-3-small"  # OpenAI model

# Chunking
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200

# Supported file types for ingestion
SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx", ".csv", ".json", ".py", ".js", ".ts", ".html", ".xml", ".yaml", ".yml", ".log"}

# Max file size to download (50MB)
MAX_FILE_SIZE = 50 * 1024 * 1024

os.makedirs(DOCUMENTS_DIR, exist_ok=True)
os.makedirs(INDEXES_DIR, exist_ok=True)
