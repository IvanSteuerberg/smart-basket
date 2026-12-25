---
type: Architecture Decision
title: "0042 An agent reads the shelves for every line, and the code buys"
description: Each line of a list is read by a model that looks at the products on sale in every chain and marks which of them are what the line asks for; the code keeps amounts, prices and the plan.
tags: [decision, agents, recommender, llm, evaluation]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-25T21:00:00+01:00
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
2. **The code finds the products to show.** An index in memory of every product on sale, by the words of its name, its article and its type, gives up to eight products of each chain for the line and its other names, no more than five of the same type so that juice does not hide the oranges of «naranjas para zumo». Those of the brand the line names go first, and up to two more of each chain are of the size it writes or counts: without them the model never saw the carafe of «aceite girasol 5L». A second look follows: the shops where nothing good was found are searched again on the shelves where the others had it.
3. **Four marks.** What was expected; a version of it; the closest thing where there is nothing else; another thing. The same article of another brand is noted apart: it is the closest thing when no shop has the brand the line names, and nothing when some does. Each shop sells the best mark it has. The closest thing is offered with what it lacks («No dice «ecológico»: es lo más parecido aquí»). Among products with the same mark in a shop, the one whose name says the most words of the line goes first, unless it costs more than 1.6 times as much.
4. **The model says what a label has to say, and the code reads the labels.** Next to each article come its demands: the words of the line («posparto», «para sushi», «sin cuajo animal», «Relec») and the ways a label has of saying them («postparto», «maternidad»). A product whose name says none of them is no more than the closest thing, and the shopper is told which one is missing. A demand counts only when the label of a good product says it, because nothing lacks a word no label uses: one shop is enough for how a thing is («de Burgos»), two for what it is used for («para sopa»); what a line wants none of and its brand always count. Amounts, sizes and packs are never demands.
5. **The code has the last word on what can be checked.** A line «sin gluten» or «sin lactosa» never buys a product whose label does not say so, whatever the model marks, and one «sin sal», «bajo en sal», «0 %», «sin azúcar» or «sin frutos secos» buys it only with a notice. The same article in the same size has the same mark in every shop, and a good mark that stands on a single product stays in its own shop, so that a slip is not bought everywhere. A can is not a bottle: where the line says one and the label the other, it is the closest thing. Two articles of a line that come with the same text are split by the line itself («platos de cartón y vasos»). A line, a number or a product that was not in the question is dropped. The model says how the line counts (packs, pieces, a measure, people) and what one piece weighs; the code turns that into packs: «24 latas» are cans and not eight litres in bottles, «el bote más grande» is the largest of each shop, and «bolsas de 30 l» are not thirty litres. Prices, packs and the plan stay in the optimizer.
6. **The shopper has the last word on what they mean.** A type, a brand, a variant or a product chosen by hand is not overridden by the marks.
7. **A line is read once.** The readings are kept by the words of the line, without who wrote it, and serve everybody. They are made again after fourteen days, or when the model or the prompts change; meanwhile the old ones serve.
8. **Nobody waits for the marks.** The list is shown as soon as the lines are read; the products are marked while the shopper looks at it, and the plan waits only for what is left.
9. **The rules stay underneath.** With the reader off, without a key or when the model fails, the rules of decision 0040 read the list as before. They also fill a shop the reader saw nothing in, on the same shelf, and with the same notice when the label does not say what the line demands.

# Consequences

Ten exams of 300 lines, each written by an agent that knew nothing of the program, sealed with its SHA-256 before the run and graded by other agents that saw what the writer had meant and what the app bought in each chain:

| Exam | What read the lines | Right | Right or debatable | Wrong | Bought nothing |
| --- | --- | --- | --- | --- | --- |
| 1 | The rules | 52.3 % | 71.7 % | 74 | 11 |
| 2 | The reader, first version | 60.3 % | 78.0 % | 60 | 6 |
| 3 | The reader, second version | 61.3 % | 88.3 % | 30 | 5 |
| 4 | The reader, third version | 66.3 % | 86.7 % | 37 | 3 |
| 5 | The reader, prompts version 9 | 67.7 % | 88.7 % | 32 | 2 |
| 6 | The reader, prompts version 12 | 63.3 % | 87.7 % | 36 | 1 |
| 7 | The reader, prompts version 15 | 59.7 % | 84.3 % | 39 | 8 |
| 8 | The reader, prompts version 17 | 62.7 % | 84.7 % | 39 | 7 |
| 9 | The reader, prompts version 19 | 67.0 % | 86.7 % | 36 | 4 |
| 10 | The reader, prompts version 20 | 62.0 % | 84.0 % | 45 | 3 |
| 10 | The reader, prompts version 21 | 69.7 % | 90.3 % | 27 | 2 |

Each exam has new lists, and with 300 lines a score moves about five points either way: from the rules to the reader the improvement is real, between two in a row it may not be. Exams 4 to 9 are the same score within that margin: together, 1,160 of 1,800 lines right (64.4 %) and 1,556 right or debatable (86.4 %). Correcting the repeated failures of an exam fixed those lines and did not raise the score of new ones.

To compare two versions without the luck of the lists, both bought the lines of the seventh and of the eighth exam, new to both, and other agents chose blind the better purchase of each line that differed:

| Lines of | New version | Previous version | New better | Previous better | Equal |
| --- | --- | --- | --- | --- | --- |
| Exam 7 | 15 (second look, words of the line) | 13 | 84 | 66 | 25 |
| Exam 8 | 17 (what a label has to say) | 15 | 74 | 76 | 32 |

Neither difference is larger than chance. The demands of a label stay for what they tell, not for the score: that a pad is not «posparto» or that no label says «sin cuajo animal». After the eighth exam only the brand changed: a product that says nothing of the brand a line names is told as of another brand by the code, because the model had taken other hand creams for «neutrogena». Nor does a product the model was not shown inherit the mark of its article when it is of another brand: «monster» had bought Rodeo, which shares the article «bebida energética».

Three rules of the code came with them before the ninth exam, each measured on the reference below (ten saved readings of 99 lines): a beer without alcohol or a coffee without caffeine that nobody asked for is another thing, and what has no sugar, lactose or salt is only a version (13 readings better, 1 worse); and a version that stands where no shop has the thing expected, while three shops agree on the shelf, is only the closest thing (36 better, 1 worse). The demands of a label were said by two shops at first; asking only one of how a thing is took the notices from 12.4 % to 14.5 % of what was bought in the lists of four exams, most of them origins and varieties («de León», «raza grande»). An article called open, although one of the names the model gave is written in the line («mi champú»), is not: the shopper would have been asked what it is.

Two things changed after the ninth exam and have no blind score. What a line asks for by diet or certificate («vegano», «halal», «ecológico») is told as missing even when no label says it, as what it wants none of. And «de las de Litoral» is no longer taken for a use, which needed two shops to count. Judging a line again without its demand when nothing met it was tried and removed: it found the verdejo of «verdejo que sea vegano», and ham croquettes for «croquetas veganas». Of the eleven lines of that exam that bought nothing, eight name things the catalog does not have (a ham bone, feed for laying hens, Corega powder), where an empty line is the right answer, and two say too little («lo del desayuno del finde»); only the verdejo was a failure.

**A last look at the purchase.** Version 21 asks the model once more, now with the few products each shop would sell for the line, which of them the shopper would send back. A product goes back only when its number and its name agree and the answer returns no more than half; a shop is never left empty by it, and a product is not replaced by one that costs more than twice as much. The same marks were bought with and without that look, and other agents chose blind:

| Version of the look | Lines of | With it better | Without it better |
| --- | --- | --- | --- |
| Marks every product again | Exam 7 | 40 | 51 |
| Names what goes back | Exam 7 | 39 | 35 |
| Never empties a shop (two judges) | Exam 7 | 36 and 35 | 27 and 24 |
| The same, with what is no reason to send back | Exam 8, not used to write it | 28 and 27 | 14 and 15 |

The same version asks again for the lines an answer skipped (three or four in some lists), waits when the provider is busy, and reads small packs as such («zumitos pal cole» are six).

**The tenth exam** was bought by the deployed version 20 and by version 21. On the same 300 lines the wrong or empty ones went from 48 to 29: 28 were mended and 9 broken (sign test, p = 0.003). Two cautions. The judges of the two versions were different agents, and when another two compared both purchases of the 142 lines that differed most, the new one won 69 to 57, which chance explains (p = 0.33). And on the lines of exams 6 and 7 the two versions tied (102 to 114). The improvement is likely, and its size is not settled.

**The same line read twice buys different things.** 267 of 600 lines differed in three or more chains between two readings by the same version. That is why a piece is measured on the same saved marks, and why the app keeps the marks of a line.

After the exam, with no blind score: a thing and its refill are two articles, «4 packs de 3» are twelve, a line that begins with the thing is never too open («helado, algo que les guste a los críos»), and of «4 botellas y 2 de ellas zero» the code takes the two from the four. On 900 lines of earlier exams, read twice by each version, 18 changed their amount steadily, most of them small packs.

- **Where the limit of the marks is.** A reference of 6,445 products of 99 lines was marked by a larger model. The marks of the reader score 0.880 against it. More effort (0.882) or three votes (0.882) give nothing, nor do nine (0.887 to 0.890 over ten readings), nor asking for the name next to each mark; being told what the writer meant gives 0.913. What is missing is knowing what a person meant by «gulas» or «danoninos», not looking harder at the shelf. Nor does the judge gain by seeing the type of each product (0.880), nor the reader by seeing what the shelves hold for the words of the line (0.879 against 0.876).
- **The exams are a little harsh.** They buy for several lists at once, and 58 of 911 lines were bought in some shop before their marks had come, by the rules. In the app, with one list, half the lines are judged in 9 seconds and the slowest took 18; a plan waits 30.
- **Marks need reasoning.** Without it the model lost its place in the numbered products and gave a product the mark of its neighbour.
- Reading a list of fifteen lines takes about six seconds; its products are marked while the shopper looks at it.
- **The agent names several products at once and they are read at once.** A message that added two products nobody had asked for took 24 seconds. They were read one after another, and the request held the very row the marks were being written on, so it waited until its limit. The type shown is now written in its own transaction: the same kind of message takes about 13 seconds.

- A line nobody wrote before costs two calls and a few seconds; one already read costs nothing.
- What a line buys can be explained: the marks of every product are in `article_mark`.
- The same line can be marked slightly differently on another day: marks are kept so that the answer does not change between two plans.

# Revisit when

- The blind score of new lists stops improving with the reader and the failures are of the catalog.
- The cost per new line matters: a smaller model, or fewer products shown.
