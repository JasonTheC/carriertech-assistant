"""
Main sync engine - orchestrates the full pipeline:
1. Connect to Google Drive
2. Detect new/changed files
3. Download and parse them
4. Chunk, embed, and store in vector DB
5. Track what\'s been processed
"""

import os
import json
import hashlib
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from drive_sync import get_drive_service, list_files, download_file
from doc_parser import extract_text, create_chunks_with_metadata
from vector_store import VectorStore

logger = logging.getLogger(__name__)


class SyncEngine:
    """Main sync engine for Google Drive RAG system."""
    
    def __init__(self, config=None):
        self.config = config or {}
        self.base_dir = os.path.dirname(os.path.abspath(__file__))
        self.ingested_dir = os.path.join(self.base_dir, "ingested")
        self.state_file = os.path.join(self.base_dir, "config", ".sync_state.json")
        
        os.makedirs(self.ingested_dir, exist_ok=True)
        os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
        
        # Load state (tracks processed files)
        self.state = self._load_state()
        
        # Initialize vector store
        persist_path = os.path.join(self.base_dir, "data", "vectorstore")
        self.vector_store = VectorStore(persist_dir=persist_path)
    
    def _load_state(self):
        """Load sync state from disk."""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"Failed to load state: {e}")
        return {"processed_files": {}, "last_sync": None}
    
    def _save_state(self):
        """Save sync state to disk."""
        with open(self.state_file, "w") as f:
            json.dump(self.state, f, indent=2, default=str)
    
    def _get_file_hash(self, file_id, modified_time):
        """Generate a unique hash for a file based on ID and modification time."""
        key = f"{file_id}_{modified_time}"
        return hashlib.md5(key.encode()).hexdigest()[:12]
    
    def sync(self, folder_id=None):
        """
        Run a full sync cycle.
        
        Args:
            folder_id: Optional Google Drive folder ID to sync from
        
        Returns:
            dict with sync statistics
        """
        logger.info("=" * 60)
        logger.info(f"Starting sync at {datetime.now().isoformat()}")
        logger.info("=" * 60)
        
        stats = {
            "total_files": 0,
            "new_files": 0,
            "updated_files": 0,
            "skipped_files": 0,
            "errors": [],
            "chunks_added": 0,
        }
        
        try:
            service = get_drive_service()
        except Exception as e:
            logger.error(f"Failed to authenticate with Google Drive: {e}")
            stats["auth_error"] = str(e)
            return stats
        
        # List all files
        files = list_files(service, folder_id=folder_id)
        stats["total_files"] = len(files)
        logger.info(f"Found {len(files)} files to process")
        
        for file_info in files:
            file_id = file_info["id"]
            file_name = file_info["name"]
            modified_time = file_info.get("modifiedTime", "")
            
            try:
                processed = self._process_file(service, file_info)
                
                if processed is None:
                    stats["skipped_files"] += 1
                elif processed.get("is_new"):
                    stats["new_files"] += 1
                    stats["chunks_added"] += processed.get("chunks_added", 0)
                else:
                    stats["updated_files"] += 1
                    stats["chunks_added"] += processed.get("chunks_added", 0)
                    
            except Exception as e:
                logger.error(f"Error processing {file_name}: {e}")
                stats["errors"].append({"file": file_name, "error": str(e)})
        
        self.state["last_sync"] = datetime.now().isoformat()
        self._save_state()
        
        logger.info(f"Sync complete: {stats}")
        return stats
    
    def _process_file(self, service, file_info):
        """Process a single file: download, parse, chunk, embed."""
        file_id = file_info["id"]
        file_name = file_info["name"]
        mime_type = file_info.get("mimeType", "")
        modified_time = file_info.get("modifiedTime", "")
        
        # Check if it\'s a supported type
        ext = Path(file_name).suffix.lower()
        supported_exts = [".pdf", ".docx", ".txt", ".md", ".csv", ".json", ".html"]
        
        # Also handle Google Workspace types
        google_doc_types = {
            "application/vnd.google-apps.document": ".docx",
            "application/vnd.google-apps.spreadsheet": ".csv",
            "application/vnd.google-apps.presentation": None,  # skip slides
        }
        
        is_google_type = mime_type in google_doc_types
        if is_google_type:
            effective_ext = google_doc_types[mime_type]
            if not effective_ext:
                logger.debug(f"Skipping unsupported Google type: {mime_type}")
                return None
        elif ext not in supported_exts:
            logger.debug(f"Skipping unsupported file type: {file_name} ({ext})")
            return None
        
        # Check if we need to reprocess
        current_hash = self._get_file_hash(file_id, modified_time)
        prev_state = self.state["processed_files"].get(file_id)
        
        if prev_state and prev_state.get("hash") == current_hash:
            logger.debug(f"Skipping unchanged: {file_name}")
            return None
        
        # Download the file
        logger.info(f"Downloading: {file_name}")
        file_data, downloaded_name = download_file(service, file_id)
        
        if file_data is None:
            logger.warning(f"Could not download: {file_name}")
            return None
        
        # Determine the effective extension for the temp file
        # For Google Workspace exports, use the mapped extension
        if is_google_type and effective_ext:
            temp_ext = effective_ext
        else:
            temp_ext = ext if ext else ".tmp"
        
        # Save temporarily
        temp_path = os.path.join(self.ingested_dir, f"{file_id}{temp_ext}")
        with open(temp_path, "wb") as f:
            f.write(file_data)
        
        # Extract text
        logger.info(f"Parsing: {file_name}")
        text = extract_text(temp_path, file_name)
        
        if not text or len(text.strip()) < 10:
            logger.warning(f"No meaningful text extracted from: {file_name}")
            return None
        
        logger.info(f"Extracted {len(text)} characters from {file_name}")
        
        # Create chunks with metadata
        chunks = create_chunks_with_metadata(
            text,
            file_name=file_name,
            file_id=file_id,
            metadata={
                "mimeType": mime_type,
                "modifiedTime": modified_time,
                "drive_id": file_id,
            }
        )
        
        if not chunks:
            return None
        
        # Add to vector store
        added = self.vector_store.add_documents(chunks)
        
        # Update state
        self.state["processed_files"][file_id] = {
            "hash": current_hash,
            "name": file_name,
            "modified_time": modified_time,
            "text_length": len(text),
            "chunks": len(chunks),
            "synced_at": datetime.now().isoformat(),
        }
        
        logger.info(f"Processed {file_name}: {len(chunks)} chunks, {added} added to vector store")
        
        return {"is_new": prev_state is None, "chunks_added": added}
    
    def query(self, question: str, top_k=5) -> list:
        """Query the RAG system."""
        return self.vector_store.search(question, top_k=top_k)
    
    def get_stats(self):
        """Get system statistics."""
        vs_stats = self.vector_store.get_stats()
        sources = self.vector_store.list_sources()
        
        return {
            **vs_stats,
            "unique_sources": len(sources),
            "sources": sources,
            "last_sync": self.state.get("last_sync"),
            "total_tracked_files": len(self.state.get("processed_files", {})),
        }


def setup_logging(log_file=None):
    """Configure logging for the application."""
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
    os.makedirs(log_dir, exist_ok=True)
    
    if log_file is None:
        log_file = os.path.join(log_dir, "rag_sync.log")
    
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(log_file, mode="a"),
        ]
    )
