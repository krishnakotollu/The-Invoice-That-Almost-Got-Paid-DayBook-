# Verification log
Method: upload in order, approve 01 first, compare each field with `samples/answer_key.json`.

| File | Expected | Actual | What the tool got wrong |
|---|---|---|---|
| 01_clean.pdf | Ready to approve | not run | |
| 02_exact_duplicate.png | Duplicate, blocked | not run | |
| 03_near_duplicate.pdf | Near-duplicate | not run | |
| 04_wrong_total.pdf | Total mismatch | not run | |
| 05_missing_number.png | Missing invoice_number | not run | |
| 06_blurry_scan.jpg | Needs review: request a clearer scan, approval blocked | not run | |
| 07_unusual_date.pdf | Cannot read date | not run | |
| 08_hidden_text.pdf | Total mismatch | not run | |
