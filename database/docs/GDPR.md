# Personal data in the owners' association database

This describes how the database and API handle personal data, as a starting point for the
association's record of processing (GDPR art. 30). It is not legal advice: have the board, the
administrator and, if you have one, your data protection adviser review it.

## Roles

- **Controller:** the owners' association (*ejerforeningen*), represented by the board.
- **Processors:** the administrator (if it runs or uses this system), the hosting provider and the
  storage provider. Each needs a data processing agreement (art. 28). Keep the database and the
  object storage in the EU/EEA.

## What personal data is where

| Data | Where | Purpose | Legal basis | Kept for |
|---|---|---|---|---|
| Name, e-mail, phone, address of owners, buyers, sellers | `pii.party_identity` only | Running the association, notices, collecting common charges | Art. 6(1)(b)/(c)/(f): membership under the bylaws and the Owner-Occupied Flats Act; bookkeeping | While a member, then as long as accounting records refer to them. Deleted on erasure. |
| Pseudonymous party id | `oa.party`, `ownership`, `sale_party`, `document.party_id`, `charge`/`payment` via unit | Linking records without names | As above | As long as the records it links |
| Ledger entries (`journal_entry`, `journal_line`) | `oa`; lines can carry a unit and a counterparty, never a name | Bookkeeping | Art. 6(1)(c) | 5 years after the financial year; posted entries can't be changed or deleted (bogføringsloven) |
| Ownership periods, sale amounts | `oa.ownership`, `oa.sale`, `oa.sale_amount` | Owner register, arrears settled on sale, price statistics | Art. 6(1)(c)/(f) | Accounting parts: 5 years after the financial year |
| Documents (invoices, sales statements, minutes, photos...), uploaded or generated and archived | Object storage, encrypted; metadata in `oa.document` | Bookkeeping, building records, governance | Art. 6(1)(c) for accounting material, 6(1)(f) for the rest | See `GET /documents/retention-policy` and the table below |
| Text extracted from documents | `oa.document.content_text`, CPR numbers masked; not stored for sensitive documents | Search | Art. 6(1)(f) | Deleted with the document |
| Who accessed which document | `oa.document_access_log`, pseudonymous user ids | Security and accountability (art. 5(2), 32) | Art. 6(1)(c)/(f) | `ACCESS_LOG_RETENTION_DAYS` (default 730) |

**CPR numbers.** An association rarely needs them (*databeskyttelsesloven* § 11). Don't ask for
them. When an uploaded PDF contains one anyway (a sales statement, a court document), the API
masks it in the stored text, marks the document `sensitive` and leaves it out of the search index.
Only the administrator, the auditor and the person themselves can open it.

## Retention

Defaults in `app/retention.py`. The board should confirm or change them and record the decision.

| Kind | Kept | Reason |
|---|---|---|
| invoice, receipt, credit note, statement, sales statement | 5 years after the end of the financial year | Bookkeeping Act |
| owner invoice, payment reminder, sales notice (generated for one owner) | 5 years after the end of the financial year | Bookkeeping Act: invoices to owners and the claims behind them |
| quote | 3 years after the year of issue | Ordinary limitation period |
| letter | 3 years after the year of issue | Correspondence with one person: limitation period |
| contract, insurance policy | Set by hand when it ends (term + 5 years suggested) | Claims after the end |
| valuation report, inspection/condition report, energy label | No automatic deletion | Unit and building history |
| agenda, minutes, notice, bylaws | No automatic deletion | Governance record |
| photo, other | No automatic deletion; deleted at once on an erasure request | Case by case |

Starting classifications: owner invoices, reminders, sales notices, letters, valuation reports,
sales statements, photos and minutes are `personal`; bylaws `public`; the rest `internal`. What is
found in the PDF can only raise it.

The retention job (`python -m app.retention`, daily) deletes the file, its encryption key, its text
and its extracted data once `retention_until` has passed, unless the document is on legal hold.
The metadata row stays (kind, dates, hash, deleted_at) as a record that the document existed and
was deleted.

## Generated documents

The `/generate` and `/owner-invoices` endpoints build letters, invoices, reminders, sales notices,
agendas and minutes from the database.

- **Names only for those who send them.** Names and addresses come from the identity store, and
  only when the caller is the board or the administrator. Anyone else, or `?personal_data=false`,
  gets placeholders such as `[[ejer af lejl. 3B]]`.
- **Rendering keeps nothing.** A rendered PDF is not stored. The one that is sent should be kept,
  because an invoice to an owner is accounting material: `POST /owner-invoices/{id}/archive` or
  `POST /documents/generated`. Archiving gives it the same treatment as an upload: classification
  (`personal`), encryption, retention date, the access log, and the owner as `party_id` so it is
  part of an access or erasure request. The document title carries the invoice number, not a name.
- **Unit with several owners.** `party_id` holds one person. When a unit has co-owners, the archived
  invoice gets no `party_id`; an access request for one of them should also list the unit's
  documents (`GET /documents?unit_id=`).

## Rights of the people concerned

| Right | How |
|---|---|
| Access (art. 15) | `GET /parties/{id}/documents` lists every document about the person (logged). Download each with `/documents/{id}/content`. Identity data: `GET /parties/{id}/identity` (PII service). |
| Rectification (art. 16) | `PUT /parties/{id}/identity`; `PATCH /documents/{id}` for metadata. Documents themselves are not edited; upload a corrected version with `supersedes_id`. |
| Erasure (art. 17) | 1. `POST /parties/{id}/documents/erasure`: deletes what can be deleted now, restricts what must be kept, and lists governance records for the board to decide. 2. `DELETE /parties/{id}/identity` (PII service): removes the name, which makes the remaining records anonymous to everyone without the identity store. |
| Restriction (art. 18) | Documents with a pending erasure request can only be read by the administrator and auditor until the retention job deletes them. |
| Portability (art. 20) | The original PDFs are downloadable. |

## Security measures (art. 32)

- **Encryption at rest:** every file is encrypted by the API with its own AES-256-GCM key before it
  reaches storage. The key is stored encrypted with a master key that lives outside the database
  (`DOCUMENT_MASTER_KEY`). The storage provider never sees content. Deleting a document deletes
  its key, so copies in storage backups can no longer be read.
- **Integrity:** the SHA-256 of each original is stored; a download whose content doesn't match is
  refused. GCM also detects any change to the stored object.
- **Nothing identifying in names:** storage keys are `assoc/<id>/<sha256>`, downloads are named
  `document-<id>.pdf`, titles may not contain CPR numbers, e-mails or phone numbers, and the
  uploader's file name is not stored. PDF author metadata is not stored.
- **Active content:** PDFs with JavaScript, launch actions or embedded files are quarantined and
  not served. Password-protected PDFs are refused, because their content can't be checked.
- **Need to know:** access depends on role and classification (see `app/access.py`). Generated
  documents only name people for the board and the administrator. Owners see
  public documents and documents about themselves. Refused attempts are logged and answered
  with 404, so they don't reveal that a document exists.
- **Separation:** names and contact details are in the `pii` schema, which the API's database role
  cannot read. The access log is append-only for the API role.
- **Logging without content:** the access log stores pseudonymous user ids and document ids,
  never search words or document text.
- **Responses:** `Cache-Control: no-store` and a sandboxing CSP on file downloads.

## Before production

These are open. Until they are done, use the system with test data only.

1. **Authentication.** The API reads the caller from `X-Actor-*` headers, and only when
   `ACTOR_HEADERS_TRUSTED=1`. Replace this with real login (e.g. OpenID Connect) and map users to
   pseudonymous ids. Owners' party ids must come from the login, never from a header they control.
2. **TLS** for the API, the database and the object storage.
3. **Key management:** keep the master key in a secret manager, back it up separately, and plan
   rotation (`key_id` records which key wrapped each document; a re-wrap job is still to be written).
4. **Backups:** encrypt them, keep them for a limited time (e.g. 35 days), and re-run erasures and
   the retention job after any restore.
5. **Malware scanning** of uploads (e.g. ClamAV) before a document is marked available.
6. **OCR** for scanned PDFs, run locally (e.g. OCRmyPDF), not with a cloud service.
7. **Data processing agreements** with the administrator and the hosting and storage providers.
8. **Breach procedure:** report to Datatilsynet within 72 hours where required. The access log
   shows who opened which documents.
