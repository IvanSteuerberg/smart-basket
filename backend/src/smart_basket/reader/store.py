"""The readings kept: the articles of a line and the marks of the products for an article."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor.text import words
from smart_basket.reader.reading import Article, Must

#: A failed reading is tried again after this long.
RETRY = "10 minutes"
#: The products of an article are marked again after this long: the shops change what they sell.
RENEW = "14 days"


def line_key(line: str) -> str:
    """The words of a line, folded: what two lines that read the same share."""
    return " ".join(words(line))


@dataclass(frozen=True, slots=True)
class Marks:
    """What the reader decided for an article, by product."""

    article_id: int
    line: str
    #: The type shown to the shopper for the line.
    category_key: str | None = None
    #: What one of the pieces the line counts weighs, in kilos or litres.
    piece: Decimal | None = None
    #: The line asks for the large pack, or for a lot without saying how much.
    large: bool = False
    #: What the label of a product has to say for the line.
    musts: tuple[Must, ...] = ()
    #: The brand the line names.
    brand: str | None = None
    by_product: Mapping[int, int] = field(default_factory=dict)
    #: The mark every product shown of an article shares; None when they differ, or when a good
    #: one stands on a single product: a slip there would be bought in every shop.
    by_canonical: Mapping[int, int | None] = field(default_factory=dict)

    @property
    def wanted(self) -> list[int]:
        """The products some shop could sell for the line."""
        return [product_id for product_id, mark in self.by_product.items() if mark]


def saved_lines(session: Session, lines: Iterable[str], model: str) -> dict[str, list[Article]]:
    """The articles of the lines read before, by their words."""
    asked = sorted({line_key(line) for line in lines})
    if not asked:
        return {}
    rows = session.execute(
        text(
            "select words, articles from line_reading where words = any(:words) and model = :model"
        ),
        {"words": asked, "model": model},
    )
    return {row.words: [_article(raw) for raw in row.articles] for row in rows}


def _article(raw: Mapping[str, object]) -> Article:
    quantity = raw.get("quantity")
    names = raw.get("names")
    return Article(
        line=0,
        text=str(raw["text"]),
        means=str(raw.get("means") or ""),
        names=tuple(map(str, names)) if isinstance(names, list) else (),
        musts=_musts(raw.get("musts")),
        quantity=None if quantity is None else Decimal(str(quantity)),
        unit=str(raw.get("unit") or "ud"),
        piece=Decimal(str(raw["piece"])) if raw.get("piece") else None,
        brand=str(raw["brand"]) if raw.get("brand") else None,
        large=raw.get("large") is True,
        is_open=raw.get("open") is True,
    )


def _musts(raw: Any) -> tuple[Must, ...]:
    return tuple(Must(must["says"], tuple(must["labels"])) for must in raw or ())


def _kept(musts: Iterable[Must]) -> list[dict[str, Any]]:
    return [{"says": must.says, "labels": list(must.labels)} for must in musts]


def save_line(session: Session, line: str, articles: Sequence[Article], model: str) -> None:
    kept = [
        {
            "text": article.text,
            "means": article.means,
            "names": list(article.names),
            "musts": _kept(article.musts),
            "quantity": None if article.quantity is None else str(article.quantity),
            "unit": article.unit,
            "piece": None if article.piece is None else str(article.piece),
            "brand": article.brand,
            "large": article.large,
            "open": article.is_open,
        }
        for article in articles
    ]
    session.execute(
        text(
            "insert into line_reading (words, articles, model) "
            "values (:words, cast(:articles as jsonb), :model) "
            "on conflict (words) do update set articles = excluded.articles, "
            "model = excluded.model, read_at = now()"
        ),
        {"words": line_key(line), "articles": json.dumps(kept, ensure_ascii=False), "model": model},
    )


def open_article(session: Session, line: str, article: Article, model: str) -> int | None:
    """Claims an article to be judged; None when it already is, or somebody else is on it.

    One judged long ago, or by another model, is claimed too: its old marks serve meanwhile.
    """
    return session.execute(
        text(
            "insert into article_reading "
            "  (words, line, means, names, musts, brand, piece, large, model) "
            "values (:words, :line, :means, :names, cast(:musts as jsonb), :brand, :piece, "
            "  :large, :model) "
            "on conflict (words) do update set asked_at = now(), failed = false, "
            "  line = excluded.line, means = excluded.means, names = excluded.names, "
            "  musts = excluded.musts, brand = excluded.brand, piece = excluded.piece, "
            "  large = excluded.large, model = excluded.model "
            "where article_reading.model <> excluded.model "
            # A failed first judgment can be made on the next request. If older marks still
            # serve, allow time for a slow or interrupted refresh before requesting it again.
            "  or (article_reading.failed and article_reading.judged_at is null) "
            f"  or (article_reading.asked_at < now() - interval '{RETRY}' "
            "      and (article_reading.judged_at is null "
            "           or article_reading.judged_at < article_reading.asked_at "
            f"          or article_reading.judged_at < now() - interval '{RENEW}')) "
            # One the model had skipped was judged by its bare words: now it is known what it is.
            "  or (article_reading.names = '{}' and excluded.names <> '{}') "
            "returning id"
        ),
        {
            "words": line_key(line),
            "line": line,
            "means": article.means,
            "names": list(article.names),
            "musts": json.dumps(_kept(article.musts), ensure_ascii=False),
            "brand": article.brand,
            "piece": article.piece,
            "large": article.large,
            "model": model,
        },
    ).scalar_one_or_none()


def save_marks(
    session: Session,
    article_id: int,
    marks: Mapping[int, int] | None,
    musts: Iterable[Must] = (),
) -> None:
    """Closes a claimed article with its marks, or as failed when there are none to keep."""
    if marks is not None:
        session.execute(
            text("delete from article_mark where article_id = :article"), {"article": article_id}
        )
        session.execute(
            text(
                "insert into article_mark (article_id, chain_product_id, mark) "
                "select :article, p.id, m.mark "
                "from unnest(cast(:products as bigint[]), cast(:marks as smallint[])) "
                "  as m(product, mark) join chain_product p on p.id = m.product"
            ),
            {
                "article": article_id,
                "products": list(marks.keys()),
                "marks": list(marks.values()),
            },
        )
    session.execute(
        text(
            "update article_reading set failed = :failed, "
            "musts = cast(:musts as jsonb), "
            "judged_at = case when :failed then judged_at else now() end where id = :id"
        ),
        {
            "id": article_id,
            "failed": marks is None,
            "musts": json.dumps(_kept(musts), ensure_ascii=False),
        },
    )


def pending(session: Session, lines: Iterable[str]) -> bool:
    """Whether some of the lines is being judged right now."""
    return bool(
        session.execute(
            text(
                "select exists (select 1 from article_reading where words = any(:words) "
                "and judged_at is null and not failed "
                f"and asked_at > now() - interval '{RETRY}')"
            ),
            {"words": sorted({line_key(line) for line in lines})},
        ).scalar_one()
    )


def marks_for(session: Session, lines: Iterable[str]) -> dict[str, Marks]:
    """The marks of the lines already judged, by their words."""
    asked = sorted({line_key(line) for line in lines})
    if not asked:
        return {}
    rows = session.execute(
        text(
            "select a.id, a.words, a.line, a.category_key, a.piece, a.large, a.musts, a.brand, "
            "       m.chain_product_id, m.mark, p.canonical_id "
            "from article_reading a "
            "left join article_mark m on m.article_id = a.id "
            "left join chain_product p on p.id = m.chain_product_id "
            "where a.words = any(:words) and a.judged_at is not null"
        ),
        {"words": asked},
    )
    read: dict[
        str,
        tuple[
            int,
            str,
            str | None,
            Decimal | None,
            bool,
            tuple[Must, ...],
            str | None,
            dict[int, int],
            dict[int, int | None],
        ],
    ] = {}
    shown: Counter[tuple[int, int]] = Counter()
    for row in rows:
        *_, products, canonicals = read.setdefault(
            row.words,
            (
                row.id,
                row.line,
                row.category_key,
                row.piece,
                row.large,
                _musts(row.musts),
                row.brand,
                {},
                {},
            ),
        )
        if row.mark is None:
            continue
        products[row.chain_product_id] = row.mark
        if row.canonical_id is not None:
            shown[row.id, row.canonical_id] += 1
            shared = canonicals.setdefault(row.canonical_id, row.mark)
            canonicals[row.canonical_id] = row.mark if shared == row.mark else None
    for article_id, *_, canonicals in read.values():
        for canonical_id, mark in canonicals.items():
            if mark and shown[article_id, canonical_id] == 1:
                canonicals[canonical_id] = None
    return {found: Marks(*parts) for found, parts in read.items()}


def bought_shelves(session: Session, lines: Iterable[str], model: str) -> dict[str, int | None]:
    """The type most of what serves each line is, for the lines already judged, by their words.

    None when nothing on sale serves the line. The products a line would settle for only count
    where nothing better does.
    """
    asked = sorted({line_key(line) for line in lines})
    if not asked:
        return {}
    rows = session.execute(
        text(
            "select distinct on (a.words) a.words, c.category_id "
            "from article_reading a left join lateral ("
            "  select k.category_id, max(m.mark) > 1 as serves, count(*) as votes "
            "  from article_mark m join chain_product p on p.id = m.chain_product_id "
            "  join canonical_product k on k.id = p.canonical_id "
            "  where m.article_id = a.id and m.mark > 0 "
            "  group by k.category_id, m.mark > 1"
            ") c on true "
            "where a.words = any(:words) and a.model = :model and a.judged_at is not null "
            "order by a.words, c.serves desc nulls last, c.votes desc, c.category_id"
        ),
        {"words": asked, "model": model},
    )
    return {row.words: row.category_id for row in rows}


def note_shown(session: Session, shown: Mapping[str, str | None]) -> None:
    """Keeps the type shown for each article, and that it was asked for once more."""
    kept = {line_key(line): category_key for line, category_key in shown.items()}
    session.execute(
        text(
            "update article_reading a set uses = uses + 1, used_at = now(), "
            "category_key = s.category_key "
            "from unnest(cast(:words as text[]), cast(:keys as text[])) as s(words, category_key) "
            "where a.words = s.words"
        ),
        {"words": list(kept), "keys": list(kept.values())},
    )
