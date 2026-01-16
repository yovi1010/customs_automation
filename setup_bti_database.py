"""
Setup script for BTI database.
Run once to load all CSV files into DuckDB.

Usage:
    python setup_bti_database.py --csv-dir /path/to/bti/csvs
"""

import argparse
import logging
from customs_assistant.classification.bti_loader import BTIDatabase

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

def main():
    parser = argparse.ArgumentParser(description='Load BTI CSV files into DuckDB')
    parser.add_argument('--csv-dir', required=True, help='Directory containing BTI CSV files')
    parser.add_argument('--db-path', default='data/bti.duckdb', help='Path to DuckDB database')
    parser.add_argument('--force-reload', action='store_true', help='Force reload even if table exists')
    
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
    except Exception as e:
        print(f"Error: {e}")
    finally:
        db.close()

if __name__ == '__main__':
    main()
