"""
Setup script to copy data from existing repos into the unified structure.

Run with:
    python setup_data.py
"""

import shutil
from pathlib import Path


def setup_data():
    """Copy data files from existing repos."""
    
    # Paths
    e2e_root = Path(__file__).parent
    data_dir = e2e_root / "src" / "customs_assistant" / "data"
    
    # Source paths (adjust if your repos are in different locations)
    hs_customs_root = e2e_root.parent / "harmonized-customs" / "Classifier_v2_OPUS_4_5"
    origin_root = e2e_root.parent / "origin_goods"
    
    print("Setting up data directories...")
    
    # Create directories
    (data_dir / "hs_notes").mkdir(parents=True, exist_ok=True)
    (data_dir / "cn_notes").mkdir(parents=True, exist_ok=True)
    (data_dir / "origin_rules").mkdir(parents=True, exist_ok=True)
    
    # Copy HS explanatory notes
    hs_source = hs_customs_root / "HS_expl_notes" / "parser" / "customs_hierarchy.json"
    hs_dest = data_dir / "hs_notes" / "customs_hierarchy.json"
    if hs_source.exists():
        print(f"Copying HS notes: {hs_source}")
        shutil.copy(hs_source, hs_dest)
    else:
        print(f"⚠️  HS notes not found at: {hs_source}")
    
    # Copy CN explanatory notes
    cn_source = hs_customs_root / "CN_expl_notes" / "cn_notes_parsed.json"
    cn_dest = data_dir / "cn_notes" / "cn_notes_parsed.json"
    if cn_source.exists():
        print(f"Copying CN notes: {cn_source}")
        shutil.copy(cn_source, cn_dest)
    else:
        print(f"⚠️  CN notes not found at: {cn_source}")
    
    # Copy origin database
    origin_db_source = origin_root / "origin.db"
    origin_db_dest = data_dir / "origin_rules" / "origin.db"
    if origin_db_source.exists():
        print(f"Copying origin DB: {origin_db_source}")
        shutil.copy(origin_db_source, origin_db_dest)
    else:
        # Try alternate location
        alt_source = origin_root / "src" / "origin_goods" / "origin.db"
        if alt_source.exists():
            print(f"Copying origin DB: {alt_source}")
            shutil.copy(alt_source, origin_db_dest)
        else:
            print(f"⚠️  Origin DB not found")
    
    # Copy ChromaDB if exists
    chroma_source = origin_root / "chroma_db"
    chroma_dest = data_dir / "origin_rules" / "chroma_db"
    if chroma_source.exists():
        print(f"Copying ChromaDB: {chroma_source}")
        if chroma_dest.exists():
            shutil.rmtree(chroma_dest)
        shutil.copytree(chroma_source, chroma_dest)
    else:
        print(f"⚠️  ChromaDB not found at: {chroma_source}")
    
    print("\n✅ Data setup complete!")
    print(f"   Data directory: {data_dir}")


if __name__ == "__main__":
    setup_data()
