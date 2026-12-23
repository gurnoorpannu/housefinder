# Eval report, 2026-12-23

- Read by: **simple text rules (no LLM_API_KEY, so the AI was NOT measured)**
- Code: after commit 9f432f1
- Data: 15 made-up houses, 20 requests. Web search was off.

| Measure | Result | Target |
|---|---|---|
| Houses rightly shown or hidden (filter accuracy) | 255/255 = 100.0% | |
| Must-have fields understood | 65/65 = 100.0% | |
| Asked for missing city or budget | 3/3 | 3/3 |
| Must-have violations among 30 shown houses | 0 | 0 |
| Claims without a source, of 256 | 0 | 0 |
| Houses read from the texts | 15/15 | |
| Wrong facts saved | 0 | 0 |
| Median time per message | 4 ms | |
| Requests over 15 seconds | 0 | 0 |

## What went wrong

Nothing.
