"""
Compatibility wrapper for building the regulatory content bundle.

Run with:
    python setup_data.py
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT / "src"))

from customs_assistant.core.content.builder import build_content_bundle


def _copy_file_if_distinct(source: Path, destination: Path) -> None:
    """Copy a file unless source and destination already point to the same file.

    Args:
        source: Existing source file path.
        destination: Destination file path.
    """

    if source.resolve() == destination.resolve():
        print(f"Already in place: {destination}")
        return
    shutil.copy(source, destination)


def setup_legacy_data() -> Path:
    """Copy legacy data files from adjacent repos when they are available.

    Returns:
        Data directory used by the unified application.
    """

    # Paths
    e2e_root = ROOT
    data_dir = e2e_root / "src" / "customs_assistant" / "data"

    # Source paths (adjust if your repos are in different locations)
    hs_customs_root = e2e_root.parent / "harmonized-customs" / "Classifier_v2_OPUS_4_5"
    origin_root = e2e_root.parent / "origin_goods"

    print("Setting up legacy data directories...")

    # Create directories
    (data_dir / "hs_notes").mkdir(parents=True, exist_ok=True)
    (data_dir / "cn_notes").mkdir(parents=True, exist_ok=True)
    (data_dir / "origin_rules").mkdir(parents=True, exist_ok=True)
    (data_dir / "taric_cache").mkdir(parents=True, exist_ok=True)

    # Copy HS explanatory notes
    hs_source = hs_customs_root / "HS_expl_notes" / "parser" / "customs_hierarchy.json"
    if not hs_source.exists():
        hs_source = (
            e2e_root.parent
            / "customs_automation"
            / "src"
            / "customs_assistant"
            / "data"
            / "hs_notes"
            / "customs_hierarchy.json"
        )
    hs_dest = data_dir / "hs_notes" / "customs_hierarchy.json"
    if hs_source.exists():
        print(f"Copying HS notes: {hs_source}")
        _copy_file_if_distinct(hs_source, hs_dest)
    else:
        print(f"WARNING: HS notes not found at: {hs_source}")

    # Copy CN explanatory notes
    cn_source = hs_customs_root / "CN_expl_notes" / "cn_notes_parsed.json"
    if not cn_source.exists():
        cn_source = (
            e2e_root.parent
            / "customs_automation"
            / "src"
            / "customs_assistant"
            / "data"
            / "cn_notes"
            / "cn_notes_parsed.json"
        )
    cn_dest = data_dir / "cn_notes" / "cn_notes_parsed.json"
    if cn_source.exists():
        print(f"Copying CN notes: {cn_source}")
        _copy_file_if_distinct(cn_source, cn_dest)
    else:
        print(f"WARNING: CN notes not found at: {cn_source}")

    # Copy origin database
    origin_db_source = origin_root / "origin.db"
    if not origin_db_source.exists():
        origin_db_source = (
            e2e_root.parent
            / "customs_automation"
            / "src"
            / "customs_assistant"
            / "data"
            / "origin_rules"
            / "origin.db"
        )
    origin_db_dest = data_dir / "origin_rules" / "origin.db"
    if origin_db_source.exists():
        print(f"Copying origin DB: {origin_db_source}")
        _copy_file_if_distinct(origin_db_source, origin_db_dest)
    else:
        # Try alternate location
        alt_source = origin_root / "src" / "origin_goods" / "origin.db"
        if alt_source.exists():
            print(f"Copying origin DB: {alt_source}")
            _copy_file_if_distinct(alt_source, origin_db_dest)
        else:
            print("WARNING: Origin DB not found")

    # Copy ChromaDB if exists
    chroma_source = origin_root / "chroma_db"
    chroma_dest = data_dir / "origin_rules" / "chroma_db"
    if chroma_source.exists():
        print(f"Copying ChromaDB: {chroma_source}")
        if chroma_dest.exists():
            shutil.rmtree(chroma_dest)
        shutil.copytree(chroma_source, chroma_dest)
    else:
        print(f"WARNING: ChromaDB not found at: {chroma_source}")

    taric_source = (
        e2e_root.parent
        / "Other"
        / "harmonized-customs"
        / "taric_cache"
        / "processed_taric_data"
        / "level_10.json"
    )
    taric_dest = data_dir / "taric_cache" / "processed_taric_level_10.json"
    if taric_source.exists():
        print(f"Copying TARIC measure cache: {taric_source}")
        _copy_file_if_distinct(taric_source, taric_dest)
    else:
        print(f"WARNING: TARIC measure cache not found at: {taric_source}")

    print("\nLegacy data copy complete.")
    print(f"   Data directory: {data_dir}")
    return data_dir


def setup_data():
    """Build the canonical regulatory content runtime bundle.

    Returns:
        Tuple containing ``content.db`` and ``manifest.json`` paths.
    """

    print(
        "DEPRECATION: setup_data.py is now a compatibility wrapper. "
        "Runtime code uses src/customs_assistant/data/regulatory_content/content.db."
    )
    data_dir = setup_legacy_data()
    db_path, manifest_path = build_content_bundle(legacy_data_dir=data_dir)
    print("\nRegulatory content bundle complete.")
    print(f"   SQLite bundle: {db_path}")
    print(f"   Manifest:      {manifest_path}")
    return db_path, manifest_path


if __name__ == "__main__":
    setup_data()
