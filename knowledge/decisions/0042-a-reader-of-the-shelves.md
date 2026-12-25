---
type: Architecture Decision
title: "0042 An agent reads the shelves for every line, and the code buys"
description: Each line of a list is read by a model that looks at the products on sale in every chain and marks which of them are what the line asks for; the code keeps amounts, prices and the plan.
tags: [decision, agents, recommender, llm, evaluation]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-25T09:00:00+01:00
sources:
  - id: reader
    resource: ../../backend/src/smart_basket/reader/service.py
    title: The reader
  - id: questions
    resource: ../../backend/src/smart_basket/reader/reading.py
    title: Its two questions and their checks
  - id: exams
    resource: ../../backend/src/smart_basket/seed/data/agent_exams_es.json
    title: The scores of every exam
---

# Context

The rules read a line as a category plus leftover words ([decision 0040](/decisions/0040-a-line-buys-what-it-says.md)). On bare names («leche entera») they were right more than nine times in ten. On 300 lines written blind as people write their lists, with the comments, slips and nicknames of real life, they bought the right thing in 52 % of them: «sobres felix», «rodillo quitapelos» or «pilas para el mando» have no word the catalog knows, or have one that points to another shelf.

Another rule per failure does not end: the next list brings new words. What was missing is what a person does in the shop, which is to look at the shelf and take what the note meant.

# Decision

1. **The reader is an agent with two questions.** First, for the whole list in groups of five lines: which articles each line asks for, what the shopper expects to find, what the labels call it, how much, and whether it is too open to buy. When the catalog has another name for a word of the line («petisuis» is «Petit suisse»), the question says so. A general word that is a shelf of the catalog, such as «fruta», is bought and never left as too open. Then, for each article: a mark for each product shown.
2. **The code finds the products to show.** An index in memory of every product on sale, by the words of its name, its article and its type, gives up to eight products of each chain for the line and its other names, no more than five of the same type so that juice does not hide the oranges of «naranjas para zumo». Those of the brand the line names go first, and up to two more of each chain are of the size it writes or counts: without them the model never saw the carafe of «aceite girasol 5L».
3. **Four marks.** What was expected; a version of it; the closest thing where there is nothing else; another thing. The same article of another brand is noted apart: it is the closest thing when no shop has the brand the line names, and nothing when some does. Each shop sells the best mark it has. The closest thing is offered with what it lacks («No dice «ecológico»: es lo más parecido aquí»).
4. **The code has the last word on what can be checked.** A line «sin gluten» or «sin lactosa» never buys a product whose label does not say so, whatever the model marks, and one «sin sal», «bajo en sal», «0 %», «sin azúcar» or «sin frutos secos» buys it only with a notice. The same article in the same size has the same mark in every shop, and a good mark that stands on a single product stays in its own shop, so that a slip is not bought everywhere. A line, a number or a product that was not in the question is dropped. The model says how the line counts (packs, pieces, a measure, people) and what one piece weighs; the code turns that into packs: «24 latas» are cans and not eight litres in bottles, «el bote más grande» is the largest of each shop, and «bolsas de 30 l» are not thirty litres. Prices, packs and the plan stay in the optimizer.
5. **The shopper has the last word on what they mean.** A type, a brand, a variant or a product chosen by hand is not overridden by the marks.
6. **A line is read once.** The readings are kept by the words of the line, without who wrote it, and serve everybody. They are made again after fourteen days, or when the model or the prompts change; meanwhile the old ones serve.
7. **Nobody waits for the marks.** The list is shown as soon as the lines are read; the products are marked while the shopper looks at it, and the plan waits only for what is left.
8. **The rules stay underneath.** With the reader off, without a key or when the model fails, the rules of decision 0040 read the list as before. They also fill a shop the reader saw nothing in, on the same shelf.

# Consequences

Six exams of 300 lines, each written by an agent that knew nothing of the program, sealed with its SHA-256 before the run and graded by other agents that saw what the writer had meant and what the app bought in each chain:

| Exam | What read the lines | Right | Right or debatable | Wrong | Bought nothing |
| --- | --- | --- | --- | --- | --- |
| 1 | The rules | 52.3 % | 71.7 % | 74 | 11 |
| 2 | The reader, first version | 60.3 % | 78.0 % | 60 | 6 |
| 3 | The reader, second version | 61.3 % | 88.3 % | 30 | 5 |
| 4 | The reader, third version | 66.3 % | 86.7 % | 37 | 3 |
| 5 | The reader, prompts version 9 | 67.7 % | 88.7 % | 32 | 2 |
| 6 | The reader, prompts version 12 | 63.3 % | 87.7 % | 36 | 1 |

Each exam has new lists, and with 300 lines a score moves about five points either way: from the rules to the reader the improvement is real, between two in a row it may not be. The last three are the same score within that margin: together, 592 of 900 lines right (65.8 %) and 789 right or debatable (87.7 %). Correcting the repeated failures of the fifth fixed those lines and did not raise the score of new ones. The same 300 lines read twice bought something different in some chain in about 60 of them, so part of the difference is the model answering differently. After the sixth only one thing changed: a line «bajo en sal», «0 %», «sin azúcar» or «sin perfume» gets a product whose label does not say so only with a notice; that version has no blind score.

- **Where the limit is.** A reference of 6,445 products of 99 lines was marked by a larger model. The marks of the reader score 0.880 against it. More effort (0.882) or three votes (0.882) give nothing; being told what the writer meant gives 0.913. What is missing is knowing what a person meant by «gulas» or «danoninos», not looking harder at the shelf.
- **Marks need reasoning.** Without it the model lost its place in the numbered products and gave a product the mark of its neighbour.
- Reading a list of fifteen lines takes about six seconds; its products are marked while the shopper looks at it.
- **The agent names several products at once and they are read at once.** A message that added two products nobody had asked for took 24 seconds. They were read one after another, and the request held the very row the marks were being written on, so it waited until its limit. The type shown is now written in its own transaction: the same kind of message takes about 13 seconds.

- A line nobody wrote before costs two calls and a few seconds; one already read costs nothing.
- What a line buys can be explained: the marks of every product are in `article_mark`.
- The same line can be marked slightly differently on another day: marks are kept so that the answer does not change between two plans.

# Revisit when

- The blind score of new lists stops improving with the reader and the failures are of the catalog.
- The cost per new line matters: a smaller model, or fewer products shown.
