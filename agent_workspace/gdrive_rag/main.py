#!/usr/bin/env python3
"""
CarrierTech Google Drive RAG System
====================================
CLI interface for syncing Google Drive files and querying the knowledge base.

Usage:
    python main.py sync                    # Sync all files from Google Drive
    python main.py sync --folder <id>      # Sync a specific folder
    python main.py query "your question"   # Query the knowledge base
    python main.py stats                   # Show system statistics
    python main.py sources                 # List indexed sources
    python main.py clear                   # Clear all vector data
    python main.py watch                   # Continuous sync mode
"""

import sys
import os
import time
import argparse
import logging

# Add current dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_engine import SyncEngine, setup_logging

logger = logging.getLogger(__name__)


def cmd_sync(args):
    """Run a one-time sync."""
    engine = SyncEngine()
    
    folder_id = args.folder if hasattr(args, 'folder') and args.folder else None
    
    print("\n🔄 Starting Google Drive sync...")
    stats = engine.sync(folder_id=folder_id)
    
    print(f"\n{'='*50}")
    print(f"📊 Sync Results:")
    print(f"{'='*50}")
    print(f"  Total files found:   {stats['total_files']}")
    print(f"  New files indexed:   {stats['new_files']}")
    print(f"  Updated files:       {stats['updated_files']}")
    print(f"  Skipped (unchanged): {stats['skipped_files']}")
    print(f"  Chunks added:        {stats['chunks_added']}")
    
    if stats.get("errors"):
        print(f"\n  ⚠️  Errors ({len(stats['errors'])}):")
        for err in stats["errors"]:
            print(f"    - {err['file']}: {err['error']}")
    
    if stats.get("auth_error"):
        print(f"\n  🔑 Auth Error: {stats['auth_error']}")
        print("\n  To fix this:")
        print("  1. Download credentials from Google Cloud Console")
        print("  2. Save as config/credentials.json")
        print("  3. Or set GOOGLE_SERVICE_ACCOUNT_KEY env var")
    
    return stats


def cmd_query(args):
    """Query the knowledge base."""
    engine = SyncEngine()
    question = args.question
    
    print(f"\n🔍 Querying: \"{question}\"")
    results = engine.query(question, top_k=args.top_k)
    
    if not results:
        print("  No results found. Have you synced any files yet?")
        return
    
    print(f"\nFound {len(results)} relevant chunks:\n")
    for i, result in enumerate(results, 1):
        source = result["metadata"].get("source_file", "Unknown")
        score = result.get("score", 0)
        text = result["text"][:300]
        
        print(f"  --- Result {i} (similarity: {score:.2%}) ---")
        print(f"  Source: {source}")
        print(f"  Content: {text}...")
        print()


def cmd_stats(args):
    """Show system statistics."""
    engine = SyncEngine()
    stats = engine.get_stats()
    
    print("\n📊 RAG System Statistics:")
    print("=" * 50)
    print(f"  Total chunks in store: {stats['total_chunks']}")
    print(f"  Unique sources:        {stats['unique_sources']}")
    print(f"  Embedding model:       {stats['model']}")
    print(f"  Last sync:             {stats.get('last_sync', 'Never')}")
    print(f"  Tracked files:         {stats.get('total_tracked_files', 0)}")
    
    if stats.get("sources"):
        print(f"\n  Indexed sources:")
        for src in stats["sources"]:
            print(f"    - {src}")


def cmd_sources(args):
    """List indexed sources."""
    engine = SyncEngine()
    sources = engine.vector_store.list_sources()
    
    if not sources:
        print("\nNo sources indexed yet. Run 'python main.py sync' first.")
        return
    
    print(f"\n📁 Indexed Sources ({len(sources)}):")
    for src in sources:
        print(f"  - {src}")


def cmd_clear(args):
    """Clear all vector data."""
    confirm = input("\n⚠️  This will delete all indexed data. Are you sure? (y/N): ")
    if confirm.lower() == "y":
        engine = SyncEngine()
        engine.vector_store.clear()
        print("✅ Vector store cleared.")
    else:
        print("Cancelled.")


def cmd_watch(args):
    """Continuous sync mode."""
    interval = args.interval or 30
    
    print(f"\n👁️  Watch mode: checking for changes every {interval} minutes")
    print("Press Ctrl+C to stop\n")
    
    while True:
        try:
            stats = cmd_sync(type('obj', (object,), {'folder': None, 'question': '', 'top_k': 5})())
            print(f"\n⏳ Next sync in {interval} minutes...\n")
            time.sleep(interval * 60)
        except KeyboardInterrupt:
            print("\nStopping watch mode.")
            break


def cmd_setup(args):
    """Run initial OAuth setup and verify connection."""
    from drive_sync import get_credentials, get_drive_service
    
    print("\n🔑 Setting up Google Drive authentication...")
    try:
        creds = get_credentials()
        print("✅ Credentials obtained.")
        
        service = get_drive_service()
        # Test the connection
        about = service.about().get(fields="user").execute()
        user_email = about.get("user", {}).get("emailAddress", "unknown")
        print(f"✅ Connected as: {user_email}")
        print("\nSetup complete! You can now run:")
        print("  python main.py sync     # Sync files from Drive")
        print("  python main.py query \"your question\"   # Search your documents")
    except Exception as e:
        print(f"❌ Setup failed: {e}")
        return


def main():
    parser = argparse.ArgumentParser(
        description="CarrierTech Google Drive RAG System",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py sync                          Sync all files from Drive root
  python main.py sync --folder 1a2B3c4D5e     Sync a specific folder
  python main.py query "What is our pricing?"  Search your documents
  python main.py stats                         Show system statistics
        """
    )
    
    subparsers = parser.add_subparsers(dest="command", help="Available commands")
    
    # Sync command
    sync_parser = subparsers.add_parser("sync", help="Sync files from Google Drive")
    sync_parser.add_argument("--folder", type=str, help="Google Drive folder ID to sync")
    
    # Query command
    query_parser = subparsers.add_parser("query", help="Query the knowledge base")
    query_parser.add_argument("question", type=str, help="Your question")
    query_parser.add_argument("--top_k", type=int, default=5, help="Number of results (default: 5)")
    
    # Stats command
    subparsers.add_parser("stats", help="Show system statistics")
    
    # Sources command
    subparsers.add_parser("sources", help="List indexed sources")
    
    # Clear command
    subparsers.add_parser("clear", help="Clear all vector data")
    
    # Watch command
    watch_parser = subparsers.add_parser("watch", help="Continuous sync mode")
    watch_parser.add_argument("--interval", type=int, default=30, help="Sync interval in minutes (default: 30)")
    
    # Setup command
    setup_parser = subparsers.add_parser("setup", help="Run OAuth setup and verify connection")
    
    args = parser.parse_args()
    
    if not args.command:
        parser.print_help()
        return
    
    # Setup logging
    setup_logging()
    
    commands = {
        "setup": cmd_setup,
        "sync": cmd_sync,
        "query": cmd_query,
        "stats": cmd_stats,
        "sources": cmd_sources,
        "clear": cmd_clear,
        "watch": cmd_watch,
    }
    
    handler = commands.get(args.command)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
