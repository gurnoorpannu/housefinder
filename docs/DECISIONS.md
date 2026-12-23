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

## The homes come from the internet, every time

For every request, code searches the internet through Firecrawl first. The database is not where homes come from. It is where the results are
put, so that each fact keeps its quote and link, and SQL can compare homes with the must-haves.

- **What changed:** at first the web was searched only when fewer than 5 fresh homes were saved. That could show old homes while better
  ones were online, so the rule was removed.
- **Why keep a database at all?** Without it there is no proof to show, no merging of repeated homes, and a broker's answer would be lost.
- **Why does the same search use a saved result for 24 hours?** The free plan is small. A different request always makes a new search.

## Smart questions: a plan, not filters and not SQL

Filters cannot answer "which area is cheap per sq ft?" or "good for my old parents". So the AI turns a question into a small plan:
limits + group by + number to compare + meanings to look for. Code checks the plan and runs it.

- **Why not let the AI write SQL?** It can do more, but a wrong query still returns a confident answer, and it is harder to check.
- **Why not give all texts to the AI?** It is poor at arithmetic, costs more, and can invent numbers. Code does every calculation.
- **Why not only vectors?** Similar meaning is not proof: "3 bathrooms" is close to "big bathroom" but does not say it.
- **Why does code pick the winner?** In a real test the AI gave "the lowest price per sq ft" to a home that states no rate. Every number in
  that answer was real, so checking numbers was not enough. Now code finds the winner and refuses an answer that starts with another one.
- **Why only search text from 99acres?** The site refuses automated requests and I found no public listings API. The "Pull API" document
  online returns enquiries for a seller's own listings, not homes to search.
- **An area needs 3 homes, or an average stated by 99acres,** before it can win. One cheap listing says little about an area.

## When nothing fits: the closest homes

If no home has every must-have confirmed, the page also shows the nearest homes in the same city, and what to change to get each one:
"Raise your budget by ₹8 lakh" or "Choose 2 BHK instead of 1 BHK". If no home fits at all, code makes two more searches at the same time:
one without the budget and one without the BHK.

- **This is an exception to "an over-budget home never appears".** So these homes stand apart, under their own heading, with the broken
  must-have in red, and are never called recommended. If a home surely fits, none of them is shown.
- **Why does code choose them and not the AI?** "How far from the budget" is arithmetic. The advice is true by construction.
- **Go to Listing** opens the page where the home was found. That is often a page with several homes, so the card says what to look for.

## One small agent loop, not many agents

If the first search gives fewer than 5 matching homes, the AI may choose one more, different search. It has two tools: search web and finish.
It chooses only *what to search for*. Code makes the first search, filters, checks and ranks.

- **Why not let the AI run everything?** Then a must-have could be broken because the AI "felt" it was fine. SQL cannot do that.
- **Why not LangChain?** The loop is about 30 lines. A framework would hide the part I most need to explain.
- **Prompt injection:** the agent sees only our own counts, never web text. A page saying "ignore your rules" reaches only the reader,
  whose output must pass the proof check.

## Groq as the main AI, Gemini as backup

On the first day with real keys, Gemini's free plan failed often: "high demand" errors, answers after 12 seconds, and only 20 questions a day
for its better model. Groq answered the same question in under a second. Both have an OpenAI-style API, so only `llm.py` and settings changed.

- **Why a second Groq model?** The free limit (100 requests a day) counts for each model separately, so `gpt-oss-20b` goes on when `gpt-oss-120b`
  is used up. It is smaller, so it comes second, and the same code checks its answers.
- **Why keep Gemini?** Groq's free plan allows 8,000 tokens a minute. When it says no, a second company can still answer. It also gives the
  embeddings, which Groq does not have.
- **A failed service rests for a minute:** it is then asked last, not never. My first version skipped it, and once nobody answered.
- **If both fail:** the simple rules read the text, so the buyer still gets homes.
- **"Must" is decided by code:** some models made "near a school" compulsory, which hides good homes. Now a wish is compulsory only if the
  sentence has a word like "must" or "zaroori".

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

8. The first eval with a real AI looked perfect, but the free limit had refused half of the questions and the rules had answered. Now the
   report says who answered, and the evals wait between questions.

9. OLX ads run together without a separator, so a building got the price of the next ad. Comparing each shown home with its source text
   found it; no test had. The real text is now a test.

## If this had to grow

Real migrations, login, a check of broker answers against past reliability, and a separate worker for calls. The planes stay the same.
