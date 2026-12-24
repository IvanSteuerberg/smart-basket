"""Process-wide preprocessor built from the seeded catalog.

Building the lexicon reads the catalog and the packaged variants, so it is done once per
process and redone only when a cheap fingerprint of the seed changes, checked at most every
minute (decision 0014).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor import Preprocessor
from smart_basket.preprocessor.text import fold
from smart_basket.vocabulary import build_lexicon, hidden_category_ids
from smart_basket.vocabulary.shelf_words import ShelfWords, build_shelf_words

CHECK_INTERVAL_SECONDS = 60.0

#: Content hashes as well as counts: a renamed category, changed forms or `is_vague`, or an
#: edited brand must refresh the lexicon even when no row was added or removed. A regroup, its
#: undo or a merge can empty a category (`build_lexicon`), so they refresh it too.
_FINGERPRINT_SQL = text(
    "select (select count(*) from category) as categories,"
    " (select coalesce(md5(string_agg("
    "    key || '|' || name || '|' || array_to_string(forms, '|') || '|' || is_vague::text,"
    "    ',' order by id)), '') from category) as categories_hash,"
    " (select count(*) from brand) as brands,"
    " (select coalesce(md5(string_agg("
    "    name || '|' || is_private_label::text || '|' || array_to_string(aliases, ';')"
    " || '|' || coalesce(implies_category, '') || '|' || match_name::text, ',' order by id)), '')"
    " from brand) as brands_hash,"
    " (select count(*) || ':' || coalesce(max(id), 0) || ':' || count(undone_at)"
    "  from canonical_regroup) || '/'"
    " || (select count(*) from canonical_product where merged_into is not null) as regroups"
)

#: Folded name and forms of every category, computed when the lexicon is rebuilt.
_CATEGORY_FORMS_SQL = text("select id, name, forms from category")

Fingerprint = tuple[int, str, int, str, str]

#: The names on sale change with every crawl, a few in a hundred: once a day is enough.
SHELF_WORDS_SECONDS = 86_400.0


def _fingerprint(session: Session) -> Fingerprint:
    row = session.execute(_FINGERPRINT_SQL).one()
    return (row.categories, row.categories_hash, row.brands, row.brands_hash, row.regroups)


def _category_forms(session: Session) -> dict[int, tuple[str, ...]]:
    return {
        row.id: (fold(row.name), *(fold(form) for form in row.forms))
        for row in session.execute(_CATEGORY_FORMS_SQL)
    }


class LexiconCache:
    """A `Preprocessor` shared by the process, rebuilt when the seed fingerprint changes."""

    def __init__(
        self,
        check_interval: float = CHECK_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.check_interval = check_interval
        self._clock = clock
        self._lock = threading.Lock()
        self._preprocessor: Preprocessor | None = None
        self._fingerprint: Fingerprint | None = None
        self._checked = 0.0
        self._forms: dict[int, tuple[str, ...]] | None = None
        self._hidden: frozenset[int] = frozenset()
        self._forms_fingerprint: Fingerprint | None = None
        self._forms_checked = 0.0
        self._shelf_words: ShelfWords | None = None
        self._shelf_words_built = 0.0

    def shelf_words(self, session: Session) -> ShelfWords:
        """The names on sale by word, read again at most every `SHELF_WORDS_SECONDS`."""
        with self._lock:
            now = self._clock()
            old = now - self._shelf_words_built >= SHELF_WORDS_SECONDS
            if self._shelf_words is None or old:
                self._shelf_words = build_shelf_words(session)
                self._shelf_words_built = now
            return self._shelf_words

    def preprocessor(self, session: Session) -> Preprocessor:
        """The cached preprocessor, checking the fingerprint at most every `check_interval`."""
        with self._lock:
            now = self._clock()
            if self._preprocessor is not None and now - self._checked < self.check_interval:
                return self._preprocessor
            fingerprint = _fingerprint(session)
            if self._preprocessor is None or fingerprint != self._fingerprint:
                self._preprocessor = Preprocessor(build_lexicon(session))
                self._fingerprint = fingerprint
            self._checked = now
            return self._preprocessor

    def search_forms(self, session: Session) -> dict[int, tuple[str, ...]]:
        """Folded name and forms of every category, refreshed with the same fingerprint."""
        with self._lock:
            now = self._clock()
            if self._forms is not None and now - self._forms_checked < self.check_interval:
                return self._forms
            fingerprint = _fingerprint(session)
            if self._forms is None or fingerprint != self._forms_fingerprint:
                self._forms = _category_forms(session)
                self._hidden = hidden_category_ids(session)
                self._forms_fingerprint = fingerprint
            self._forms_checked = now
            return self._forms

    def hidden_categories(self, session: Session) -> frozenset[int]:
        """Categories the search leaves out (`hidden_category_ids`), refreshed with the forms."""
        self.search_forms(session)
        with self._lock:
            return self._hidden

    def reset(self) -> None:
        """Forget the cached preprocessor; tests call it between databases."""
        with self._lock:
            self._preprocessor = None
            self._fingerprint = None
            self._checked = 0.0
            self._forms = None
            self._hidden = frozenset()
            self._forms_fingerprint = None
            self._forms_checked = 0.0
            self._shelf_words = None
            self._shelf_words_built = 0.0


default_cache = LexiconCache()


def preprocessor_for(session: Session) -> Preprocessor:
    """The process-wide preprocessor, built from `session`'s catalog on first use."""
    return default_cache.preprocessor(session)


def search_forms_for(session: Session) -> dict[int, tuple[str, ...]]:
    """The process-wide folded category forms, built from `session`'s catalog on first use."""
    return default_cache.search_forms(session)


def hidden_categories_for(session: Session) -> frozenset[int]:
    """The process-wide categories the search leaves out, refreshed with the forms."""
    return default_cache.hidden_categories(session)


def shelf_words_for(session: Session) -> ShelfWords:
    """The process-wide index of the names on sale, built from `session`'s catalog."""
    return default_cache.shelf_words(session)
