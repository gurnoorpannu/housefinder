# House Finder

An agent that helps home buyers in India. You type "3BHK in Mohali under 90 lakh, not ground floor, near a school".
It searches the internet for real homes, shows the proof for every fact, says what is missing, asks the broker **after you approve**,
then recommends one home and says why the others lost.

**Main rule: the AI proposes, normal code verifies.** Nothing the AI says is shown until code has found the same value at
the quoted place in the source text.

Why each part was built this way: [docs/DECISIONS.md](docs/DECISIONS.md)

## Setup (Mac with Apple silicon)

You need Docker (Docker Desktop or OrbStack) and uv:

```bash
brew install uv
```

Then, in this folder:

```bash
docker compose up -d
```

```bash
./run.sh
```

Open http://127.0.0.1:8000. `run.sh` installs Python packages, creates `.env`, sets up the tables and starts the web app and the
background worker.

It works without any keys: simple text rules replace the AI, and the page says so. For the full version, put these in `.env`
and restart:

- `FIRECRAWL_API_KEY`: a Firecrawl key. It finds the homes on the internet; without it only pasted homes are known.
- `LLM_API_KEY`: a Groq key, the main AI
- `LLM_SECOND_MODEL`: a smaller Groq model on the same key, asked when the main one is out of quota (Groq limits each model separately)
- `LLM_BACKUP_API_KEY`: a Gemini key, asked only when both Groq models are busy or out of quota (optional)

Tests and evals (the database must be running):

```bash
uv run pytest
```

```bash
uv run python -m evals.run
```

## The chat: any question, not only filters

The first page is a chat over homes on 99acres. "Cheap sq ft rate and a big washroom", "which area is cheapest per sq ft?" and
"good for my old parents" all go through the same steps, with no special code for each question:

1. **Plan (AI):** limits, what to group by, which number to compare, and what to look for in the texts (`plan.py`).
2. **Search (code):** two Firecrawl searches limited to 99acres. Only result titles and descriptions are read, never the site's pages.
3. **Calculate (code):** filter, group, middle value per area, sort (`ask.py`).
4. **Meaning (AI + code):** the AI reads the texts and must copy the words that prove a wish. Code checks the quote (`meanings.py`).
5. **Answer (AI + code):** code works out the winners. An AI answer that names another winner, or uses a number that is not in the data,
   is thrown away, and the code's own sentences are shown instead.

The older filter search and "paste a listing" are at `/search`. Limits: result texts are short, so many homes say nothing about a wish;
a question needs up to 4 AI calls, and the free Groq plan allows 100 a day for each of the two models (then Gemini answers); the chat has unit tests and was tried on
a few real Delhi questions, but it has **no accuracy eval yet**.

## Architecture

```mermaid
flowchart TB
  user([Home buyer])
  subgraph Q[Query plane: seconds]
    intent[Intent<br/>text to checked requirements] --> agent[Search the internet, every time<br/>AI may choose one more search]
    facts --> store_search[Retrieval<br/>SQL filter on must-haves]
    store_search --> verifier[Verifier<br/>confirmed / unknown / contradicted]
    verifier --> rank[Rank and recommend]
    verifier -->|nothing surely fits| near[Closest homes<br/>and what to change]
    near --> user
  end
  subgraph D[Data plane: background]
    web[Firecrawl<br/>real listings, result text only] --> docs[(documents)]
    paste[Pasted broker messages<br/>and listings] --> docs
    docs --> events[(events queue)] --> reader[Reader<br/>AI proposes, code checks quotes]
    reader --> resolver[Resolver<br/>merges duplicates] --> facts[(facts and listings)]
  end
  subgraph A[Action plane: minutes to hours]
    plan[Question plan] --> approve{You approve?}
    approve -->|yes| calls[(call_jobs<br/>state machine)] --> provider[Simulated or Twilio call]
    provider --> answers[Answers<br/>AI proposes, code checks quotes]
  end
  user --> intent
  user --> paste
  agent --> web
  rank --> user
  rank -->|what is unknown| plan
  answers --> events
```

Two processes run: the web app (`app/main.py`) and the worker (`app/worker.py`). They share only Postgres.

| File | What it does |
|---|---|
| `ask.py`, `plan.py`, `meanings.py` | The chat: runs the plan; AI question plan; wishes with quoted proof |
| `main.py`, `chat.py` | Web API; one buyer message from start to finish |
| `intent.py`, `models.py` | Buyer's text to checked requirements; the shapes the AI must return |
| `agent.py`, `retrieve.py`, `verify.py`, `rank.py`, `closest.py` | Internet search; SQL filter; must-have checks; order and reasons; near misses |
| `connectors.py`, `web_search.py` | Where text comes from; Firecrawl with cache and rate limit |
| `extract.py`, `proof.py`, `parse.py` | Text to houses; the proof check; reading Indian prices, floors and areas |
| `store.py`, `ingest.py`, `resolver.py`, `events.py` | Facts; saving; merging duplicates; the queue |
| `calls.py`, `questions.py`, `conversation.py`, `providers.py`, `answers.py` | Call workflow; questions; script; phone providers; answers to facts |
| `llm.py`, `rules.py`, `embeddings.py`, `twilio_call.py` | AI client; rules used without a key; optional parts |
| `trace.py`, `db.py`, `config.py`, `text.py`, `worker.py` | Traces; database; settings; small helpers; background worker |

## Eval results

Measured on 23 December 2026. All 15 homes are made up and web search was off. Reports: [ai.md](evals/results/ai.md),
[rules.md](evals/results/rules.md), [rules_holdout.md](evals/results/rules_holdout.md).

| Measure | AI (Groq), 20 requests | Rules only, 20 requests | Rules only, 10 held-out | Target |
|---|---|---|---|---|
| Homes rightly shown or hidden | 253/255 (99.2%) | 255/255 | 129/135 (95.6%) | |
| Must-have fields understood | 64/65 (98.5%) | 65/65 | 30/34 (88.2%) | |
| Must-have violations | **2** | 0 | **2** | 0 |
| Claims without a source | 0 | 0 | 0 | 0 |
| Median time per message | 0.7 s | 5 ms | 4 ms | under 15 s |

- The rules look better on the 20 requests only because they were tuned on them. The held-out column is the honest one for the rules.
- All 38 AI steps in the AI run were answered by Groq, none by the backup or the rules. The times leave out internet search.
- Both AI violations had one cause: the AI wrote "Sector 70 Mohali" as the area and no city, so a Mohali home was shown for Pune. This is
  fixed and has a test, but the AI run was **not repeated** after the fix, to save the free daily limit.
- The held-out requests have not been run with the AI yet: `uv run python -m evals.run holdout`.

## What is simulated or untested

- **Broker calls are simulated.** You play the broker on `/broker`. No phone is used, and the pages say so.
- **Twilio was tested only with a fake**, never with the real service.
- **Internet search and the AI were tested for real** on 23 December 2026: 4 requests (Mohali, Pune, Bengaluru, Noida) gave 23 homes.
  Each was compared by eye with its source text and none mixed two homes. Times: 3.2, 16.5, 17.1 and 5.6 seconds. The two slow ones came
  after the free Groq limit for that minute was used up. After that, the second search was made to stop earlier.
- **`docker compose up` was not run on the build machine**, which had no Docker. The app was tested on Postgres 16 with pgvector.
  The image in `docker-compose.yml` is Postgres 17 and has an Apple silicon version.
- `samples/`, `evals/` and `tests/fixtures/` hold made-up homes.

## Main trade-offs

- **Missing a duplicate is better than a wrong merge.** Unclear pairs are only marked "might be the same".
- **Unknown is better than guessed.** The page asks more questions, but does not invent answers.
- **Postgres does everything** (data, queue, workflow, vectors). One system to run and explain; it would need rethinking at very large scale.
- **Fixed call script.** Less natural than an AI conversation, but the broker hears exactly what you approved.

## Known limits

- Web search gives only short texts. Many are index pages that mention several homes; they are cut into one-home pieces, and unclear
  pieces are skipped. Floor or price is often missing, and the link opens the index page, not the home. Pasted messages give better data.
- "Confirmed" means a source says so. A broker can still be wrong or lie.
- "Last seen" is when we saw the text, not proof that the home is still for sale.
- If the AI misreads a requirement, the results follow the misreading. That is why the page shows "How I understood you".
- Two identical flats in one building, sent by different brokers without floors, would be merged. "Separate them" undoes it.
- 15 seconds is a target, not a guarantee: no second search starts after 6 seconds, but a slow answer can still take longer.
- Free AI plans are small. Groq allowed 100 questions a day and 8,000 tokens a minute, and one house search needs about 3 questions.
  When both AIs refuse, the simple rules answer and the trace says so.
- There is no login. The app answers only on this computer.
- `schema.sql` creates tables but does not change existing ones. After editing it: `docker compose down -v` (this deletes all data).
- Real calls need a check of Twilio's and India's calling rules first.

## 3-minute demo

Use the messages in [samples/broker_messages.txt](samples/broker_messages.txt).

1. **0:00** Paste messages 1 to 5, one at a time, as "Broker message". "A background worker reads them. The AI never sees phone numbers."
2. **0:40** Search `3BHK in Mohali under 90 lakh, not ground floor, near a school`. Palm Heights wins. "Message 4 is on the ground floor
   and 5 is over budget, so neither appears. Messages 1 and 3 were the same flat and got merged. Here is why."
3. **1:10** Open "Proof for each fact". "Every value has the exact words and the source."
4. **1:25** Show Rose Towers: cheaper, near a school, but the floor is unknown. "It says unknown. It does not guess."
5. **1:40** Click "Prepare questions", read them, then approve the Rose Towers call. "Nothing is called before this click."
6. **1:55** On the broker page: Answer, `haan ji available hai`, then `teesri manzil`.
7. **2:20** Go back. Rose Towers is now recommended, with the broker's words as proof, and Palm Heights says why it lost.
8. **2:40** Type `budget 75 lakh`. Both homes go away. Then open the trace link to show each step and its time.
