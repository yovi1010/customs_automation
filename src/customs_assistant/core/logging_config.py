"""
Logging configuration for Customs Assistant.
Captures full interaction flow from user input to LLM response.
"""

import logging
import os
from datetime import datetime
from pathlib import Path

# Create logs directory if it doesn't exist
LOGS_DIR = Path("logs")
LOGS_DIR.mkdir(exist_ok=True)

# Generate timestamped log file
timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
LOG_FILE = LOGS_DIR / f"customs_assistant_{timestamp}.log"


def setup_logging(log_level=logging.DEBUG, log_dir: str = None):
    """
    Set up logging configuration for the entire application.
    
    Args:
        log_level: Logging level (default: DEBUG for maximum detail)
        log_dir: Custom log directory (default: ./logs)
    """
    global LOGS_DIR, LOG_FILE
    
    if log_dir:
        LOGS_DIR = Path(log_dir)
        LOGS_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        LOG_FILE = LOGS_DIR / f"customs_assistant_{timestamp}.log"
    
    # Create formatter
    formatter = logging.Formatter(
        fmt='%(asctime)s | %(levelname)-8s | %(name)s | %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    
    # File handler - logs everything
    file_handler = logging.FileHandler(LOG_FILE, mode='a', encoding='utf-8')
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    
    # Console handler - only INFO and above
    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    
    # Root logger configuration
    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)
    
    # Clear existing handlers to avoid duplicates
    root_logger.handlers.clear()
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    
    logging.info(f"Logging initialized. Log file: {LOG_FILE}")
    
    return LOG_FILE


def log_separator(logger, title=""):
    """Add a visual separator in logs for readability."""
    logger.info("=" * 80)
    if title:
        logger.info(f"  {title}")
        logger.info("=" * 80)


# ============================================================================
# User Input Logging
# ============================================================================

def log_user_input(user_message: str, session_id: str = None, input_type: str = 'initial'):
    """Log user input."""
    logger = logging.getLogger('user_input')
    log_separator(logger, f"NEW USER INPUT - Session: {session_id or 'N/A'}")
    logger.info(f"Input type: {input_type}")
    logger.info(f"User message: {user_message}")


# ============================================================================
# Prompt & LLM Logging
# ============================================================================

def log_prompt_construction(level: str, context_length: int, candidates_count: int = 0):
    """Log prompt construction details."""
    logger = logging.getLogger('prompt_builder')
    logger.debug(f"Building prompt for: {level}")
    if candidates_count:
        logger.debug(f"  - Candidates: {candidates_count}")
    logger.debug(f"  - Context length: {context_length} characters")


def log_full_prompt(prompt_text: str):
    """Log the complete prompt sent to LLM."""
    logger = logging.getLogger('prompt_builder')
    log_separator(logger, "FULL PROMPT TO LLM")
    logger.debug(prompt_text)
    log_separator(logger)


def log_llm_request(provider: str, model: str, task: str, item_description: str = None):
    """Log LLM request details."""
    logger = logging.getLogger('llm_call')
    logger.info(f"Calling LLM: {provider}/{model}")
    logger.info(f"  - Task: {task}")
    if item_description:
        logger.info(f"  - Item: {item_description[:100]}...")


def log_llm_response(response_text: str, tokens_used: int = None, duration_ms: int = None):
    """Log LLM response."""
    logger = logging.getLogger('llm_call')
    log_separator(logger, "LLM RESPONSE")
    logger.debug(response_text)
    if tokens_used:
        logger.info(f"Tokens used: {tokens_used}")
    if duration_ms:
        logger.info(f"Duration: {duration_ms}ms")
    log_separator(logger)


# ============================================================================
# Classification Logging
# ============================================================================

def log_classification_start(session_id: str, description: str, material: str = None):
    """Log start of classification."""
    logger = logging.getLogger('classification')
    log_separator(logger, f"CLASSIFICATION START - Session: {session_id}")
    logger.info(f"Description: {description}")
    if material:
        logger.info(f"Material: {material}")


def log_context_retrieved(chapters: list[str], hs_notes_length: int, cn_notes_length: int):
    """Log context retrieval."""
    logger = logging.getLogger('classification')
    logger.info(f"Retrieved context for chapters: {chapters}")
    logger.debug(f"  - HS notes: {hs_notes_length} chars")
    logger.debug(f"  - CN notes: {cn_notes_length} chars")


def log_classification_result(
    session_id: str,
    taric_code: str,
    confidence: str,
    reasoning: str,
    duration_s: float
):
    """Log the classification result."""
    logger = logging.getLogger('classification')
    log_separator(logger, f"CLASSIFICATION RESULT - Session: {session_id}")
    logger.info(f"TARIC code: {taric_code}")
    logger.info(f"Confidence: {confidence}")
    logger.info(f"Duration: {duration_s:.2f}s")
    logger.debug(f"Reasoning: {reasoning}")
    log_separator(logger)


def log_clarification_needed(session_id: str, question: str, options: list[str] = None):
    """Log when clarification is needed."""
    logger = logging.getLogger('classification')
    logger.info(f"Session {session_id}: Clarification needed")
    logger.info(f"  Question: {question}")
    if options:
        logger.info(f"  Options: {options}")


# ============================================================================
# ECJ Search Logging
# ============================================================================

def log_ecj_search(taric_code: str, description: str):
    """Log ECJ search initiation."""
    logger = logging.getLogger('ecj_search')
    logger.info(f"Searching ECJ rulings for: {taric_code}")
    logger.debug(f"Product: {description}")


def log_ecj_results(rulings_count: int, case_numbers: list[str] = None):
    """Log ECJ search results."""
    logger = logging.getLogger('ecj_search')
    logger.info(f"Found {rulings_count} relevant ECJ rulings")
    if case_numbers:
        for case in case_numbers:
            logger.info(f"  - {case}")


# ============================================================================
# Origin Logging
# ============================================================================

def log_origin_query(hs_code: str, agreement: str = None):
    """Log origin determination query."""
    logger = logging.getLogger('origin')
    logger.info(f"Origin query for HS: {hs_code}")
    if agreement:
        logger.info(f"  Agreement: {agreement}")


def log_origin_result(qualifies: bool, agreement: str, rule_summary: str):
    """Log origin determination result."""
    logger = logging.getLogger('origin')
    logger.info(f"Origin result: {'QUALIFIES' if qualifies else 'DOES NOT QUALIFY'}")
    logger.info(f"  Agreement: {agreement}")
    logger.debug(f"  Rule: {rule_summary}")


# ============================================================================
# Session Logging
# ============================================================================

def log_session_event(session_id: str, event_type: str, details: dict = None):
    """Log session state changes and events."""
    logger = logging.getLogger('session')
    logger.info(f"Session {session_id}: {event_type}")
    if details:
        for key, value in details.items():
            logger.debug(f"  - {key}: {value}")


def log_stage_transition(session_id: str, from_stage: str, to_stage: str):
    """Log session stage transitions."""
    logger = logging.getLogger('session')
    logger.info(f"Session {session_id}: {from_stage} -> {to_stage}")


# ============================================================================
# Error Logging
# ============================================================================

def log_error(error_type: str, error_message: str, context: dict = None):
    """Log errors with context."""
    logger = logging.getLogger('error')
    logger.error(f"ERROR: {error_type}")
    logger.error(f"Message: {error_message}")
    if context:
        for key, value in context.items():
            logger.error(f"  {key}: {value}")
