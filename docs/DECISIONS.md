# Decisions, in simple words

For each part: what it does, why it was chosen, and why not the other option.

## The main idea

**The AI proposes, code verifies.** AI is good at reading messy text and bad at being trustworthy. So the AI must give a value
and copy the exact words that prove it. Then `proof.py` finds those words in the source and reads the value again with plain patterns.
If the two do not match, the claim is thrown away.

*Reading in place* is the important detail. If the text says "booking amount 5 lakh" and the AI quotes only "5 lakh", our code
looks at the full text around the quote, sees "booking", and rejects it.

- **Why not ask a second AI to check the first?** It can make the same mistake, costs more, and cannot be tested exactly.
- **Why not only patterns?** They miss unusual wording. In the held-out evals they understood 88% of the fields.

## Three planes

| Plane | Speed | Why it is separate |
|---|---|---|
| Query | seconds | A person is waiting |
| Data | background | Reading and merging can be slow, and must not slow the person down |
| Action | minutes to hours | A broker may not answer. It must survive restarts and never act without approval |

- **Why not one big loop?** A restart in the middle of a call would lose everything.
- **Why not separate services?** Two processes and one database are enough, and easier to run and explain.

## One small agent loop, not many agents

The AI gets three tools: search store, search web, finish. It has at most 6 steps and 2 searches. It chooses only *what to search for*.
Code decides when a search is needed, filters, checks and ranks.

- **Why not let the AI run everything?** Then a must-have could be broken because the AI "felt" it was fine. SQL cannot do that.
- **Why not LangChain?** The loop is about 30 lines. A framework would hide the part I most need to explain.
- **Prompt injection:** the agent sees only our own counts, never web text. A page saying "ignore your rules" reaches only the reader,
  whose output must pass the proof check.

## Postgres for everything

Data, queue, call workflow and vectors live in one database.

- **Why not Redis or Kafka for the queue?** Saving a message and queueing it happens in *one transaction*: both or neither.
  With two systems, a crash in between loses work. Kafka is for a scale this does not have.
- **`FOR UPDATE SKIP LOCKED`** lets several workers read one table. Each takes a different row instead of waiting.
- **Leases:** a worker borrows a row for a limited time. If it dies, the time runs out and another worker takes over.
- **Why not Temporal for the workflow?** It solves this well, but it is another server to run. Six states fit in one table.
- **Why not a vector database?** After the SQL filter only a few hundred rows are left. pgvector is enough.

## Facts, not just columns

Each value is a row in `facts` with its quote and document. The `listings` table is only a summary that code rebuilds from facts.

- **Why not simply update the listing?** When two brokers give two prices, overwriting would destroy the evidence.
- **Who wins?** Broker call, then broker message, then pasted listing, then web. If equal sources disagree, the value is unknown.
- **NULL means unknown.** SQL uses `floor IS NULL OR floor <> 0`, so a home is not lost because a message forgot the floor.

## Three answers: confirmed, unknown, contradicted

Yes/no is not enough, because "nobody said" is different from "no". Contradicted homes are dropped. Unknowns become questions
for the broker. A home is "Recommended" only when every must-have is confirmed; otherwise it is "Best so far".

The filter runs twice, in SQL (fast) and in the verifier (exact). One bug cannot break a must-have alone.

## Merging duplicates carefully

Locality, building, BHK, area (2%) and price (3%) must match, and the floor must not differ. If something is missing we only write
"possible duplicate". Two homes in one message are never merged.

- **Why so strict?** A missed merge shows a home twice. A wrong merge mixes the facts of two homes, which is a lie.
- **Why not embeddings for this?** Two flats in one building have almost the same text, so they look identical to a vector.
- Carpet and super built-up area are never compared: they differ by 20 to 30% for the same flat.

## Calls: approval and never twice

- **Approval is checked in three places:** the button sends back the exact questions shown, the code moves the job to `queued` only from
  `needs_approval`, and a database rule refuses any unapproved call even if the code has a bug.
- **One job per broker per request,** using a unique key. Two homes from one broker become one call.
- **Save, then dial.** The state is saved as `calling` before dialling. After a crash we ask the provider if the call went out.
- **Honest limit:** no system can guarantee "exactly once" with the outside world. If a real call is unclear, the job stops for a person.
  A missed call is better than calling a broker twice.
- **Fixed script, no AI talking.** You approved exact questions, so exactly those are asked. The first sentence says it is an AI.
- **Code writes the questions** from the unknown facts, so they are always relevant and predictable.

## Web search: only the result text

Property portals do not allow scraping, so result pages are never opened. Firecrawl returns page excerpts by default
(`highlights`), so that is switched off, and a test checks it. Searches are cached for 24 hours. The limit of 10 a minute is
counted in the database, because the web app and the worker share it.

**Index pages.** The first real search returned mostly pages that list many homes, with several homes in one line of text. Reading the line as a
whole gave one home the price of another. Every quote was real, but the home was not. So code now cuts such text at ";" and "...", and
accepts facts only from a piece that shows no sign of a second home. Only the city may come from the page title.

- **Why not skip index pages?** Then almost nothing is left: 8 of the first 10 results were skipped, and the 2 that got through were wrong.
- **Why not let the AI separate them?** It may, but one mistake mixes two homes and the quote check cannot see it.

## Smaller choices

- **Plain SQL, no ORM:** the interesting parts (`SKIP LOCKED`, checks) are SQL, so it is better to see it.
- **Plain HTML and JavaScript:** three small pages need no build step. Outside text is added with `textContent`, so a listing cannot run code.
- **Rules without a key:** the project runs for anyone, and gives the AI a baseline to beat.
- **Phone numbers are removed before the AI or the traces see the text.** Neither needs them.
- **Real Postgres in tests, fake AI:** locks and transactions cannot be tested with a fake database. A fake AI makes tests fast and repeatable.

## What went wrong while building

1. "78 lakh + 3 lakh parking" was read as 3 lakh. Now there is a test.
2. Two flats with the same wording in one message were refused, because the check compared words, not positions.
3. A safety test passed even with the safety rule removed. Rules were then removed on purpose to find such weak tests.
4. The page showed `[object HTMLSpanElement]`. All tests were green; only opening the page showed it.
5. The first eval run had one must-have violation: "teen kamre" (three rooms) was not understood.

6. This guide said a message and its queue row were saved in one transaction, but the code used two. Checking the guide against the
   code showed it. It is fixed and has a test.

7. The first real web search gave two homes, both wrong: facts of neighbours on an index page were mixed. The made-up test data had been too tidy.

## If this had to grow

Real migrations, login, a check of broker answers against past reliability, and a separate worker for calls. The planes stay the same.
