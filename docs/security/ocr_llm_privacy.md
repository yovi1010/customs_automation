# OCR and LLM Privacy Notes

This project can send uploaded customs documents to OCR and LLM providers during
batch extraction. Uploaded PDFs, images, OCR text, and reviewer-provided context
can contain commercial data and GDPR/PII-adjacent details such as company names,
addresses, EORI/VAT numbers, phone numbers, email addresses, invoice references,
goods values, and transport routes.

## Data Flow

- Local text PDFs are read with `pypdf` first when Mistral OCR is unavailable or
  produces no usable text.
- Scanned PDFs may be sent to Mistral OCR as base64 document data when
  `MISTRAL_API_KEY` is configured.
- Extracted OCR text, image payloads, and optional reviewer context are sent to
  the configured LLM provider through `get_llm_provider()` for line-item and
  invoice-date extraction.
- The extraction prompt asks for structured JSON only. Raw provider responses are
  parsed locally and should not be logged with full document contents.

## Provider Region, Storage, and Retention

Provider region, storage, and retention behavior are controlled outside this
codebase by the selected OCR/LLM vendor account and deployment settings. Before
using production documents, configure the provider account for the required data
region, retention window, training opt-out, and logging policy. If a provider
does not offer the required residency or retention guarantees, do not configure
that provider for production OCR.

Application owner deletion and TTL expiry affect local source bytes and derivatives
only. They do not prove deletion from provider request logs, abuse-monitoring stores,
backups, or model-improvement datasets. Each production deployment must retain an
approved provider record stating the account/region, no-training setting, request
and backup retention windows, deletion mechanism, subprocessors, and the date those
assumptions were verified. Provider retention longer than the local packet TTL is a
review blocker unless an approved legal basis and retention policy explicitly allow
it.

## Redaction Options

Some PII-like fields can be redacted before prompt construction when extraction
quality permits, especially email addresses, phone numbers, EORI/VAT labels, and
street-address blocks. Redacting invoice amounts, currencies, company roles, or
goods descriptions can impair customs extraction and should be disabled unless a
review workflow supplies those facts separately.

Recommended production posture:

- Prefer local `pypdf` extraction for text PDFs.
- Use OCR provider retention and region controls for scanned PDFs.
- Keep default logs free of document text, company names, invoice amounts, raw OCR
  payloads, provider response substrings, and exception messages containing input.
- Store redacted audit summaries separately from original uploaded documents.
- Document retention periods for uploaded files, OCR cache text, provider logs,
  and reviewer-confirmed extraction outputs.
