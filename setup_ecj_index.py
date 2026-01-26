#!/usr/bin/env python3
"""
Setup script for ECJ Local Search Index.

This script downloads ECJ customs rulings and builds a searchable
vector index using OpenAI embeddings.

Usage:
    # Full build (all customs cases, ~1700 cases)
    python setup_ecj_index.py

    # Test build (first 10 cases only)
    python setup_ecj_index.py --test

    # Incremental update (add new cases since last build)
    python setup_ecj_index.py --update

    # Check status
    python setup_ecj_index.py --status
"""

import asyncio
import argparse
import logging
import sys
from pathlib import Path

# Add src to path for development
sys.path.insert(0, str(Path(__file__).parent / "src"))

from customs_assistant.classification.ecj_local_search import ECJLocalSearch


async def main():
    parser = argparse.ArgumentParser(
        description="Setup ECJ Local Search Index",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    python setup_ecj_index.py              # Full build
    python setup_ecj_index.py --test       # Build with 10 cases (for testing)
    python setup_ecj_index.py --update     # Add new cases only
    python setup_ecj_index.py --status     # Show current index status
        """
    )
    
    parser.add_argument(
        "--test",
        action="store_true",
        help="Test mode: only fetch 10 cases"
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Incremental update: only add new cases"
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show index status and exit"
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Limit number of cases to process"
    )
    parser.add_argument(
        "--data-dir",
        type=str,
        help="Custom data directory for the index"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Verbose output"
    )
    
    args = parser.parse_args()
    
    # Configure logging
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s - %(levelname)s - %(message)s'
    )
    
    # Initialize searcher
    data_dir = Path(args.data_dir) if args.data_dir else None
    searcher = ECJLocalSearch(data_dir=data_dir)
    
    if args.status:
        stats = searcher.get_stats()
        if stats["status"] == "no_index":
            print("❌ No index found. Run 'python setup_ecj_index.py' to build.")
        else:
            print("✅ ECJ Index Status:")
            print(f"   Cases indexed: {stats['num_cases']}")
            print(f"   Created: {stats['created_at']}")
            print(f"   Model: {stats['embedding_model']}")
            print(f"   Location: {stats['data_dir']}")
        return
    
    # Determine limit
    limit = args.limit
    if args.test and not limit:
        limit = 10
    
    print("=" * 60)
    print("ECJ Local Search Index Builder")
    print("=" * 60)
    print()
    
    if limit:
        print(f"Mode: {'Test' if args.test else 'Limited'} ({limit} cases)")
    elif args.update:
        print("Mode: Incremental update")
    else:
        print("Mode: Full build (this may take 10-30 minutes)")
    
    print()
    print("This will:")
    print("  1. Query EUR-Lex SPARQL for ECJ customs tariff cases")
    print("  2. Download ruling text for each case")
    print("  3. Generate OpenAI embeddings (~$0.04 for full build)")
    print()
    
    # Check for API key
    import os
    if not os.getenv("OPENAI_API_KEY"):
        print("❌ Error: OPENAI_API_KEY environment variable not set")
        print("   Set it with: export OPENAI_API_KEY='your-key-here'")
        sys.exit(1)
    
    print("Starting index build...")
    print()
    
    try:
        count = await searcher.build_index(
            limit=limit,
            skip_existing=args.update or not args.test,
        )
        
        print()
        print("=" * 60)
        print(f"✅ Done! Added {count} cases to index.")
        
        stats = searcher.get_stats()
        print(f"   Total cases: {stats['num_cases']}")
        print(f"   Index location: {stats['data_dir']}")
        print()
        print("To search the index:")
        print("   python -m customs_assistant.classification.ecj_local_search --search 'frozen beef'")
        print()
        
    except Exception as e:
        print(f"❌ Error: {e}")
        logging.exception("Build failed")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
