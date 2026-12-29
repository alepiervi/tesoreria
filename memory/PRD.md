# Nureal-Amministrazione (ex Tesoreria di gruppo) – PRD

## Problem statement
"importa app che ho caricato su questa Repo di GitHub https://github.com/alepiervi/tesoreria" — import, make it work, fix any errors.

## Architecture
FastAPI + MongoDB (motor) backend in /app/backend (routers in app/routers, services in app/services, integrations in app/integrations), React CRA + Tailwind frontend. Rules in /app/EMERGENT.md, docs in README.md.

## Done (2026-06)
- Created missing backend/.env (demo providers, SEED_DEMO=true, random JWT_SECRET) and frontend/.env (preview URL)
- Installed missing Python dependencies (et_xmlfile for openpyxl)
- 102 backend tests pass; smoke test of all GET endpoints for 3 roles (backend/tests/test_smoke_all_gets.py)
- Fix: Members page no longer calls /api/members for users who can't manage members

- Real-data mode: demo data wiped, SEED_DEMO=false, demo login hidden; owner now created via developer invite
- Renamed to Nureal-Amministrazione (UI, title, manifest, PDF, email subjects, 2FA issuer); guide texts/videos untouched
- First-use UX: owner welcome + '+ Crea la prima azienda' opens New company modal (/impostazioni?nuova=1); singular/plural fixes; empty chart axis
- Full first-use flow tested (company, manual account, CSV/CAMT/PDF import, invoice, deadline, reconciliation, invite)

- 2026-06: owner always sees every menu section (Layout allow()); 0-company owner gets "Crea prima la tua azienda" on gated pages; new Nureal logo (logo.png, favicon.png/.ico, icons, apple-touch) in login, sidebar, mobile header

- 2026-06: auto-logout after 15 min inactivity (frontend/src/lib/idle.js): shared across tabs, warning 60s before, checks on reopen, login notice

- 2026-06: Developer role (is_developer): former owner converted at startup (DEVELOPER_* env), zero company access (get_memberships/require block), menu limited to Stato del sistema, Errori tecnici (sanitized server+browser errors, collection system_errors), Invito titolare (owner invite -> is_owner + titolare on all companies)

- 2026-06: Mandatory 2FA at every login for all roles (REQUIRE_2FA_LOGIN): forced enrollment with setup_token, 10 single-use recovery codes, TOTP replay protection, code failures count toward lockout, owner can reset collaborators 2FA; invites never give a session; security headers; JWT_SECRET required; developer password only as bcrypt hash (DEVELOPER_PASSWORD_HASH); no passwords in code, README, memory or bundle; owners cannot modify other owners; new companies go to all owners

- 2026-06: Real mode: BANKING/SDI/PAYMENTS/WHATSAPP/EMAIL=none (automatic features hidden, never fake data), manual payment authorization (da pagare + authorized_at, then mark-done), AI=Claude sonnet-5-5 via Emergent key (tools + receipt OCR), owner-managed SMTP mailbox (Aruba preset, encrypted password, test send) in app_settings, SDI info card

- 2026-06: AI usage tracking (ai_usage: tokens only, no content) + owner card "Consumo dell'assistente" in Impostazioni (month cost estimate, by kind/person, 6-month history, optional AI_MONTHLY_BUDGET_USD)

- 2026-06: Provisional passwords: developer creates owners with temp password + lists owners (name/email only) with reset; owner resets collaborators; must_change_password gate (403 except me/password) + ForcePasswordChange screen; reset never touches 2FA

- 2026-06: Provisional passwords expire after 48h (temp_password_expires_at; login, session and change blocked with clear message; badge "provvisoria scaduta"; expiry shown in temp box)

- 2026-06: Bank statement import fix (BPM report): PDF parser reads columns Dare/Avere/Descrizione wherever the description sits (also right of amounts, multi-line, page footers ignored), reads saldo iniziale/finale and checks opening+movements=closing; if it doesn't match or descriptions are missing, re-reads with Claude (cached per file). Excel .xls (xlrd) and HTML-disguised .xls, Excel serial dates, saldo rows. Balance = previous balance + imported movements (first import: opening balance of the file; cards keep the file's debt). Preview lists all rows; possible duplicates (same amount, dates within 4 days) are skipped unless the user ticks «Importa comunque». «Caricamenti» history with «Annulla import» (removes the upload's transactions, fixes balance; blocked if reconciled). transactions.import_id, statement_imports.balance_before_cents

- 2026-06: «Correggi saldo» on manual accounts (PUT /api/bank-accounts/{id}/balance, audit 'saldo_corretto'). Undo of legacy imports (no balance_before_cents) no longer subtracts movements from the balance (caused red balances in production); it leaves the balance and returns check_balance=true.

- 2026-06: PDF phantom movements fix: movements read only inside the movement table (after Dare/Avere header) and stop at Riassunto scalare / prospetti / documento di sintesi; rows whose description has no letters are dropped; balances read from summary boxes (labels row + values row) and labelled amounts, ignoring saldo liquido/disponibile. AI re-read when the check is not ok, used only if its totals match. Import blocked (409) when opening+movements≠closing unless rows are excluded («Non c'è nel file», form `exclude`) or the user confirms (`confirm_mismatch`).

- 2026-06: Cassetto fiscale. Root cause of fake invoices in production: prod secrets had SDI/BANKING/PAYMENTS_PROVIDER=demo. Now demo providers only run with ALLOW_DEMO_PROVIDERS=true (tests); defaults 'none'. Invoice import accepts ZIP (download massivo from Fatture e Corrispettivi, nested zips, metaDato skipped). A-Cube integration (app/integrations/acube.py): active when ACUBE_EMAIL/ACUBE_PASSWORD (+ACUBE_ENVIRONMENT sandbox|production) are set; GET/POST /api/companies/{id}/cassetto[/activate] (BRC + daily schedule), sync-sdi pulls received+issued invoices since acube_last_sync. UI: «Cassetto fiscale» modal on Fatture page. Pending: user A-Cube contract + Delega Unica; credentials via secrets.

- 2026-12: «Controllo incrociato» (/provvigioni/controllo; services/commission_check.py, routers/commission_checks.py). Master = Rendicontazione («codice cliente», more payments per client: base + obiettivo), our file = Daily («Customer no», struttura). One row per client code; paid = sum > 0. commission_tariffs kind=committente (gare, AI draft from PDF, user must confirm) → expected amounts/differences; kind=strutture (own table) → payout = tier amount × ALL paid activations; production = structure or its group (commission_settings.structure_groups), paid only. Outputs: Excel per structure (paid only, never committente amounts), ZIP, internal differences report. Checks saved in commission_checks + commission_check_rows (versioned), recalculable, soft-deleted (deleted_at). Does not create payments/deadlines and does not touch existing Rendiconti. Assumptions to confirm: a client repeated in the Daily counts as one activation (flagged); fixed prizes/penalties in gare are notes only, not calculated. Not yet tested with the user's real files/PDF. Tests: tests/test_commission_check.py, iteration_27.

- 2026-12: Controllo incrociato over multiple months (max 12). User choices: one or more files per kind; thresholds counted month by month; an activation counts in the month the committente PAYS it (first paid month if paid in several). Month per Rendicontazione file chosen by user, or read per row from the «mese» column. Gare/own table chosen per month. Payments outside the period are ignored and flagged. API: POST commission-checks takes month_from, month_to, master[], daily[], options JSON (master_months, tariffs, mappings, review). Old single-month checks normalised in _load_check. Not yet tested with the user's real files.

- 2026-12: Controllo incrociato with multiple gare per month (Fastweb Energia, Fastweb Telefonia, ...). PDF letters uploaded in bulk → AI reads name/month/services/tiers → saved as commission_tariffs status «bozza»; usable only after user confirmation (POST /commission-tariffs/{id}/confirm or PUT). Same PDF refused twice (sha). Service from sheet name: F_1 fisso, M_1 mobile, L_1 luce, G_1 gas, in either file; other sheets ignored and listed to user. Activation = code + service; same code in two services = two activations, both paid to the structure. count_by total/service/row for thresholds. One own table per gara (matched by services). tariffs per month = {gare: [], tables: []}; structures[].parts = production per threshold. Old checks normalised in _load_check. Fixed prizes/penalties still notes only. Not yet tested with real files/letters.

- 2026-12: Controllo incrociato: «Scarica il file unico» = the uploaded Rendicontazione plus a «Struttura» column matched from the Daily (export what=rendicontazione, cc.master_xlsx). Single xlsx keeps formatting, formulas and other sheets; more files are merged (same sheet+headers are appended, «File di origine» column, values only). Uncertain rows are orange with a reason. Originals kept in Emergent Object Storage (integrations/storage.py, commission_checks.master_files), NOT included in the database backup. Checks made before this have no original: user must repeat the check. Not yet tested with real files.

- 2026-12: Controllo incrociato: same client code with different structures in the Daily → Rendicontazione rows are split (cc._units groups base+obiettivo into activations; cc._by_structure assigns by service, offer, then row order with a note). Fewer paid activations than candidate structures and no service/offer evidence → «da verificare», nobody gets it. Same structure (cc._by_offer): different offer/service = separate activations, same offer = one (flagged if paid more times). SUPERSEDES the «one row per code + service» rule. Rows keep master_refs (file/sheet/row) so the unified file shows the structure per row. Old checks are not split: repeat them. Not yet tested with real files.

- 2026-12: Controllo incrociato: real gara letters (Fastweb B2C/B2B = kind committente; GARA_TLS = kind strutture, what WE pay structures). SUPERSEDES earlier threshold rules. (1) PDF read in background: POST read-pdf (kind) → commission_letters status lettura|letta|errore, polled by GET /commission-letters/{id}; one draft per PDF table; matrix prompt (GARE_PROMPT + file name for the month). (2) kind=base table (commission base per offer, valid from month until replaced) used for expected_base; letters hold only threshold amounts. (3) committente thresholds = valid Daily contracts (not KO/in lavorazione/cessata) in their INSERTION month (cc.sale_month: inserimento → attivazione → pay month); gare of months before the period auto-selected from confirmed ones. (4) structure thresholds = third file «Produzione lorda» (rows or totals, commission_checks.production_rows), count_what=shp counts the structure's SHP (0 SHP = first row); without the file: paid activations, SHP not computable. (5) M+6 payments = separate rows status m6, never an activation, own m6_cents for gara and structures. (6) tariff fields: count_what, exclude (Placet), rows.mnp, rows.m6_cents; offers matched by words. Bonus/malus/coupon/extra tokens only in notes. Letters verified against the 3 real PDFs; Rendicontazione/Daily/Produzione lorda not yet tested with real files.

## Mocked (demo providers)
None mocked. Not active by choice: open banking, SDI intermediary, PIS payments, WhatsApp (manual alternatives in place)

## Backlog
- Guide screenshots/videos still show old 'Tesoreria di gruppo' branding (regenerate with tools/guida/cattura.py)
- P1: real open banking, real SDI, real payments with SCA, invite emails, S3 documents
- P2: accounting extensions (inventory, IVA per cassa, reverse charge, consolidation)
