# The-Invoice-That-Almost-Got-Paid-DayBook-
The Invoice That Almost Got Paid: DayBook

DayBook reads supplier PDFs and scans, extracts invoice fields, and shows a clerk what looks safe to approve and what needs a human look.

Status: incomplete. app/main.py, app/db.py, app/models.py and requirements.txt are not yet in the repository, so the app does not run.

The problem, in my words

A council's accounts team retypes hundreds of supplier invoices a week. Mistakes slip through, and last month one invoice was paid twice. A clerk needs extracted data they can check and trust.

Questions I asked (and the answers), and questions I'd still ask

I had only the written brief, so no answers were received. I would still ask:

How did the double payment happen, and where is the payment history?
May invoices be sent to a cloud AI? Where must data stay?
Are purchase orders required? Is there an approved supplier list?
What amount needs a second approver?
How long must records be kept?
Assumptions I made
A person makes every decision; nothing is paid automatically.
Defaults are UK style: GBP, day-first dates, £10,000 high-value limit, 180-day old-invoice warning. These need confirming with the council.
Demo data is fictional.
What I built and how to run it
File	Purpose
app/extractor.py	Reads PDF text; OCR for scans with rotation and skew correction
app/parser.py	Extracts fields from text
app/llm_extractor.py	Optional Gemini extraction
app/validator.py	Duplicate, supplier, bank, arithmetic, date and quality checks
static/	Clerk screen (HTML, CSS, JavaScript)

Once the missing files are added: install Python 3.10+ and Tesseract OCR, then

pip install -r requirements.txt
uvicorn app.main:app --reload

Open http://localhost:8000.

Optional settings (environment variables): GEMINI_API_KEY, GEMINI_MODEL=gemini-3.5-flash-lite, HIGH_VALUE_THRESHOLD, STALE_INVOICE_DAYS. The code still defaults to the retired gemini-2.5-flash, so set the model. Without a key, extraction is local. With a key, document images and text go to Google.

Free hosting: a Docker web service on Render, with Tesseract installed in the Dockerfile. The free plan sleeps when idle, has little memory and loses local files on restart. Hugging Face Docker Spaces need a paid plan.

How I checked it works

The code was reviewed with AI help. Parts of parser.py and validator.py were run using stand-ins for the missing modules. The full app, OCR and screen were not tested.

Known errors, not yet fixed:

Consecutive invoice numbers can be blocked as duplicates.
Indian number format (1,00,000.00) is read as 0.00.
Unreadable dates raise no date warning.
Some minus sign positions are lost.
Vendor names containing "Oakridge" can be missed.
The screen lets a clerk override a hold.
Approval can use an outdated status just after an edit.
Some AI replies can crash extraction.

Other limits: no login; ₹ is labelled GBP; Invoice: INV-55 is not recognised.

How I used AI tools

AI tools were used to generate code and documentation, and to review the code for the errors above.

What I'd do next with more time
Add the missing files and fix the errors above, starting with duplicates and holds.
Test at least 5 clean and messy invoices and record what the tool gets wrong.
Add login, approver identity and a hosted database
