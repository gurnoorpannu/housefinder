# Eval report, 2026-12-23

- Read by: **AI (openai/gpt-oss-120b)**
- 38 AI steps: 38 by openai/gpt-oss-120b, 0 by the backup gemini-3.5-flash-lite, 0 failed (then rules or a retry)
- Code: after commit 9f432f1
- Data: 15 made-up houses, 20 requests. Web search was off.

| Measure | Result | Target |
|---|---|---|
| Houses rightly shown or hidden (filter accuracy) | 253/255 = 99.2% | |
| Must-have fields understood | 64/65 = 98.5% | |
| Asked for missing city or budget | 3/3 | 3/3 |
| Must-have violations among 32 shown houses | 2 | 0 |
| Claims without a source, of 266 | 0 | 0 |
| Houses read from the texts | 15/15 | |
| Wrong facts saved | 3 | 0 |
| Median time per message | 721 ms | |
| Requests over 15 seconds | 0 | 0 |

## What went wrong

- Request 12, "2 BHK in Pune under 95 lakh near metro / make it 3 BHK, up to 1 crore"
  - palm should be hidden
- Request 14, "Flat in Gurgaon, 3 bedrooms, at least 1700 sq ft, below 1.75 cr, gated society"
  - orchid should be hidden
- Request 15, "3bhk whitefield bangalore dedh crore tak, metro ke paas, pet friendly zaroori"
  - features: wanted ['pet_friendly'], got ['near_metro', 'pet_friendly']
  - nice_to_have: wanted ['near_metro'], got []
- Wrong fact: ('palm', 'locality', 'Sector 70 Mohali')
- Wrong fact: ('orchid', 'locality', 'Sector 88 Mohali')
- Wrong fact: ('maple', 'locality', 'Sector 79 Mohali')
