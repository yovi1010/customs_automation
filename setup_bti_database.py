"""
Setup script for BTI database.
Run once to load all CSV files into DuckDB.

Usage:
    python setup_bti_database.py --csv-dir /path/to/bti/csvs
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.classification.bti_loader import BTIDatabase
from customs_assistant.classification.bti_vector_index import build_bti_vector_index
from customs_assistant.core.config import get_config

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

def main():
    parser = argparse.ArgumentParser(description='Load BTI CSV files into DuckDB')
    parser.add_argument('--csv-dir', required=True, help='Directory containing BTI CSV files')
    parser.add_argument('--db-path', default='data/bti.duckdb', help='Path to DuckDB database')
    parser.add_argument('--force-reload', action='store_true', help='Force reload even if table exists')
    parser.add_argument(
        '--build-vector-index',
        action='store_true',
        help='Build the optional Chroma BTI vector sidecar after loading CSV files',
    )
    parser.add_argument(
        '--vector-index-path',
        default=None,
        help='Optional output path for the BTI vector sidecar',
    )
    parser.add_argument(
        '--replace-vector-index',
        action='store_true',
        help='Replace an existing BTI vector sidecar directory',
    )

    args = parser.parse_args()

    # Initialize and load
    db = BTIDatabase(args.db_path)
    try:
        db.load_csvs(args.csv_dir, force_reload=args.force_reload)

        # Show stats
        stats = db.get_stats()
        print("\n" + "="*50)
        print("BTI Database Statistics:")
        print("="*50)
        print(f"Total decisions:     {stats['total_decisions']:,}")
        print(f"Valid decisions:     {stats['valid_decisions']:,}")
        print(f"Countries:           {stats['countries']}")
        print(f"Unique HS codes:     {stats['unique_codes']:,}")
        print("="*50)
        if args.build_vector_index:
            config = get_config()
            vector_index_path = args.vector_index_path or config.bti_vector_index_path
            result = asyncio.run(
                build_bti_vector_index(
                    args.db_path,
                    vector_index_path,
                    collection_name=config.bti_vector_collection_name,
                    replace=args.replace_vector_index,
                )
            )
            print("\nBTI Vector Index:")
            print(f"Indexed records:     {result.record_count:,}")
            print(f"Index path:          {result.index_path}")
            print(f"Embedding provider:  {result.embedding_provider}")
            print(f"Embedding model:     {result.embedding_model}")
    except Exception as e:
        print(f"Error: {e}")
    finally:
        db.close()

if __name__ == '__main__':
    main()
