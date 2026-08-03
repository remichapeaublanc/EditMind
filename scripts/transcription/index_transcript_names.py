#!/usr/bin/env python3
"""
index_transcript_names.py — Index des mentions de noms dans les transcriptions.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/index_transcript_names.py).
Scanne tous les JSON de transcription Gladia et repère les mentions de
personnes connues. Résultats stockés dans transcript_name_mentions, utilisés
par l'identification vocale (scoring des clusters, attribution speaker).

Correctif porté (bug audité, cf. audit_archive/2_AUDIT.md §D) :
l'ancienne version lisait DB_HOST, une variable que le container n'injecte
jamais (seul PG_HOST existe) — elle retombait donc silencieusement sur une
IP par défaut en dur, même en Docker. editmind_client s'occupe désormais de
la résolution de connexion (PG_HOST de l'environnement, ou --host explicite).

Usage :
    python3 scripts/transcription/index_transcript_names.py [--host HOST] [--reset] [--limit N]

Options :
    --reset     Vide transcript_name_mentions avant de réindexer (rescan complet)
    --limit N   Traite seulement les N premiers fichiers (test)
"""

import argparse
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple, Optional, Set

from editmind_client import get_db

# Racine des transcriptions côté container Docker (cf. docker-compose.yaml)
TRANSCRIPT_ROOT = Path("/lrt")

# Taille de batch pour les commits BDD
BATCH_SIZE = 500

# Blacklist de noms de famille français courants qui sont aussi des mots usuels
# Ne matcher que si le prénom complet ou le prénom seul apparaît aussi dans le fichier
BLACKLIST_LASTNAMES = {
    'petit', 'roux', 'lion', 'mallet', 'laurent', 'pierre',
    'marc', 'martin', 'blanc', 'brun', 'long', 'court',
    'fort', 'bon', 'morel', 'andre', 'bernard', 'thomas',
    'simon', 'nicolas', 'denis', 'page', 'adam', 'gris',
    'voisin', 'maison', 'rose', 'vert', 'gray', 'green',
    'robin', 'david', 'robert', 'george', 'henry', 'james',
    'richard', 'charles', 'paul', 'john', 'william', 'michael'
}

# Longueurs minimales pour le matching de noms
MIN_FIRSTNAME_LEN = 3
MIN_LASTNAME_LEN = 4


# ============================================================================
# LOGGING UTILITIES
# ============================================================================

class Logger:
    """Simple logging with optional file output."""

    def __init__(self):
        self.warnings = []
        self.errors = []

    def info(self, msg: str):
        print(f"[INFO] {msg}")

    def warning(self, msg: str):
        self.warnings.append(msg)
        print(f"[WARN] {msg}")

    def error(self, msg: str):
        self.errors.append(msg)
        print(f"[ERR!] {msg}")

    def summary(self):
        if self.warnings:
            print(f"\n{len(self.warnings)} warnings:")
            for w in self.warnings[:10]:
                print(f"  - {w}")
            if len(self.warnings) > 10:
                print(f"  ... and {len(self.warnings) - 10} more")
        if self.errors:
            print(f"\n{len(self.errors)} errors:")
            for e in self.errors[:10]:
                print(f"  - {e}")
            if len(self.errors) > 10:
                print(f"  ... and {len(self.errors) - 10} more")


logger = Logger()


# ============================================================================
# NAME PARSING & LOOKUP
# ============================================================================

class PersonNameIndex:
    """
    Index of persons by their name components.
    Handles name parsing: "Prénom NOM" or "Prénom NOM DE FAMILLE"
    """

    def __init__(self, conn):
        self.first_names: Dict[str, List[int]] = defaultdict(list)
        self.last_names: Dict[str, List[int]] = defaultdict(list)
        self.full_names: Dict[str, int] = {}
        self.person_names: Dict[int, str] = {}  # person_id -> full name
        self._load_persons(conn)

    def _load_persons(self, conn):
        """Load all persons from database and build lookup indices."""
        persons = conn.execute("SELECT id, name FROM persons ORDER BY id").fetchall()

        logger.info(f"Loading {len(persons)} persons from database...")

        for row in persons:
            person_id = row["id"]
            full_name = row["name"]
            if not full_name or not full_name.strip():
                logger.warning(f"Person {person_id} has empty name")
                continue

            self.person_names[person_id] = full_name

            # Parse: "Prénom NOM" -> first_name = first word, last_name = rest
            parts = full_name.strip().split(None, 1)
            if len(parts) >= 1:
                first_name = parts[0].lower()
                last_name = parts[1].lower() if len(parts) > 1 else ""

                # Index by first name
                if len(first_name) >= MIN_FIRSTNAME_LEN:
                    self.first_names[first_name].append(person_id)

                # Index by last name (including multi-part: "DE LA COUR")
                if len(last_name) >= MIN_LASTNAME_LEN:
                    self.last_names[last_name].append(person_id)

                # Index by full name
                full_name_lower = full_name.lower()
                self.full_names[full_name_lower] = person_id

        logger.info(f"Indexed {len(self.person_names)} persons")
        logger.info(f"  - {len(self.first_names)} unique first names")
        logger.info(f"  - {len(self.last_names)} unique last names")

    def get_persons_by_full_name(self, text: str) -> Optional[int]:
        """Find person by exact full name (case-insensitive)."""
        return self.full_names.get(text.lower())

    def get_persons_by_first_name(self, text: str) -> List[int]:
        """Find all persons with this first name."""
        return self.first_names.get(text.lower(), [])

    def get_persons_by_last_name(self, text: str) -> List[int]:
        """Find all persons with this last name."""
        return self.last_names.get(text.lower(), [])


# ============================================================================
# REGEX PATTERN BUILDER
# ============================================================================

class PatternBuilder:
    """
    Compile efficient regex patterns for name matching.
    Patterns use word boundaries and case-insensitive matching.
    """

    def __init__(self, name_index: PersonNameIndex):
        self.name_index = name_index
        self.full_name_patterns = {}  # full_name_lower -> compiled pattern
        self.first_name_patterns = {}  # first_name_lower -> compiled pattern
        self.last_name_patterns = {}   # last_name_lower -> compiled pattern
        self._compile_patterns()

    def _compile_patterns(self):
        """Pre-compile all regex patterns for efficient matching."""
        # Full name patterns: "Prénom Nom"
        for full_name_lower in self.name_index.full_names.keys():
            # Escape special regex chars and require word boundaries
            escaped = re.escape(full_name_lower)
            pattern = re.compile(rf"\b{escaped}\b", re.IGNORECASE | re.UNICODE)
            self.full_name_patterns[full_name_lower] = pattern

        # First name patterns
        for first_name_lower in self.name_index.first_names.keys():
            escaped = re.escape(first_name_lower)
            pattern = re.compile(rf"\b{escaped}\b", re.IGNORECASE | re.UNICODE)
            self.first_name_patterns[first_name_lower] = pattern

        # Last name patterns
        for last_name_lower in self.name_index.last_names.keys():
            escaped = re.escape(last_name_lower)
            pattern = re.compile(rf"\b{escaped}\b", re.IGNORECASE | re.UNICODE)
            self.last_name_patterns[last_name_lower] = pattern

        logger.info(f"Compiled {len(self.full_name_patterns)} full name patterns")
        logger.info(f"Compiled {len(self.first_name_patterns)} first name patterns")
        logger.info(f"Compiled {len(self.last_name_patterns)} last name patterns")


# ============================================================================
# TRANSCRIPT PROCESSING
# ============================================================================

class TranscriptScanner:
    """Scan transcripts and extract name mentions."""

    def __init__(self, name_index: PersonNameIndex, patterns: PatternBuilder):
        self.name_index = name_index
        self.patterns = patterns

    def scan_file(self, file_id: int, transcript_path: str) -> List[Tuple]:
        """
        Scan a single transcript file and extract mentions.

        Returns:
            List of tuples: (file_id, person_id, mention_type, count, speaker_label, context, confidence)
        """
        # Construct full path
        full_path = TRANSCRIPT_ROOT / transcript_path

        if not full_path.exists():
            logger.warning(f"File not found: {transcript_path}")
            return []

        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning(f"Failed to parse JSON {transcript_path}: {e}")
            return []

        # Extract utterances
        try:
            utterances = data.get("result", {}).get("transcription", {}).get("utterances", [])
        except (KeyError, AttributeError):
            logger.warning(f"No utterances in {transcript_path}")
            return []

        if not utterances:
            return []

        # Build mention tracker: (file_id, person_id, mention_type) -> data
        mentions: Dict[Tuple[int, int, str], Dict] = defaultdict(lambda: {
            'count': 0,
            'speakers': set(),
            'first_context': None
        })

        # Track which first/last names were found in this file (for blacklist logic)
        found_first_names_in_file: Set[str] = set()
        found_full_names_in_file: Set[Tuple[str, str]] = set()  # (first, last)

        # Scan all utterances to build context
        for utterance in utterances:
            text = utterance.get("text", "").strip()
            if not text:
                continue

            # First pass: find full names
            for full_name_lower, pattern in self.patterns.full_name_patterns.items():
                if pattern.search(text):
                    person_id = self.name_index.get_persons_by_full_name(full_name_lower)
                    if person_id:
                        parts = full_name_lower.split(None, 1)
                        first = parts[0]
                        last = parts[1] if len(parts) > 1 else ""
                        found_full_names_in_file.add((first, last))
                        found_first_names_in_file.add(first)

            # First pass: find first names that appear
            for first_name_lower in self.patterns.first_name_patterns.keys():
                if self.patterns.first_name_patterns[first_name_lower].search(text):
                    found_first_names_in_file.add(first_name_lower)

        # Second pass: extract mentions with context
        for utterance in utterances:
            text = utterance.get("text", "").strip()
            speaker = utterance.get("speaker")

            if not text:
                continue

            # Match full names (highest priority)
            for full_name_lower, pattern in self.patterns.full_name_patterns.items():
                match = pattern.search(text)
                if match:
                    person_id = self.name_index.get_persons_by_full_name(full_name_lower)
                    if person_id:
                        key = (file_id, person_id, 'full_name')
                        mentions[key]['count'] += 1
                        if speaker is not None:
                            mentions[key]['speakers'].add(speaker)
                        if mentions[key]['first_context'] is None:
                            mentions[key]['first_context'] = self._extract_context(text, match)

            # Match first names (only if unique and not blacklisted common names)
            for first_name_lower, pattern in self.patterns.first_name_patterns.items():
                match = pattern.search(text)
                if match:
                    person_ids = self.name_index.get_persons_by_first_name(first_name_lower)

                    # Only match if unique (exactly 1 person with this first name)
                    if len(person_ids) == 1:
                        person_id = person_ids[0]
                        key = (file_id, person_id, 'first_name')
                        mentions[key]['count'] += 1
                        if speaker is not None:
                            mentions[key]['speakers'].add(speaker)
                        if mentions[key]['first_context'] is None:
                            mentions[key]['first_context'] = self._extract_context(text, match)

            # Match last names (with blacklist logic)
            for last_name_lower, pattern in self.patterns.last_name_patterns.items():
                match = pattern.search(text)
                if match:
                    person_ids = self.name_index.get_persons_by_last_name(last_name_lower)
                    if not person_ids:
                        continue

                    # Check if blacklisted
                    if last_name_lower in BLACKLIST_LASTNAMES:
                        # Only allow persons whose first name also appears in the file
                        allowed_person_ids = set()
                        for pid in person_ids:
                            person_full_name = self.name_index.person_names.get(pid, "")
                            person_first = person_full_name.strip().split(None, 1)[0].lower() if person_full_name else ""
                            if person_first in found_first_names_in_file:
                                allowed_person_ids.add(pid)
                        person_ids = [pid for pid in person_ids if pid in allowed_person_ids]
                        if not person_ids:
                            continue

                    if person_ids:
                        for person_id in person_ids:
                            key = (file_id, person_id, 'last_name')
                            mentions[key]['count'] += 1
                            if speaker is not None:
                                mentions[key]['speakers'].add(speaker)
                            if mentions[key]['first_context'] is None:
                                mentions[key]['first_context'] = self._extract_context(text, match)

        # Convert to output format
        results = []
        for (file_id_key, person_id, mention_type), data in mentions.items():
            count = data['count']
            speakers = data['speakers']
            context = data['first_context']

            # Determine speaker label
            spoken_by_speaker = None
            if speakers and len(speakers) == 1:
                spoken_by_speaker = list(speakers)[0]

            # Determine confidence
            if mention_type == 'full_name':
                confidence = 1.0
            elif mention_type == 'first_name':
                confidence = 0.7
            else:  # last_name
                confidence = 0.4

            results.append((
                file_id,
                person_id,
                mention_type,
                count,
                spoken_by_speaker,
                context,
                confidence
            ))

        return results

    def _extract_context(self, text: str, match) -> str:
        """Extract ~100 char context around match."""
        start = match.start()
        end = match.end()

        context_before = 50
        context_after = 50

        context_start = max(0, start - context_before)
        context_end = min(len(text), end + context_after)

        context = text[context_start:context_end].strip()

        # Truncate if too long (shouldn't happen but be safe)
        if len(context) > 200:
            context = context[:200] + "..."

        return context


# ============================================================================
# DATABASE OPERATIONS
# ============================================================================

def reset_mentions_table(conn):
    """Clear the transcript_name_mentions table."""
    conn.execute("TRUNCATE TABLE transcript_name_mentions")
    conn.commit()
    logger.info("Cleared transcript_name_mentions table")


def get_files_to_process(conn, limit: Optional[int] = None) -> List[Tuple[int, str]]:
    """
    Get list of (file_id, transcript_path) for files with transcripts.
    """
    query = "SELECT id, transcript_path FROM files WHERE transcript_path IS NOT NULL ORDER BY id"
    if limit:
        query += f" LIMIT {limit}"

    rows = conn.execute(query).fetchall()
    files = [(r["id"], r["transcript_path"]) for r in rows]

    logger.info(f"Found {len(files)} files with transcripts")
    return files


def batch_insert_mentions(conn, batch: List[Tuple]) -> int:
    """
    Insert/upsert a batch of mentions.

    Returns: number of rows inserted/updated
    """
    if not batch:
        return 0

    for row in batch:
        conn.execute("""
            INSERT INTO transcript_name_mentions
                (file_id, person_id, mention_type, mention_count,
                 spoken_by_speaker_label, context_snippet, confidence)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (file_id, person_id, mention_type)
            DO UPDATE SET
                mention_count = EXCLUDED.mention_count,
                spoken_by_speaker_label = EXCLUDED.spoken_by_speaker_label,
                context_snippet = EXCLUDED.context_snippet,
                confidence = EXCLUDED.confidence,
                created_at = NOW()
        """, row)
    conn.commit()
    return len(batch)


def count_mentions(conn) -> Tuple[int, int]:
    """
    Count total mentions and unique persons mentioned.
    Returns: (total_mentions, unique_persons)
    """
    row = conn.execute(
        "SELECT COUNT(*) AS total, COUNT(DISTINCT person_id) AS unique_persons "
        "FROM transcript_name_mentions"
    ).fetchone()
    return row["total"], row["unique_persons"]


# ============================================================================
# MAIN EXECUTION
# ============================================================================

def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Index transcript name mentions for voice identification"
    )
    parser.add_argument("--host", default=None,
                        help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    parser.add_argument("--reset", action="store_true",
                        help="Clear transcript_name_mentions before indexing")
    parser.add_argument("--limit", type=int, default=None,
                        help="Process only first N files (for testing)")

    args = parser.parse_args()

    start_time = time.time()

    logger.info("=" * 70)
    logger.info("Transcript Name Mention Indexer")
    logger.info("=" * 70)

    with get_db(host=args.host) as conn:
        # Reset if requested
        if args.reset:
            reset_mentions_table(conn)

        # Load person index
        logger.info("Building person name index...")
        name_index = PersonNameIndex(conn)

        # Compile patterns
        logger.info("Compiling regex patterns...")
        patterns = PatternBuilder(name_index)

        # Create scanner
        scanner = TranscriptScanner(name_index, patterns)

        # Get files to process
        files = get_files_to_process(conn, args.limit)

        # Process files
        logger.info(f"Processing {len(files)} files...")
        logger.info("-" * 70)

        total_inserted = 0
        batch = []

        for i, (file_id, transcript_path) in enumerate(files, 1):
            # Scan file
            mentions = scanner.scan_file(file_id, transcript_path)

            if mentions:
                batch.extend(mentions)

            # Batch insert
            if i % BATCH_SIZE == 0 or i == len(files):
                inserted = batch_insert_mentions(conn, batch)
                total_inserted += inserted

                elapsed = time.time() - start_time
                rate = i / elapsed
                eta = (len(files) - i) / rate if rate > 0 else 0

                logger.info(
                    f"Progress: {i}/{len(files)} files ({100*i//len(files)}%) | "
                    f"Inserted {total_inserted} mentions | "
                    f"Rate: {rate:.1f} files/s | ETA: {eta:.0f}s"
                )

                batch = []

        # Count final results
        total_mentions, unique_persons = count_mentions(conn)

    elapsed = time.time() - start_time

    logger.info("-" * 70)
    logger.info("INDEXING COMPLETE")
    logger.info("-" * 70)
    logger.info(f"Files processed: {len(files)}")
    logger.info(f"Mentions indexed: {total_mentions}")
    logger.info(f"Unique persons mentioned: {unique_persons}")
    logger.info(f"Total time: {elapsed:.1f}s ({elapsed/60:.1f}m)")
    logger.info(f"Average: {len(files)/elapsed:.1f} files/sec")

    logger.summary()
    logger.info("Done!")


if __name__ == "__main__":
    main()
