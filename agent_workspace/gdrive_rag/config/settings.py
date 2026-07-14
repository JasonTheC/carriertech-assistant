# Google Drive RAG System Configuration

# Google Drive
DRIVE_FOLDER_ID = ""  # Leave empty to sync from root, or set a specific folder ID
SYNC_INTERVAL_MINUTES = 30  # How often to check for new files
FILE_TYPES = [".pdf", ".docx", ".txt", ".md", ".csv", ".pptx", ".xlsx"]

# Embedding Model
EMBEDDING_MODEL = "all-MiniLM-L6-v2"  # Lightweight, fast, good quality
EMBEDDING_DIMENSION = 384

# Chunking
CHUNK_SIZE = 500  # Characters per chunk
CHUNK_OVERLAP = 50  # Overlap between chunks

# Vector Store
VECTORSTORE_PATH = "data/vectorstore"

# Logging
LOG_FILE = "logs/rag_sync.log"

# Query
TOP_K = 5  # Number of chunks to return per query
