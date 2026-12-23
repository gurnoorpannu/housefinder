# Eval report, 2026-12-23 (held-out requests)

- Read by: **simple text rules (no LLM_API_KEY, so the AI was NOT measured)**
- Code: after commit 1e8d890
- Data: 15 made-up houses, 10 requests. Web search was off.

| Measure | Result | Target |
|---|---|---|
| Houses rightly shown or hidden (filter accuracy) | 129/135 = 95.6% | |
| Must-have fields understood | 30/34 = 88.2% | |
| Asked for missing city or budget | 1/1 | 1/1 |
| Must-have violations among 19 shown houses | 2 | 0 |
| Claims without a source, of 165 | 0 | 0 |
| Houses read from the texts | 15/15 | |
| Wrong facts saved | 0 | 0 |
| Median time per message | 7 ms | |
| Requests over 15 seconds | 0 | 0 |

## What went wrong

- Request 103, "bhai mohali mein do bedroom ka flat dekh rahe hain, pachaas lakh tak"
  - max_price_inr: wanted 5000000, got None
  - tulip should be shown
- Request 105, "We are retired and can't climb stairs, so ground or first floor only. 3 BHK Mohali 80 lakh"
  - min_floor: wanted None, got 1
  - lily should be shown
- Request 106, "I have 1 crore. Pune. Parking non-negotiable."
  - features: wanted ['parking'], got []
  - nice_to_have: wanted [], got ['parking']
  - teak should be hidden
- Request 107, "3bhk in mohali 95 lakh / actually ground floor is fine but it must have a lift"
  - min_floor: wanted None, got 0
  - max_floor: wanted None, got 0
  - palm should be shown
  - trap should be shown
- Request 109, "2 BHK Electronic City Bangalore 75 lakh, do not show under construction"
  - features: wanted ['ready_to_move'], got []
  - lotus should be hidden
