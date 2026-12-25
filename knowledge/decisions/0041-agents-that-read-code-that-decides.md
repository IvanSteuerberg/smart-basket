---
type: Architecture Decision
title: "0041 The model reads, the code decides, and a blind exam grades both"
description: A shopper's message is read whole into typed orders of a closed catalog that the code checks, applies together and answers for; the price watcher gets its sums done; the values of the catalog are reviewed and corrected with a way back; and every agent is graded with sealed cases written by someone who does not know the program.
tags: [decision, agents, llm, evaluation, bi]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-25T02:00:00+01:00
sources:
  - id: requests
    resource: ../../backend/src/smart_basket/agent/requests.py
    title: Reading a shopper's message into orders
  - id: facts
    resource: ../../backend/src/smart_basket/agent/watcher_facts.py
    title: The arithmetic the price watcher receives
  - id: review
    resource: ../../backend/src/smart_basket/agent/characteristic_review.py
    title: Correcting the values of the catalog
  - id: exams
    resource: ../../backend/src/smart_basket/seed/data/agent_exams_es.json
    title: The scores of every exam
---
# Context

The agents of [0022](/decisions/0022-recommender-agent-and-system-agents.md) passed their own benchmarks (92.9 % of the exceptions, 85.7 % of the anomalies). Those benchmarks offered the model a short list of prepared options, one of them right, so they measured whether it could choose. They did not measure what a shopper meets: a box where anything can be written.

On 2026-12-24 a first exam was written by an agent that had only read a description of the app and not its code: 80 conversations of one to four messages, sealed with their SHA-256 before the agent was run on them. The deployed agent solved **17 of 80** (21 %), and the app without a model 3 of 80. The rules proposed the options before the model saw the message, so an order the rules had not foreseen could not be chosen, and only one thing was done per message.

# Decision

## The recommender agent

1. **The message is read whole, once, into typed orders.** The model gets the list, the settings, the plan, the chains and the conversation, and returns a JSON whose schema only admits the 17 kinds of order that the program can carry out. Several orders per message are normal: «quita el pan, ponme 3 de leche y en coche» is three.
2. **The model never touches the plan.** The code checks each order (does the line exist, is the amount possible, is that a chain), applies all of them with one re-optimization, and applies them one at a time when together they do not fit. What it refuses goes back once, with the reason; what stays refused is told to the shopper, never dropped in silence.
3. **What the code can know, the code decides.** An order on one of two lines that the words of the message fit equally well is refused so that the model asks («el queso», with two cheeses). So is a chain that the message does not name, lifting a limit nobody spoke of, and «quita eso» after adding several things. The limit of chains is lifted before one is left out, whatever the order they were said in.
4. **The conversation is remembered.** The first turn and the last seven, each with what it replaced, so that «como al principio», «lo de la leche como antes» and «los tres que te dije» can be answered. Undoing is an order, whole or of a part, and the code knows how things were.
5. **An answer is made of facts.** Every sentence comes from what the code did, with the new total and time; the model writes only its questions.
6. **A refused grammar is not an outage.** The API compiles the schema into a grammar with a size limit. The orders share shapes to stay under it, and when the server refuses the schema the same schema travels in the prompt and the code validates the answer.

## The price watcher

7. **The code does the sums, the model weighs the evidence.** The watcher receives sentences with the ratios done (price against the median of its segment, size stored against size in the title, whether ten times more or less explains the jump) and the prices the product had before. It classifies; the code checks that the evidence it needs for an alert exists.

## The catalog agent

8. **Values are reviewed by reading, and corrected with a way back.** A reviewer reads every product with the characteristics it holds and names only the false ones. `smart-basket-characteristics correct` checks each correction against the closed list of its family, writes it and saves the rows as they were; `undo-correct` puts them back. The canonicals whose products no longer share their values are then regrouped by the existing audit, which is reversible as well.
9. **A value needs its evidence.** New products get a value only when their name or label says it. The defaults that an earlier model had written where the name says nothing («refresco» without gas, walnuts with salt, chewing gum in the shape of a strawberry) are what the review removes.

## How they are graded

10. **Blind, sealed and opened once.** The writers know what the app does and not how; the file is hashed before the first run; the first score is the one that counts. Once opened, a set is only used to find and fix faults, and its later scores are labelled as such. A new claim needs a new set.
11. **The state is graded, not the prose.** A checker compares the list, the amounts, the settings and whether it asked with what the case expects, after every message; a conversation counts only when every turn is right. Scores carry their 95 % Wilson interval.
12. **Always against something.** The same cases are run on the agent it replaces and on the program without a model, so that the figure says what the agent adds.
13. **The panel shows it.** Scores live in `agent_exam`, loaded with the seed, and in `bi.v_agent_exam`; the Metabase dashboard of the agents opens with them, next to the orders, the latency and the cost of the real use.

# Results

See [Recommender agent evaluation](/evaluation/agent-evaluation.md) and [Price watcher evaluation](/evaluation/watcher-evaluation.md).

# Consequences

* The agent answers in about 1.5 s at the median, with one call per message and a second one only when something was refused.
* The rules that proposed options stay as the reader when there is no model: the app works without one, worse.
* Every new ability is a new shape in the schema, and the grammar has a limit: a new order has to reuse a shape.
* The same family of models writes some of the exams and reads the messages. Writers of another family (Gemini 4 Neon) are used as well, and their cases were not easier or harder.

# Revisit when

* The API changes how it compiles schemas, or a cheaper model reaches the same score on a new sealed set.
* Real messages of shoppers are available with their consent: they are a better exam than any written one.
