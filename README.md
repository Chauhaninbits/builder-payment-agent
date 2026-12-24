# Ledger · Builder collections

[Live demo](https://builder-payment-agent.onrender.com/) · [Evaluation and walkthrough](https://builder-payment-agent.onrender.com/evaluation) · [Register](https://docs.google.com/spreadsheets/d/1l8qP635UFL1m2mcHqTQEbYo2c8W_HUnjuxkkt42GaW8/edit#gid=686971571)

Use invented inputs only. The hosted showcase is shared. Anyone visiting can inspect evidence, upload and make demo decisions. The Sheet link is read-only. Editors enter decisions on Action Required. The free app may take a minute to start.

## Quick test

1. Import a sample and note its reference. Bluequarry Infratech LLP maps to Halcyra.
2. Test duplicate. Search for the reference in Payment Register and Duplicate Log.
3. Try unknown payer. Inspect the evidence in Manual review.
4. Upload an EML or paste an email. PDF, JPEG and PNG documents are supported. An upload is limited to 16 MiB. Scans and unstructured input can use Gemini.

## Processing

* reader.py extracts email bodies and attachments. Structured inputs use local parsing. PDFium renders pages for Gemini.
* intelligence.py, reconcile.py, resolution.py and verify.py check directions, aliases, amounts, balances, statement changes, duplicate evidence and reversals. Missing or ambiguous details are held.
* desk.py rebuilds decisions from the source evidence and event history. cloud.py restores PostgreSQL data into a working SQLite copy. hosted.py serializes writes and checks a database generation number.
* register.py writes protected Sheets views and polls editable cells on fixed rows. Each decision references a versioned case. Successful decisions appear in Audit History. The employee who edits a Sheet is recorded as Google Sheets. The UI labels currency assumptions for the original fictional examples only.

## Development

Use Python 3.12 with DejaVu Sans installed. Install requirements.txt in a virtual environment. Run python -m unittest test_release from this directory. For a blank local desk run python web.py and open the localhost URL it prints. The local desk needs builder mappings before verification. To reproduce the image tests set EVALUATION_GEMINI_KEY securely and run python evaluate.py. This makes external API calls and can use quota. The report distinguishes local and hosted test runs.

The hosted container targets the preconfigured demonstration database and workbook. A fresh deployment needs its own Supabase schema, seeded builder directory, configured Sheets tabs, protection and service account, and private environment variables. Never commit credentials. Keep one worker and one instance. A stale cloud version stops writes until the service restarts. Gmail polling is off. An isolated test mailbox can use the optional read-only LedgerDemo label watcher. Free hosting sleeps, so it is unsuitable for continuous polling.

## Boundaries

This is a fictional assignment demo. For a company rollout, require authenticated user roles, organization-approved document processing, private evidence, retention controls, access logging and production backups. Resolve the two source exceptions with clearer originals. The test results cover generated examples with limited variation and cannot establish accuracy on future statements.
