# The Invoice That Almost Got Paid: DayBook

## The problem, in my words
A council's accounts team retypes hundreds of supplier invoices a week. Mistakes slip through, and last month one was paid twice. A clerk needs extracted data they can trust, with a clear signal of what needs a human look.

## Questions I asked (and the answers), and questions I'd still ask
I had only the written brief, so no answers were received. The questions and what I assumed instead are in [QUESTIONS.md](QUESTIONS.md).

## Assumptions I made
- One invoice per file, one clerk, a person approves every invoice.
- Dates are day first; tax is added on top of line amounts.
- No purchase order, supplier list or payment history is available.
- Prototype uses fictional invoices only.

## What I built and how to run it
A Streamlit app: upload a PDF or scan, see it beside editable fields, and get "Ready to approve" or "Needs review" with reasons.

- A vision model (Gemini) reads the invoice twice. Plain Python decides what needs review.
- Checks: required fields, arithmetic, dates, duplicates and near-duplicates in SQLite, blur, and hidden PDF text.
- Exact duplicates and unclear scans cannot be approved.

Run it:

    pip install -r requirements.txt
    streamlit run app.py

First create `.streamlit/secrets.toml` with `GEMINI_API_KEY = "your-key"`. `GEMINI_MODEL` changes the model.

Deploy on Render (Python): build `pip install -r requirements.txt`, start `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`, and add `GEMINI_API_KEY` under Environment.

Known limits: no login; SQLite can be wiped on free hosting; the blur cut-off is tuned on synthetic files; hidden-text detection can miss tricks; two reads can share a mistake; free-tier AI may use submitted data.

## How I checked it works
- `pytest` (install `pytest`) tests the rules with hand-made data.
- The page, blur check and hidden-text check were tested with a simulated AI and synthetic files.
- Real AI extraction is **not yet verified**. See [VERIFICATION.md](VERIFICATION.md) for the 8 test invoices and results.

## How I used AI tools
I used Claude to write the code, rule tests, synthetic invoices and this documentation. The app uses Gemini to read invoices.

## What I'd do next with more time
1. Test on anonymised real invoices and measure field accuracy.
2. Add login, approver identity and a hosted database.
3. Check against purchase orders, the supplier list and payment history.

## Demo: <link to a 3–5 minute video>
