# MegaParse (mp)

A CLI tool for reconciling PCI compliance data between your client database and MegaPlanit reports.

## Problem

Organizations managing PCI compliance for multiple clients face a recurring challenge: matching business names across disparate data sources. Client names in your database rarely match exactly with DBA (Doing Business As) names in compliance reports. Manual reconciliation is time-consuming and error-prone.

## Solution

MegaParse automates the matching process using a multi-tier approach:

1. **Programmatic matching** - Normalization, abbreviation expansion, and fuzzy string comparison
2. **AI-powered fallback** - OpenAI integration for ambiguous matches that programmatic methods miss

The tool processes your control file against MegaPlanit data, calculates current PCI status from SAQDD expiration dates, and generates actionable reports.

## Installation

```bash
git clone https://github.com/msifoss/mega.git
cd mega
pip install python-dotenv pyyaml openai
```

## Configuration

1. Create `.env.local` with your OpenAI API key:
```
OPENAI_API_KEY=sk-...
```

2. Customize matching behavior in `config.yaml`:
   - OpenAI model and parameters
   - Confidence thresholds
   - Prompt templates for AI matching
   - Abbreviation expansions
   - Stopwords for normalization

## Usage

```bash
python src/mp.py -c <control-file> -m <mega-file> -o <output-dir> [-v] [-t <threads>]
```

### Arguments

| Flag | Description |
|------|-------------|
| `-c, --control` | Control file (client database export) |
| `-m, --mega` | MegaPlanit report file |
| `-o, --output` | Output directory for results |
| `-v, --verbose` | Enable verbose logging |
| `-t, --threads` | Number of threads for parallel processing |

### Example

```bash
python src/mp.py -c clients.csv -m megaplanit.csv -o output -v -t 4
```

## Input File Formats

**Control file** (your client database):
```
client_id, school_name, hubspot_recordid, pci
```

**Mega file** (MegaPlanit export):
```
MerchantID, DBA, SAQDD
```

## Output Files

| File | Contents |
|------|----------|
| `found.csv` | Matched records with calculated PCI status |
| `notfound.csv` | MegaPlanit records with no match in control file |
| `missing.csv` | Control records with no match in MegaPlanit |
| `mp.log` | Detailed processing log (verbose mode) |

## How Matching Works

### Programmatic Matching

1. **Normalization** - Uppercase, remove punctuation, expand abbreviations
2. **Exact match** - Compare normalized strings
3. **No-space match** - Handle concatenated names ("HappyLee" vs "Happy Lee")
4. **Substring match** - One name contains the other
5. **Word overlap** - At least 2 significant words in common

### AI Matching

When programmatic methods fail, the tool sends the unmatched name along with all possible matches to OpenAI. The prompt instructs the model to consider:

- Abbreviations and acronyms
- Word order variations
- Legal suffixes (LLC, Inc)
- Spelling variations
- Partial matches

## PCI Status Calculation

PCI status is determined by comparing the SAQDD (SAQ Due Date) against today's date:

- **Future date** → `yes` (compliant)
- **Past date** → `no` (expired)

The summary report shows status changes between your control file and the calculated status:

```
PCI Status (321 matched records with PCI data):
  Control yes -> Mega yes: 114
  Control yes -> Mega no:  40
  Control no  -> Mega yes: 15
  Control no  -> Mega no:  152
```

## Performance

For large datasets, use the `-t` flag to enable multi-threaded processing:

```bash
python src/mp.py -c clients.csv -m megaplanit.csv -o output -t 8
```

Threading is particularly effective when OpenAI fallback is triggered frequently, as API calls can run in parallel.

## License

MIT
