"""
Vector storage and embedding module.
Handles text embedding, vector storage with ChromaDB, and similarity search.
"""

import os
import uuid
import logging
from typing import List, Dict, Optional

logger = logging.getLogger(__name__)


class VectorStore:
    """Local vector store using ChromaDB with sentence-transformers embeddings."""
    
    def __init__(self, persist_dir="data/vectorstore", model_name="all-MiniLM-L6-v2"):
        self.persist_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), persist_dir)
        self.model_name = model_name
        self.embeddings = None
        self.chroma_collection = None
        
        os.makedirs(self.persist_dir, exist_ok=True)
    
    def _load_embeddings(self):
        """Lazy-load the embedding model."""
        if self.embeddings is None:
            logger.info(f"Loading embedding model: {self.model_name}")
            from sentence_transformers import SentenceTransformer
            self.embeddings = SentenceTransformer(self.model_name)
            logger.info("Embedding model loaded successfully")
        return self.embeddings
    
    def _get_collection(self, collection_name="gdrive_docs"):
        """Get or create the ChromaDB collection."""
        if self.chroma_collection is None:
            import chromadb
            
            client = chromadb.PersistentClient(path=self.persist_dir)
            
            # Try to get existing collection, or create new one
            try:
                self.chroma_collection = client.get_or_create_collection(
                    name=collection_name,
                    metadata={"hnsw:space": "cosine"},
                )
            except Exception as e:
                logger.warning(f"Could not load existing collection, creating new: {e}")
                self.chroma_collection = client.create_collection(
                    name=collection_name,
                    metadata={"hnsw:space": "cosine"},
                )
            
            count = self.chroma_collection.count()
            logger.info(f"Collection '{collection_name}' ready with {count} documents")
        
        return self.chroma_collection
    
    def embed_text(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for a list of texts."""
        model = self._load_embeddings()
        embeddings = model.encode(texts, batch_size=32, show_progress_bar=False)
        return embeddings.tolist()
    
    def add_documents(self, chunks: List[Dict], collection_name="gdrive_docs") -> int:
        """
        Add document chunks to the vector store.
        
        Args:
            chunks: List of dicts with 'text' and 'metadata' keys
            collection_name: Name of the ChromaDB collection
        
        Returns:
            Number of chunks added
        """
        if not chunks:
            return 0
        
        collection = self._get_collection(collection_name)
        
        texts = [c["text"] for c in chunks]
        metadatas = [c.get("metadata", {}) for c in chunks]
        
        # Generate unique IDs
        ids = [f"{m.get('source_file', 'unknown')}_{m.get('chunk_index', i)}" 
               for i, m in enumerate(metadatas)]
        # Ensure unique IDs
        seen = set()
        unique_ids = []
        for did in ids:
            if did not in seen:
                seen.add(did)
                unique_ids.append(did)
            else:
                unique_ids.append(f"{did}_{uuid.uuid4().hex[:8]}")
        
        # Generate embeddings
        logger.info(f"Generating embeddings for {len(texts)} chunks...")
        embeddings = self.embed_text(texts)
        
        # Upsert into ChromaDB
        collection.upsert(
            ids=unique_ids,
            embeddings=embeddings,
            documents=texts,
            metadatas=metadatas,
        )
        
        logger.info(f"Added/updated {len(unique_ids)} chunks to vector store")
        return len(unique_ids)
    
    def search(self, query: str, top_k=5, collection_name="gdrive_docs", 
               where_filter: Optional[Dict] = None) -> List[Dict]:
        """
        Search for similar documents.
        
        Args:
            query: Search query text
            top_k: Number of results to return
            collection_name: Collection to search
            where_filter: Optional metadata filter (e.g., {"source_file": "report.pdf"})
        
        Returns:
            List of dicts with 'text', 'metadata', 'distance' keys
        """
        collection = self._get_collection(collection_name)
        
        # Embed the query
        query_embedding = self.embed_text([query])[0]
        
        results = collection.query(
            query_embeddings=[query_embedding],
            n_results=min(top_k, max(1, collection.count())),
            where=where_filter,
            include=["documents", "metadatas", "distances"],
        )
        
        formatted = []
        for i in range(len(results["documents"][0])):
            formatted.append({
                "text": results["documents"][0][i],
                "metadata": results["metadatas"][0][i],
                "distance": results["distances"][0][i],
                "score": 1 - results["distances"][0][i],  # Convert distance to similarity
            })
        
        return formatted
    
    def delete_by_file(self, file_id: str, collection_name="gdrive_docs"):
        """Delete all chunks from a specific file."""
        collection = self._get_collection(collection_name)
        
        # Get IDs to delete
        results = collection.get(
            where={"source_file": file_id},
            include=[],
        )
        
        if results["ids"]:
            collection.delete(ids=results["ids"])
            logger.info(f"Deleted {len(results['ids'])} chunks for file {file_id}")
    
    def get_stats(self, collection_name="gdrive_docs") -> Dict:
        """Get statistics about the vector store."""
        collection = self._get_collection(collection_name)
        
        count = collection.count()
        return {
            "total_chunks": count,
            "persist_dir": self.persist_dir,
            "model": self.model_name,
        }
    
    def list_sources(self, collection_name="gdrive_docs") -> List[str]:
        """List all unique source files in the vector store."""
        collection = self._get_collection(collection_name)
        
        if collection.count() == 0:
            return []
        
        # Get all metadata
        results = collection.get(include=["metadatas"])
        sources = set()
        for meta in results.get("metadatas", []):
            if "source_file" in meta:
                sources.add(meta["source_file"])
        
        return sorted(sources)
    
    def clear(self, collection_name="gdrive_docs"):
        """Clear all documents from the vector store."""
        collection = self._get_collection(collection_name)
        if collection.count() > 0:
            collection.delete()
            logger.info("Vector store cleared")
