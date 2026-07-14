"""
Document parsing and chunking module.
Handles PDF, DOCX, TXT, CSV, MD files and extracts text content.
"""

import os
import re
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def extract_text(file_path, file_name=""):
    """Extract text from a document based on its extension."""
    ext = Path(file_path).suffix.lower()
    
    handlers = {
        ".pdf": extract_pdf,
        ".docx": extract_docx,
        ".txt": extract_txt,
        ".md": extract_txt,
        ".csv": extract_csv,
        ".json": extract_txt,
        ".xml": extract_txt,
        ".html": extract_html,
    }
    
    handler = handlers.get(ext)
    if not handler:
        logger.warning(f"No handler for extension {ext}, trying as text")
        return extract_txt(file_path)
    
    try:
        return handler(file_path)
    except Exception as e:
        logger.error(f"Error extracting text from {file_name}: {e}")
        # Fallback to raw text
        try:
            return extract_txt(file_path)
        except:
            return ""


def extract_pdf(file_path):
    """Extract text from PDF using multiple strategies."""
    # Try PyPDF2 first (fastest)
    try:
        from PyPDF2 import PdfReader
        reader = PdfReader(file_path)
        text = ""
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n\n"
        if text.strip():
            return clean_text(text)
    except Exception as e:
        logger.debug(f"PyPDF2 extraction failed: {e}")
    
    # Try pypdf as fallback
    try:
        import pypdf
        reader = pypdf.PdfReader(file_path)
        text = ""
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n\n"
        if text.strip():
            return clean_text(text)
    except Exception as e:
        logger.debug(f"pypdf extraction failed: {e}")
    
    # Try unstructured as last resort
    try:
        from unstructured.partition.pdf import partition_pdf
        elements = partition_pdf(filename=file_path)
        text = "\n\n".join([str(el) for el in elements])
        return clean_text(text)
    except Exception as e:
        logger.error(f"All PDF extraction methods failed: {e}")
        return ""


def extract_docx(file_path):
    """Extract text from DOCX files."""
    try:
        import docx
        doc = docx.Document(file_path)
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        
        # Also extract tables
        table_texts = []
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text for cell in row.cells]
                table_texts.append("\t".join(cells))
        
        all_text = "\n".join(paragraphs)
        if table_texts:
            all_text += "\n\n--- Tables ---\n" + "\n".join(table_texts)
        
        return clean_text(all_text)
    except Exception as e:
        logger.error(f"DOCX extraction failed: {e}")
        return ""


def extract_txt(file_path):
    """Extract text from plain text files."""
    encodings = ["utf-8", "latin-1", "cp1252"]
    for enc in encodings:
        try:
            with open(file_path, "r", encoding=enc) as f:
                return clean_text(f.read())
        except (UnicodeDecodeError, UnicodeError):
            continue
    return ""


def extract_csv(file_path):
    """Extract text from CSV files."""
    import csv
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)
        
        if not rows:
            return ""
        
        # Format as readable text
        lines = []
        for i, row in enumerate(rows):
            if i == 0:
                lines.append("|| ".join(row))
                lines.append("---")
            else:
                lines.append(" | ".join(row))
        
        return clean_text("\n".join(lines))
    except Exception as e:
        logger.error(f"CSV extraction failed: {e}")
        return ""


def extract_html(file_path):
    """Extract text from HTML files."""
    try:
        from unstructured.partition.html import partition_html
        elements = partition_html(filename=file_path)
        text = "\n\n".join([str(el) for el in elements])
        return clean_text(text)
    except:
        return extract_txt(file_path)


def clean_text(text):
    """Clean and normalize extracted text."""
    if not text:
        return ""
    
    # Normalize whitespace
    text = re.sub(r"[\r\n]+", "\n", text)
    text = re.sub(r" {2,}", " ", text)
    text = text.strip()
    
    # Remove very short lines that are likely artifacts
    lines = text.split("\n")
    cleaned_lines = [line for line in lines if len(line.strip()) > 2]
    
    return "\n".join(cleaned_lines)


def chunk_text(text, chunk_size=500, overlap=50):
    """Split text into overlapping chunks for embedding."""
    if not text or not text.strip():
        return []
    
    chunks = []
    sentences = re.split(r"(?<=[.!?])\s+", text)
    
    current_chunk = ""
    current_sentences = []
    
    for sentence in sentences:
        candidate = current_chunk + (" " if current_chunk else "") + sentence
        if len(candidate) > chunk_size and current_chunk:
            chunks.append(current_chunk.strip())
            # Start new chunk with overlap
            overlap_text = " ".join(current_sentences[-3:]) if len(current_sentences) >= 3 else current_chunk
            # Find where the overlap text starts in the original chunk
            overlap_start = max(0, len(current_chunk) - len(overlap_text))
            current_chunk = current_chunk[overlap_start:] if overlap_start < len(current_chunk) else ""
            current_sentences = current_sentences[-3:] if len(current_sentences) >= 3 else []
        
        current_chunk = current_chunk + (" " if current_chunk else "") + sentence
        current_sentences.append(sentence)
    
    # Add final chunk
    if current_chunk.strip():
        chunks.append(current_chunk.strip())
    
    return [c for c in chunks if len(c.strip()) > 10]


def create_chunks_with_metadata(text, file_name="", file_id="", metadata=None):
    """Create chunks with metadata for vector storage."""
    raw_chunks = chunk_text(text)
    
    chunks = []
    for i, ct in enumerate(raw_chunks):
        chunk = {
            "text": ct,
            "metadata": {
                "source_file": file_name,
                "file_id": file_id,
                "chunk_index": i,
                "total_chunks": len(raw_chunks),
                **(metadata or {}),
            }
        }
        chunks.append(chunk)
    
    return chunks
