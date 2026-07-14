# CarrierTech Google Drive RAG System

A local RAG (Retrieval-Augmented Generation) system that indexes your Google Drive files for semantic search.

## Features

- **Automatic sync** from Google Drive (PDFs, DOCX, TXT, CSV, etc.)
- **Incremental sync** - only processes new/changed files
- **Local embeddings** using sentence-transformers (no API keys needed)
- **Persistent vector store** using ChromaDB
- **CLI interface** for sync, query, and management

## Setup

### 1. Google Cloud Console Setup

1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select existing
3. Enable the **Google Drive API**
4. Create **OAuth 2.0 Client ID** credentials (Desktop app type)
5. Download the JSON file
6. Save it as `config/credentials.json` in this directory

**OR** use a service account:
1. Create a service account in Google Cloud Console
2. Download the JSON key file
3. Set the environment variable: `export GOOGLE_SERVICE_ACCOUNT_KEY=/path/to/key.json`
4. Share your Drive folder with the service account email

### 2. First Run

```bash
# Initial sync (will prompt for OAuth if needed)
python main.py sync

# Sync a specific folder
python main.py sync --folder <FOLDER_ID>

# Query your documents
python main.py query "What is our pricing model?"

# Check statistics
python main.py stats

# List indexed sources
python main.py sources

# Continuous sync mode (checks every 30 min)
python main.py watch
```

## Architecture

```
Google Drive → Download → Parse (PDF/DOCX/TXT) → Chunk → Embed → ChromaDB → Query
```

### Components

| Component | Technology | Purpose |
|-----------|------------|---------|
| Auth | google-auth-oauthlib | OAuth2 / Service Account |
| Drive API | google-api-python-client | File listing & download |
| Parsing | PyPDF2, python-docx, unstructured | Text extraction |
| Embeddings | sentence-transformers | Local vector generation |
| Vector Store | ChromaDB | Persistent local vector DB |

### File Structure

```
gdrive_rag/
├── main.py           # CLI entry point
├── drive_sync.py     # Google Drive authentication & file sync
├── doc_parser.py     # Document parsing & text chunking
├── vector_store.py   # Embedding & vector storage
├── sync_engine.py    # Orchestration engine
├── config/
│   └── credentials.json  # Place your Google credentials here
├── data/
│   └── vectorstore/      # ChromaDB persistent storage
├── ingested/             # Temporary downloaded files
└── logs/                 # Sync logs
```

## Configuration

Edit `config/settings.py` to customize:

- `SYNC_INTERVAL_MINUTES` - How often watch mode checks
- `EMBEDDING_MODEL` - Change embedding model (default: all-MiniLM-L6-v2)
- `CHUNK_SIZE` / `CHUNK_OVERLAP` - Text chunking parameters
- `TOP_K` - Number of results per query

## Supported File Types

| Type | Extension | Notes |
|------|-----------|-------|
| PDF | .pdf | Full text extraction |
| Word | .docx | Text + tables |
| Plain text | .txt, .md | Direct read |
| CSV | .csv | Formatted as text |
| Google Docs | N/A | Exported as DOCX |
| Google Sheets | N/A | Exported as CSV |

## Notes

- First sync downloads and processes all files
- Subsequent syncs only process changed files (tracked by modification time)
- Vector store persists on disk between runs
- All processing is local - no data leaves your machine except Google Drive API calls
