---
type: Architecture Decision
title: "0040 A line buys what it says, read from the names on sale"
description: The names of the products on sale, and no longer only the hand-written forms, decide which shelf a line goes to and which of its products it can buy; a number counts pieces, a container means a size, and a line whose words nothing on sale says buys nothing instead of a neighbour.
tags: [decision, recommender, preprocessor, vocabulary, catalog]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-24T21:24:00+01:00
sources:
  - id: shelfwords
    resource: ../../backend/src/smart_basket/vocabulary/shelf_words.py
    title: The catalog as the dictionary of last resort
  - id: build
    resource: ../../backend/src/smart_basket/vocabulary/build.py
    title: Whose word is each one
  - id: catalog
    resource: ../../backend/src/smart_basket/recommender/catalog.py
    title: Which products of the shelf a line can buy
---
# Context

After the catalog moved to article types ([0036](/decisions/0036-disjoint-article-types-and-characteristics.md)), several hundred ordinary lines were asked for in the twelve chains with the exact request the web sends, and every purchase was read by a person's criterion: is this what someone writing that line wants, and in that amount? The unit tests and the author's four lists passed, and still many lines bought something else. The causes were few and general:

* **Words that led to the wrong shelf.** The forms were written for the old leaves. «Clavo» was a word of «Otras especias» and bought turmeric, «polvorones» one of the leaf of Christmas sweets and bought nougat, «romero» led to the dried herbs while every rosemary was filed under other spices, and «maizena», «cabrales» or «tabasco» led nowhere.
* **Neighbours on the right shelf.** The cheapest of «plátanos» was a banana, of «ternera» a liver, of «hamburguesa vegana» a beef one, of «mahonesa light» an ordinary one.
* **Amounts.** «Jamón ibérico» bought a leg, «huevos» one egg of a box whose name was cut at «Docen», «2 cajas de cerveza» two cans, «1/4 de jamón» a quarter of a pack.

# Decision

1. **An article owns its name.** A type with at least five products on sale takes its name from the old leaf that lent it. A leaf that sells the type anyway keeps the word («jamón» on the leaf of serrano ham), except when its name lists several things («Turrones, polvorones y mazapanes»). A form cut in the middle («yogur de fresa con») is no form.
2. **The names on sale are the dictionary of last resort** (`ShelfWords`). When the shelf the forms chose sells nothing named like the line, the line goes to the shelf that does. It takes at least two products and three in ten of those named so; a shelf that sells some keeps the line unless another sells at least eight and five times more. A brand is not taken for the name of a product when the rest of the line already names one.
3. **The meaning of a line is read in all the chains, and bought in the shopper's.** Otherwise a shop with a poor shelf changed what the words meant.
4. **In each shop, what is called like the line goes first**, when at least a fifth of its shelf is. The products that say the whole line win over those that say a part, with the brand counted as part of the name («La Vaca que ríe»).
5. **Some words cannot be ignored.** A vegan line buys nothing rather than meat. Offcuts (liver, bones) are bought by their name only. Numbers that name the product (size 5 nappies, a 24 cm pan, 85 % cocoa, a 9 V battery) pick it. «Light» is applied before the ordinary product is chosen.
6. **The amount is the one a person means.** A container says a size: a case of drinks brings six units or more, a «garrafa» holds three litres or more, a «bote» of pulses is cooked. A fraction before the article is of a kilo. A bare line of a shelf of whole legs and sliced packs is a pack. Without a written amount no line is filled with more than five packs, and never with more than 24.
7. **A nuance few shops write does not leave the others out.** Asked in all the chains at once, «fideos finos» could be bought in one of ten and «leche de avena» in one of ten, because one shop's name repeated the word. `line_words_es.json` says how such words are read: other ways of saying it («cruasán»), words that repeat what the shelf is («leche» on oat drinks) and nuances («finos», «en lata», «ropa negra»). The shops that do not say a nuance offer their closest product, compared as if it cost 1.50 € more and shown with a notice («No dice «finos»»). Every other word stays required: «sin gluten», «de soja» or «manchego» are never replaced. What a shop keeps in its frozen aisle is frozen, whatever its name says.
8. **A named variety is the closest each shop has.** «Queso manchego» is the plain one where there is one, and the cured or reserve one in a chain that sells only that.
9. **The dictionary of last resort does not outsmart the line.** What is out of season is not replaced by its preserve («melocotones» in syrup), the first of two linked nouns is the product («verduras para sopa» are not a soup), and a line of two things has no single shelf.
10. **A product says what it is in its own name.** A value of the catalog that nobody has given to a product still counts when most products of its canonical write it («Molletes», «pastillas»), and a variant of the line is also met by the values («Huevos ecológicos M/L» are organic whatever their size). In a shop with no plain product, the one with the fewest differences is offered with a notice: its only courgette is a «Calabacín verde».
11. **A general line has things it does not mean.** «Pan integral» is not a bag of breadsticks where the shop has bread (`not_meant` in the same file).
12. **One article, one type.** A type left with one or a few products next to a namesake that holds the shelf («Anchoas», 1 against 174) took the line for itself. Those products were moved, and the intake no longer offers an empty type whose namesake has products.
13. **A family without a unit takes that of nearly all its products.** «Vino» or «galletas» compare
    by the litre or the kilo when 80 % of what they hold comes in it, so a bottle whose label hides
    its size does not win for being «one». Bread is bought by the piece and is left out.
14. **The words of the shopper survive the model.** The model reads the few lines nothing else explains (43 of 1,415; they were 215 while a word that only the shelf knows, like «golden» on the apples, sent the line to it). It answers the bare name and sets the brand and the nuances apart, so the line keeps what the shopper wrote when the model read it as the rules did, and otherwise gets back the nuances and the brand that were in it.
15. **«Y» separates products and joins flavours.** «Peras y naranjas» are two lines and «leche entera y desnatada» two cartons (kinds of which a product is only one are listed in `EITHER_OR`); «yogur de fresa y plátano» is one yogurt, because both fruits belong to a section that is not the one of the yogurt.

# Consequences

* The interpretation of a line depends on the catalog of the day, so the dictionary is rebuilt daily and kept in memory (`api/lexicon_cache.py`).
* A shop without the product now says so more often. That is intended: a wrong product costs the shopper more than a missing one.
* Every rule is pure and has its own tests (`tests/recommender/test_line_words.py`, `tests/vocabulary/`).
* The lines must be asked with every chain within reach, as the app does. The first review asked one chain at a time and did not see point 7, and it measured the lines that had failed, not those that already worked: repeating all 2,064 lines showed what the corrections had broken before they were deployed.
* The expectations of the review were written by language models with the names on sale at hand, not by shoppers, and the rules were made while reading them: there is no held-out measure of how many lines are right.
* `X-Smart-Basket-Trial: true` on a plan request answers without storing it, so a trial no longer enters the BI. The 1,338 plans of the first round had been stored; they were deleted.

# Revisit when

* Real shoppers' lists are available to measure it on lines nobody tuned for.
* A word is found that two chains use for different articles.
