#!/usr/bin/env python3
"""
mp (megaparse) - CLI utility for matching control files with MegaPlanit PCI data.

Matches school names from a control file against DBA names in a mega file,
determines PCI status based on SAQDD dates, and outputs results.
"""

import argparse
import csv
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Load environment variables from .env.local
load_dotenv('.env.local')

# Global config variable
CONFIG = None


def load_config(config_path: Path = None) -> dict:
    """Load configuration from config.yaml file."""
    if config_path is None:
        # Look for config.yaml in current directory or parent
        config_path = Path('./config.yaml')
        if not config_path.exists():
            config_path = Path(__file__).parent.parent / 'config.yaml'

    if not config_path.exists():
        print(f"Warning: Config file not found at {config_path}, using defaults")
        return get_default_config()

    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def get_default_config() -> dict:
    """Return default configuration if config.yaml is not found."""
    return {
        'openai': {
            'model': 'gpt-4o-mini',
            'temperature': 0,
            'max_tokens': 10
        },
        'matching': {
            'confidence_threshold': 70
        },
        'prompt': {
            'role': 'You are an expert at matching business names.',
            'business_name_header': 'BUSINESS NAME TO MATCH:\n"{dba}"',
            'list_header': 'LIST OF POSSIBLE MATCHES:\n{school_list}',
            'matching_instructions': 'Find the best match using fuzzy matching.',
            'response_format': 'Respond with the index number or NONE.'
        },
        'abbreviations': {},
        'stopwords': ['the', 'a', 'an', 'llc', 'inc', 'corp']
    }


def parse_args():
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        prog='mp',
        description='MegaParse - Match control files with MegaPlanit PCI data',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
Examples:
  mp -c clients.csv -m megaplanit.csv -o results
  mp -c clients.csv -m megaplanit.csv -o results -v
  mp -c clients.csv -m megaplanit.csv -o results -t 4

File Formats:
  Control file columns: client_id, school_name, hubspot_recordid, pci
  Mega file columns: MerchantID, DBA, SAQDD

Output:
  found.csv     - Matched records with PCI status
  notfound.csv  - Unmatched control records
  mp.log        - Verbose log (when -v is used)
        '''
    )

    parser.add_argument(
        '-c', '--control',
        required=True,
        metavar='<file>',
        help='Control file path (defaults to look in ./input/<file>)'
    )

    parser.add_argument(
        '-m', '--mega',
        required=True,
        metavar='<file>',
        help='Mega file path (defaults to look in ./input/<file>)'
    )

    parser.add_argument(
        '-o', '--output',
        required=True,
        metavar='<dir>',
        help='Output directory for results'
    )

    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='Enable verbose logging to console and log file'
    )

    parser.add_argument(
        '-t', '--threads',
        type=int,
        default=1,
        metavar='<num>',
        help='Number of threads for parallel processing (default: 1)'
    )

    return parser.parse_args()


def resolve_input_path(filepath: str) -> Path:
    """Resolve input file path, defaulting to ./input/ if not absolute."""
    path = Path(filepath)
    if path.is_absolute() or path.exists():
        return path
    # Default to looking in ./input/
    input_path = Path('./input') / filepath
    if input_path.exists():
        return input_path
    return path  # Return original for error messaging


def resolve_output_path(dirpath: str) -> Path:
    """Resolve output directory path."""
    return Path(dirpath)


def read_csv_preview(filepath: Path, num_rows: int = 3) -> tuple[list[str], list[list[str]], bool]:
    """
    Read header and first N rows of a CSV file.
    Returns (headers, rows, is_valid).
    """
    try:
        with open(filepath, 'r', newline='', encoding='utf-8-sig') as f:
            reader = csv.reader(f)
            headers = next(reader, None)
            if headers is None:
                return [], [], False

            rows = []
            for i, row in enumerate(reader):
                if i >= num_rows:
                    break
                rows.append(row)

            return headers, rows, True
    except Exception as e:
        print(f"Error reading {filepath}: {e}")
        return [], [], False


def validate_control_file(filepath: Path) -> tuple[list[str], list[list[str]], bool]:
    """Validate control file has required columns."""
    required_columns = ['client_id', 'school_name', 'hubspot_recordid', 'pci']
    headers, rows, is_valid = read_csv_preview(filepath)

    if not is_valid:
        return headers, rows, False

    # Normalize headers for comparison
    normalized_headers = [h.strip().lower().replace(' ', '_') for h in headers]

    for col in required_columns:
        if col.lower() not in normalized_headers:
            print(f"Missing required column in control file: {col}")
            return headers, rows, False

    return headers, rows, True


def validate_mega_file(filepath: Path) -> tuple[list[str], list[list[str]], bool]:
    """Validate mega file has required columns."""
    required_columns = ['MerchantID', 'DBA', 'SAQDD']
    headers, rows, is_valid = read_csv_preview(filepath)

    if not is_valid:
        return headers, rows, False

    # Normalize headers for comparison
    normalized_headers = [h.strip().lower() for h in headers]

    for col in required_columns:
        if col.lower() not in normalized_headers:
            print(f"Missing required column in mega file: {col}")
            return headers, rows, False

    return headers, rows, True


def display_preview(name: str, headers: list[str], rows: list[list[str]]):
    """Display a preview of the file data."""
    print(f"\n{'='*60}")
    print(f"{name} Preview:")
    print(f"{'='*60}")
    print(f"Headers: {headers}")
    print("-" * 60)
    for i, row in enumerate(rows, 1):
        print(f"Row {i}: {row}")
    print()


def prompt_continue() -> bool:
    """Prompt user to continue or exit."""
    while True:
        response = input("Continue processing? (y/n): ").strip().lower()
        if response in ('y', 'yes'):
            return True
        elif response in ('n', 'no'):
            return False
        print("Please enter 'y' or 'n'")


def read_full_csv(filepath: Path, normalize_headers: bool = True) -> tuple[list[str], list[dict]]:
    """Read entire CSV file and return headers and list of row dicts.

    If normalize_headers is True, column names are normalized to handle case differences.
    """
    with open(filepath, 'r', newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []

        if normalize_headers:
            # Create mapping from original headers to normalized keys
            # Normalize: dba -> DBA, merchantid -> MerchantID, etc.
            header_map = {}
            for h in headers:
                h_lower = h.lower().strip()
                if h_lower == 'dba':
                    header_map[h] = 'DBA'
                elif h_lower == 'merchantid':
                    header_map[h] = 'MerchantID'
                elif h_lower == 'saqdd':
                    header_map[h] = 'SAQDD'
                else:
                    header_map[h] = h

            # Read rows and normalize keys
            rows = []
            for row in reader:
                normalized_row = {header_map.get(k, k): v for k, v in row.items()}
                rows.append(normalized_row)

            normalized_headers = [header_map.get(h, h) for h in headers]
            return normalized_headers, rows
        else:
            rows = list(reader)
            return headers, rows


def normalize_name(name: str, config: dict = None) -> str:
    """Normalize a business name for matching using config settings."""
    if not name:
        return ""

    # Convert to uppercase
    name = name.upper()

    # Get stopwords from config or use defaults
    if config and 'stopwords' in config:
        stopwords = [w.upper() for w in config['stopwords']]
    else:
        stopwords = ['THE', 'A', 'AN', 'LLC', 'INC', 'CORP', 'CORPORATION', 'LTD']

    # Remove stopwords
    for word in stopwords:
        name = re.sub(rf'\b{re.escape(word)}\b', '', name)

    # Expand abbreviations from config
    if config and 'abbreviations' in config:
        for abbr, full in config['abbreviations'].items():
            name = re.sub(rf'\b{re.escape(abbr.upper())}\b', full.upper(), name)

    # Remove punctuation and extra spaces
    name = re.sub(r'[^\w\s]', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def find_match_programmatic(dba: str, control_rows: list[dict], config: dict = None) -> dict | None:
    """
    Try to find a matching control row for a DBA using programmatic methods.
    Returns the matching control row or None.
    """
    normalized_dba = normalize_name(dba, config)

    if not normalized_dba:
        return None

    # Also create a no-space version for cases like "HappyLee" vs "Happy Lee"
    dba_nospace = normalized_dba.replace(' ', '')

    # Try exact normalized match first
    for row in control_rows:
        school_name = row.get('school_name', '')
        normalized_school = normalize_name(school_name, config)
        if normalized_school == normalized_dba:
            return row
        # Also try no-space comparison
        if normalized_school.replace(' ', '') == dba_nospace:
            return row

    # Try substring matching
    for row in control_rows:
        school_name = row.get('school_name', '')
        normalized_school = normalize_name(school_name, config)
        school_nospace = normalized_school.replace(' ', '')

        if normalized_dba in normalized_school or normalized_school in normalized_dba:
            return row
        # Also try no-space substring
        if dba_nospace in school_nospace or school_nospace in dba_nospace:
            return row

    # Try word-based matching (at least 2 significant words match)
    dba_words = set(normalized_dba.split())
    dba_words = {w for w in dba_words if len(w) > 2}  # Filter short words

    if len(dba_words) >= 2:
        for row in control_rows:
            school_name = row.get('school_name', '')
            school_words = set(normalize_name(school_name, config).split())
            school_words = {w for w in school_words if len(w) > 2}

            common_words = dba_words & school_words
            if len(common_words) >= 2:
                return row

    # Try single significant word match for shorter names
    if len(dba_words) == 1:
        dba_word = list(dba_words)[0]
        if len(dba_word) >= 5:  # Only match on longer single words
            for row in control_rows:
                school_name = row.get('school_name', '')
                school_words = set(normalize_name(school_name, config).split())
                if dba_word in school_words:
                    return row

    return None


def find_match_openai(dba: str, control_rows: list[dict], config: dict = None) -> dict | None:
    """
    Use OpenAI to find a matching control row when programmatic methods fail.
    Returns the matching control row or None.
    """
    try:
        import openai
    except ImportError:
        print("Warning: openai package not installed. Skipping AI matching.")
        return None

    # Get API key from environment
    api_key = os.environ.get('OPENAI_API_KEY')
    if not api_key:
        print("Warning: OPENAI_API_KEY not set. Skipping AI matching.")
        return None

    client = openai.OpenAI(api_key=api_key)

    # Prepare list of school names with their indices
    school_list = []
    for i, row in enumerate(control_rows):
        school_name = row.get('school_name', '').strip()
        if school_name:
            school_list.append(f"{i}: {school_name}")

    school_text = "\n".join(school_list)

    # Get config values with defaults
    if config is None:
        config = get_default_config()

    openai_config = config.get('openai', {})
    matching_config = config.get('matching', {})
    prompt_config = config.get('prompt', {})

    model = openai_config.get('model', 'gpt-4o-mini')
    temperature = openai_config.get('temperature', 0)
    max_tokens = openai_config.get('max_tokens', 10)
    confidence_threshold = matching_config.get('confidence_threshold', 70)

    # Build prompt from config parts
    role = prompt_config.get('role', 'You are an expert at matching business names.')
    business_name_header = prompt_config.get('business_name_header', 'BUSINESS NAME TO MATCH:\n"{dba}"')
    list_header = prompt_config.get('list_header', 'LIST OF POSSIBLE MATCHES:\n{school_list}')
    matching_instructions = prompt_config.get('matching_instructions', 'Find the best match using fuzzy matching.')
    response_format = prompt_config.get('response_format', 'Respond with the index number or NONE.')

    # Substitute variables in prompt parts
    business_name_header = business_name_header.format(dba=dba)
    list_header = list_header.format(school_list=school_text)
    response_format = response_format.format(confidence_threshold=confidence_threshold)

    # Combine prompt parts
    prompt = f"{role}\n{business_name_header}\n{list_header}\n{matching_instructions}\n{response_format}"

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            temperature=temperature
        )

        result = response.choices[0].message.content.strip()

        if result.upper() == "NONE":
            return None

        # Extract just the number if there's extra text
        numbers = re.findall(r'\d+', result)
        if numbers:
            index = int(numbers[0])
            if 0 <= index < len(control_rows):
                return control_rows[index]

    except Exception as e:
        print(f"OpenAI API error: {e}")

    return None


def parse_saqdd_date(date_str: str) -> datetime | None:
    """Parse SAQDD date string into datetime object."""
    if not date_str:
        return None

    # Try common date formats
    formats = [
        '%Y-%m-%d',
        '%m/%d/%Y',
        '%m/%d/%y',
        '%d/%m/%Y',
        '%Y/%m/%d',
        '%m-%d-%Y',
        '%d-%m-%Y',
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str.strip(), fmt)
        except ValueError:
            continue

    return None


def format_date_hubspot(dt: datetime) -> str:
    """Format date in HubSpot's preferred format (YYYY-MM-DD)."""
    return dt.strftime('%Y-%m-%d')


def determine_pci_status(saqdd_date: datetime | None) -> str:
    """Determine PCI status based on SAQDD date."""
    if saqdd_date is None:
        return "unknown"

    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    if saqdd_date >= today:
        return "yes"
    else:
        return "no"


class Logger:
    """Simple logger for verbose mode."""

    def __init__(self, log_path: Path | None, verbose: bool):
        self.verbose = verbose
        self.log_file = None
        if verbose and log_path:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_file = open(log_path, 'w', encoding='utf-8')

    def log(self, message: str):
        """Log message to console and file if verbose mode is enabled."""
        if self.verbose:
            print(message)
            if self.log_file:
                self.log_file.write(message + '\n')
                self.log_file.flush()

    def close(self):
        """Close log file."""
        if self.log_file:
            self.log_file.close()


def main():
    global CONFIG
    args = parse_args()

    # Load configuration
    CONFIG = load_config()
    print("Loaded configuration from config.yaml")

    # Resolve file paths
    control_path = resolve_input_path(args.control)
    mega_path = resolve_input_path(args.mega)
    output_dir = resolve_output_path(args.output)

    # Check input files exist
    if not control_path.exists():
        print(f"Error: Control file not found: {control_path}")
        sys.exit(1)

    if not mega_path.exists():
        print(f"Error: Mega file not found: {mega_path}")
        sys.exit(1)

    # Validate files
    print("\nValidating input files...")

    ctrl_headers, ctrl_rows, ctrl_valid = validate_control_file(control_path)
    mega_headers, mega_rows_preview, mega_valid = validate_mega_file(mega_path)

    if ctrl_valid:
        print(f"[OK] Control file is valid: {control_path}")
        display_preview("Control File", ctrl_headers, ctrl_rows)
    else:
        print(f"[ERROR] Control file is invalid: {control_path}")
        sys.exit(1)

    if mega_valid:
        print(f"[OK] Mega file is valid: {mega_path}")
        display_preview("Mega File", mega_headers, mega_rows_preview)
    else:
        print(f"[ERROR] Mega file is invalid: {mega_path}")
        sys.exit(1)

    # Prompt to continue
    if not prompt_continue():
        print("Exiting.")
        sys.exit(0)

    # Create output directory
    output_dir.mkdir(parents=True, exist_ok=True)

    # Initialize logger
    log_path = output_dir / 'mp.log' if args.verbose else None
    logger = Logger(log_path, args.verbose)

    # Read full files
    print("\nReading input files...")
    _, control_data = read_full_csv(control_path)
    _, mega_data = read_full_csv(mega_path)

    print(f"Loaded {len(control_data)} control records")
    print(f"Loaded {len(mega_data)} mega records")

    # Prepare output files
    found_path = output_dir / 'found.csv'
    notfound_path = output_dir / 'notfound.csv'

    found_headers = ['client_id', 'school_name', 'hubspot_recordid', 'pci', 'saqdd', 'merchantID']
    notfound_headers = ['MerchantID', 'DBA', 'SAQDD']

    num_threads = args.threads
    print(f"\nProcessing records using {num_threads} thread(s)...")

    # Track which control records have been matched (by client_id)
    matched_control_ids = set()

    def process_mega_row(mega_row: dict) -> tuple[bool, list, dict, dict | None]:
        """
        Process a single mega row and return (is_match, row_data, orig_row, match_info).
        Returns (True, found_row_data, orig_row, match) or (False, notfound_row_data, orig_row, None).
        """
        merchant_id = mega_row.get('MerchantID', '').strip()
        dba = mega_row.get('DBA', '').strip()
        saqdd_str = mega_row.get('SAQDD', '').strip()

        # Try programmatic matching first
        match = find_match_programmatic(dba, control_data, CONFIG)

        # Fall back to OpenAI if no match found
        if match is None:
            match = find_match_openai(dba, control_data, CONFIG)

        if match:
            # Get control file data
            client_id = match.get('client_id', '').strip()
            school_name = match.get('school_name', '').strip()
            hubspot_recordid = match.get('hubspot_recordid', '').strip()
            control_pci = match.get('pci', '').strip().lower()

            # Parse SAQDD date and determine PCI status from mega
            saqdd_date = parse_saqdd_date(saqdd_str)
            mega_pci_status = determine_pci_status(saqdd_date)

            # Format SAQDD for HubSpot
            saqdd_formatted = format_date_hubspot(saqdd_date) if saqdd_date else saqdd_str

            return (True, [client_id, school_name, hubspot_recordid, mega_pci_status, saqdd_formatted, merchant_id], mega_row, match, control_pci, mega_pci_status)
        else:
            return (False, [merchant_id, dba, saqdd_str], mega_row, None, None, None)

    # Thread-safe counters and lock for writing
    found_count = 0
    notfound_count = 0
    processed_count = 0
    write_lock = threading.Lock()

    # PCI status tracking for matched records
    pci_yes_to_yes = 0  # Control yes, Mega yes (no change)
    pci_yes_to_no = 0   # Control yes, Mega no (expired)
    pci_no_to_yes = 0   # Control no, Mega yes (renewed)
    pci_no_to_no = 0    # Control no, Mega no (still expired)

    with open(found_path, 'w', newline='', encoding='utf-8') as found_file, \
         open(notfound_path, 'w', newline='', encoding='utf-8') as notfound_file:

        found_writer = csv.writer(found_file)
        notfound_writer = csv.writer(notfound_file)

        found_writer.writerow(found_headers)
        notfound_writer.writerow(notfound_headers)

        if num_threads == 1:
            # Single-threaded processing (original behavior)
            for i, mega_row in enumerate(mega_data, 1):
                is_match, row_data, orig_row, match_info, control_pci, mega_pci = process_mega_row(mega_row)

                logger.log(f"\nMega row: {orig_row}")

                if is_match:
                    logger.log(f"Match: found")
                    logger.log(f"Match Info: {match_info}")
                    found_writer.writerow(row_data)
                    logger.log(f"Writing Match to found.csv")
                    found_count += 1
                    # Track matched control record
                    matched_control_ids.add(match_info.get('client_id', ''))
                    # Track PCI status changes
                    if control_pci == 'yes' and mega_pci == 'yes':
                        pci_yes_to_yes += 1
                    elif control_pci == 'yes' and mega_pci == 'no':
                        pci_yes_to_no += 1
                    elif control_pci == 'no' and mega_pci == 'yes':
                        pci_no_to_yes += 1
                    elif control_pci == 'no' and mega_pci == 'no':
                        pci_no_to_no += 1
                else:
                    logger.log(f"Match: not found")
                    notfound_writer.writerow(row_data)
                    logger.log(f"Writing No Match to notfound.csv")
                    notfound_count += 1

                if i % 100 == 0:
                    print(f"Processed {i}/{len(mega_data)} records...")
        else:
            # Multi-threaded processing
            with ThreadPoolExecutor(max_workers=num_threads) as executor:
                # Submit all tasks
                future_to_row = {executor.submit(process_mega_row, row): row for row in mega_data}

                for future in as_completed(future_to_row):
                    try:
                        is_match, row_data, orig_row, match_info, control_pci, mega_pci = future.result()

                        with write_lock:
                            logger.log(f"\nMega row: {orig_row}")

                            if is_match:
                                logger.log(f"Match: found")
                                logger.log(f"Match Info: {match_info}")
                                found_writer.writerow(row_data)
                                logger.log(f"Writing Match to found.csv")
                                found_count += 1
                                # Track matched control record
                                matched_control_ids.add(match_info.get('client_id', ''))
                                # Track PCI status changes
                                if control_pci == 'yes' and mega_pci == 'yes':
                                    pci_yes_to_yes += 1
                                elif control_pci == 'yes' and mega_pci == 'no':
                                    pci_yes_to_no += 1
                                elif control_pci == 'no' and mega_pci == 'yes':
                                    pci_no_to_yes += 1
                                elif control_pci == 'no' and mega_pci == 'no':
                                    pci_no_to_no += 1
                            else:
                                logger.log(f"Match: not found")
                                notfound_writer.writerow(row_data)
                                logger.log(f"Writing No Match to notfound.csv")
                                notfound_count += 1

                            processed_count += 1
                            if processed_count % 100 == 0:
                                print(f"Processed {processed_count}/{len(mega_data)} records...")

                    except Exception as e:
                        print(f"Error processing row: {e}")

    logger.close()

    # Write missing.csv - control records that had no match in mega
    missing_path = output_dir / 'missing.csv'
    missing_headers = ['client_id', 'school_name', 'hubspot_recordid', 'pci']
    missing_count = 0

    with open(missing_path, 'w', newline='', encoding='utf-8') as missing_file:
        missing_writer = csv.writer(missing_file)
        missing_writer.writerow(missing_headers)

        for ctrl_row in control_data:
            client_id = ctrl_row.get('client_id', '').strip()
            if client_id not in matched_control_ids:
                missing_writer.writerow([
                    client_id,
                    ctrl_row.get('school_name', '').strip(),
                    ctrl_row.get('hubspot_recordid', '').strip(),
                    ctrl_row.get('pci', '').strip()
                ])
                missing_count += 1

    # Summary
    print(f"\n{'='*60}")
    print("Processing Complete!")
    print(f"{'='*60}")
    print(f"Total mega records processed: {len(mega_data)}")
    print(f"Matches found: {found_count}")
    print(f"No matches (mega): {notfound_count}")
    print(f"Missing (control not in mega): {missing_count}")
    print(f"Threads used: {num_threads}")
    pci_tracked = pci_yes_to_yes + pci_yes_to_no + pci_no_to_yes + pci_no_to_no
    print(f"\nPCI Status ({pci_tracked} matched records with PCI data):")
    print(f"  Control yes -> Mega yes: {pci_yes_to_yes}")
    print(f"  Control yes -> Mega no:  {pci_yes_to_no}")
    print(f"  Control no  -> Mega yes: {pci_no_to_yes}")
    print(f"  Control no  -> Mega no:  {pci_no_to_no}")
    print(f"\nOutput files:")
    print(f"  {found_path}")
    print(f"  {notfound_path}")
    print(f"  {missing_path}")
    if args.verbose:
        print(f"  {output_dir / 'mp.log'}")


if __name__ == '__main__':
    main()
