"""
Boolean keyword search: AST nodes, parser, and qualifier builder.

Implements the keyword side of the core layer. User Boolean
expressions (``AND`` / ``OR`` / unary ``NOT`` / parentheses, plus
double-quoted phrases) are parsed into a small immutable AST
(:class:`Term` and :class:`BoolNode`). The AST — or plain keyword
lists — is then either:

* serialised into GitHub Search API qualifier fragments via
  :func:`build_keyword_qualifier` (the server-side path used by the
  GitHub forge), or
* evaluated client-side against repository text via
  :func:`evaluate_bool_node` / :func:`matches_query_list` /
  :func:`repo_matches_query`, because GitLab, Gitea and Bitbucket do
  not understand GitHub's qualifier syntax and would otherwise
  silently ignore ``--keywords``, ``--keyword-not``, and
  ``--bool-query``.

The module also expands ``?``/``*`` wildcards into ``(a OR b OR ...)``
groups using the NLTK ``words`` corpus
(:func:`expand_wildcards`, :func:`apply_wildcards_to_keywords`).

Key public exports: :class:`Term`, :class:`BoolNode`,
:func:`parse_boolean_query`, :func:`build_keyword_qualifier`,
:func:`expand_wildcards`, :func:`apply_wildcards_to_keywords`,
:func:`evaluate_bool_node`, :func:`matches_query_list`, and
:func:`repo_matches_query`. The validation constants
:data:`VALID_SEARCH_IN` and :data:`VALID_KEYWORD_OPS` are also public.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Union

VALID_SEARCH_IN = {"name", "description", "readme"}
VALID_KEYWORD_OPS = {"AND", "OR"}


@dataclass(frozen=True, eq=True)
class Term:
    """
    A single search term, optionally negated.

    Leaf node of the Boolean AST produced by
    :func:`parse_boolean_query`. Instances are frozen and compare by
    value, so they can be hashed or used in sets.

    Attributes:
        value: The raw term string (stripped of surrounding quotes).
        negated: True when this term was preceded by NOT.

    Example:
        term = Term(value="llm")
        term.negated  # False
    """

    value: str
    """The raw term string (stripped of surrounding quotes)."""

    negated: bool = False
    """True when this term was preceded by ``NOT``."""


@dataclass(frozen=True, eq=True)
class BoolNode:
    """
    A binary/n-ary boolean expression node.

    Internal node of the Boolean AST produced by
    :func:`parse_boolean_query`. Holds two or more children, each a
    :class:`Term` or a nested :class:`BoolNode`, combined with a
    single operator. The parser permits only one operator per level
    (``AND`` or ``OR``); mixing them at one level requires
    parentheses.

    Attributes:
        op:       The boolean operator: ``"AND"`` or ``"OR"``.
        children: Two or more child nodes, each a ``Term`` or ``BoolNode``.

    Example:
        node = BoolNode(op="OR", children=[Term(value="a"), Term(value="b")])
    """

    op: str
    """The boolean operator: ``"AND"`` or ``"OR"``."""

    children: list[Union["Term", "BoolNode"]] = field(default_factory=list)
    """Two or more child nodes, each a ``Term`` or ``BoolNode``."""


_TOKEN_RE = re.compile(
    r'"[^"]*"'
    r"|\("
    r"|\)"
    r'|[^\s()"]+',
    re.IGNORECASE,
)


def _tokenise(expr: str) -> list[str]:
    """Split a Boolean expression into a flat token list.

    Scans *expr* left to right, producing one token per:
    double-quoted string (quotes kept as part of the token), a single
    parenthesis, or a run of characters that is neither whitespace, a
    parenthesis, nor a quote. Operator keywords (``AND``/``OR``/``NOT``)
    are recognised case-insensitively later, so token text is not
    normalised here.

    Args:
        expr: Raw Boolean expression string.

    Returns:
        Tokens in source order; an empty list for an empty or
        whitespace-only string.
    """
    return _TOKEN_RE.findall(expr)


def _negate_node(node: Union[Term, BoolNode]) -> Union[Term, BoolNode]:
    """Apply De Morgan negation to a parsed subtree.

    There is no ``NotNode`` in the public AST, so ``NOT (a OR b)`` is
    rewritten as ``(NOT a) AND (NOT b)`` (and vice versa); a bare
    ``Term`` simply flips its ``negated`` flag. Without this, ``NOT``
    before a parenthesised group silently dropped the negation (R6-3).

    Args:
        node: A ``Term`` or ``BoolNode`` subtree to negate.

    Returns:
        A new node representing ``NOT node``. The input is not mutated
        (both dataclasses are frozen).
    """
    if isinstance(node, Term):
        return Term(value=node.value, negated=not node.negated)
    flipped = "OR" if node.op == "AND" else "AND"
    return BoolNode(
        op=flipped, children=[_negate_node(child) for child in node.children]
    )


def _parse_expr(
    tokens: list[str], pos: int, inside_group: bool = False
) -> tuple[Union[Term, BoolNode], int]:
    """Parse ``tokens[pos:]`` into a single AST node.

    Recursive-descent parser for one expression level. Operands are
    plain/quoted terms, ``NOT``-prefixed terms, or parenthesised groups
    (recursed with ``inside_group=True``; ``NOT (group)`` is handled by
    :func:`_negate_node`). Operands at one level must be joined by a
    single repeated operator (``AND`` or ``OR``); a lone operand is
    returned as-is. Inside a group the level ends at ``)`` and hands
    the position back to the caller; outside a group a stray ``)`` is
    an error.

    Args:
        tokens: Flat token list from :func:`_tokenise`.
        pos: Index of the first token to consume.
        inside_group: True when parsing the contents of ``(...)``;
            allows the level to end at a ``)`` instead of raising.

    Returns:
        Tuple ``(node, new_pos)`` where *node* is the parsed
        ``Term``/``BoolNode`` and *new_pos* is the index of the first
        token not consumed (the ``)`` when inside a group).

    Raises:
        ValueError: On any malformed expression: an unbalanced ``)``
            outside a group, an operator with no left-hand operand,
            mixed operators at the same level, a ``NOT`` with no
            operand, two operands in a row with no operator between
            them, an unclosed ``(``, an expression that is empty or
            contains only operators, or a dangling operator with no
            right-hand operand.
    """
    children: list[Union[Term, BoolNode]] = []
    op: str | None = None
    last_was_operand = False

    while pos < len(tokens):
        tok = tokens[pos]
        upper = tok.upper()

        if tok == ")":
            if not inside_group:
                raise ValueError(
                    "parse_boolean_query: unbalanced parentheses — "
                    f"unexpected ')' at position {pos}."
                )
            break

        if upper in ("AND", "OR"):
            if not children:
                raise ValueError(
                    f"parse_boolean_query: operator '{tok}' at position {pos} "
                    "has no left-hand operand."
                )
            if op is not None and op != upper:
                raise ValueError(
                    f"parse_boolean_query: mixed operators '{op}' and '{upper}' "
                    "at the same level — use parentheses to disambiguate."
                )
            op = upper
            last_was_operand = False
            pos += 1
            continue

        negated = False
        if upper == "NOT":
            pos += 1
            if pos >= len(tokens) or tokens[pos] in ("AND", "OR", "NOT", ")"):
                raise ValueError(
                    f"parse_boolean_query: 'NOT' at position {pos - 1} "
                    "has no operand."
                )
            negated = True
            tok = tokens[pos]

        if last_was_operand:
            raise ValueError(
                f"parse_boolean_query: missing operator before '{tok}' "
                f"at position {pos}. "
                "Did you forget AND or OR?"
            )

        if tok == "(":
            pos += 1
            if pos >= len(tokens):
                raise ValueError(
                    "parse_boolean_query: unbalanced parentheses — "
                    "'(' was never closed."
                )
            child, pos = _parse_expr(tokens, pos, inside_group=True)
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError(
                    "parse_boolean_query: unbalanced parentheses — "
                    "'(' was never closed."
                )
            pos += 1
            if negated:
                # ``NOT (group)`` — keep the negation via De Morgan
                # instead of dropping it on the floor (R6-3).
                child = _negate_node(child)
            children.append(child)
        else:
            value = tok.strip('"')
            children.append(Term(value=value, negated=negated))
            pos += 1

        last_was_operand = True

    if not children:
        raise ValueError(
            "parse_boolean_query: expression is empty or contains only operators."
        )

    if op is not None and len(children) == 1:
        raise ValueError(
            f"parse_boolean_query: dangling operator '{op}' — "
            "no right-hand operand."
        )

    if len(children) == 1:
        return children[0], pos

    if op is None:
        raise ValueError(
            "parse_boolean_query: missing operator between terms."
        )

    return BoolNode(op=op, children=children), pos


def parse_boolean_query(expr: str) -> Union[Term, BoolNode]:
    """
    Parse a Boolean keyword expression into an AST.

    Tokenises *expr* with :func:`_tokenise`, then runs the recursive
    descent of :func:`_parse_expr`. Supported syntax: double-quoted
    multi-word phrases, ``AND`` / ``OR`` (case-insensitive), unary
    ``NOT``, and parentheses for grouping. Each level may use only one
    operator; combine ``AND`` and ``OR`` with parentheses.

    Args:
        expr: Boolean keyword string, e.g. ``'(LLM OR GPT) AND agent'``.
            Leading/trailing whitespace is ignored.

    Returns:
        A :class:`Term` for a single operand, or a :class:`BoolNode`
        for a combined expression.

    Raises:
        ValueError: If *expr* is empty/blank, parentheses are
            unbalanced, an operator is missing or dangling, operators
            are mixed at one level, ``NOT`` has no operand, or an
            unexpected token remains after parsing. All messages are
            prefixed with ``parse_boolean_query:``.

    Examples:
        node = parse_boolean_query("LLM")
        # Term(value='LLM', negated=False)

        node = parse_boolean_query("(LLM OR GPT) AND agent")
        # BoolNode(op='AND', children=[
        #     BoolNode(op='OR', children=[Term('LLM', ...), Term('GPT', ...)]),
        #     Term(value='agent', negated=False)])
    """
    expr = expr.strip()
    if not expr:
        raise ValueError("parse_boolean_query: expression is empty.")

    tokens = _tokenise(expr)
    ast, pos = _parse_expr(tokens, 0)
    if pos != len(tokens):
        raise ValueError(
            f"parse_boolean_query: unexpected token '{tokens[pos]}' "
            f"at position {pos}."
        )
    return ast


def _validate_search_in(search_in: str) -> None:
    """Validate a comma-separated ``search_in`` scope string.

    Splits *search_in* on commas, strips whitespace, and drops empty
    entries. Every remaining token must be one of
    :data:`VALID_SEARCH_IN` (``"name"``, ``"description"``,
    ``"readme"``).

    Args:
        search_in: Comma-separated field list, e.g.
            ``"name,description"``.

    Raises:
        ValueError: If no fields remain after splitting, or any token
            is not a valid scope field. The message lists the valid
            options.
    """
    tokens = {t.strip() for t in search_in.split(",") if t.strip()}
    if not tokens:
        raise ValueError(
            "Invalid search_in: no fields given. "
            f"Valid options: {sorted(VALID_SEARCH_IN)}"
        )
    invalid = tokens - VALID_SEARCH_IN
    if invalid:
        raise ValueError(
            f"Invalid search_in value(s): {sorted(invalid)}. "
            f"Valid options: {sorted(VALID_SEARCH_IN)}"
        )


def build_keyword_qualifier(
    keywords: Union[list[str], Term, BoolNode],
    keyword_op: str = "AND",
    keyword_not: list[str] | None = None,
    search_in: str = "name,description",
) -> str:
    """
    Build the keyword fragment of a forge search query string.

    Two input paths:

    * **AST path** — *keywords* is a :class:`Term` or :class:`BoolNode`
      (e.g. from :func:`parse_boolean_query`). Leaves are serialised
      by :func:`_scoped_ast_fragment`, which appends the ``in:`` scope
      after every term because GitHub's ``in:`` qualifier binds only
      to the immediately-preceding term. ``keyword_op`` and
      ``keyword_not`` are ignored on this path.
    * **List path** — *keywords* is a list of strings. Blank entries
      are dropped; each surviving term is wrapped in double quotes and
      given its own ``in:`` scope, except pre-grouped boolean
      sub-expressions like ``(analyse OR analyze)`` (see
      :func:`_needs_grouping`), which stay unquoted so their internal
      operators remain Boolean logic. Terms are joined with
      *keyword_op*; each non-empty *keyword_not* term is then appended
      as `` NOT "<term>"`` (unscoped). Returns ``""`` when no positive
      terms survive.

    Args:
        keywords: List of keyword strings, or a parsed ``Term``/
            ``BoolNode`` AST.
        keyword_op: Connector for the list path: ``"AND"`` or ``"OR"``
            (case-insensitive, whitespace-stripped). Default ``"AND"``.
            Ignored for AST input.
        keyword_not: Exclusion terms for the list path, each appended
            as ``NOT "<term>"``. Default ``None`` (no exclusions).
            Ignored for AST input.
        search_in: Comma-separated scope fields from ``name``,
            ``description``, ``readme``. Default ``"name,description"``.

    Returns:
        Keyword fragment ready to append to a search query, e.g.
        ``'"llm" in:name,description OR "agent" in:name,description'``.
        Empty string when the list path yields no positive terms.

    Raises:
        ValueError: If *search_in* contains no fields or invalid tokens
            (:func:`_validate_search_in`), or (list path only) if
            *keyword_op* is not ``AND``/``OR``.

    Examples:
        build_keyword_qualifier(["llm"])
        # '"llm" in:name,description'

        build_keyword_qualifier(["llm", "agent"], keyword_op="OR",
                                keyword_not=["spam"])
        # '"llm" in:name,description OR "agent" in:name,description NOT "spam"'
    """
    _validate_search_in(search_in)
    scope = f" in:{search_in}"

    if isinstance(keywords, (Term, BoolNode)):
        if isinstance(keywords, BoolNode):
            # GitHub's ``in:`` qualifier binds to the immediately-
            # preceding term, so we repeat it after every leaf to keep
            # the whole expression scoped.
            parts = [_scoped_ast_fragment(child, scope) for child in keywords.children]
            return f" {keywords.op} ".join(parts)
        # Single Term
        return _scoped_ast_fragment(keywords, scope)

    if keyword_not is None:
        keyword_not = []

    op = keyword_op.strip().upper()
    if op not in VALID_KEYWORD_OPS:
        raise ValueError(
            f"Invalid keyword_op '{keyword_op}'. "
            f"Valid options: {sorted(VALID_KEYWORD_OPS)}"
        )

    clean = [kw.strip() for kw in keywords if kw.strip()]
    if not clean:
        return ""

    # Each term gets its own ``in:`` scope so that GitHub applies the
    # field restriction to every operand, not just the last one.
    # Wildcard-expanded terms (containing top-level parentheses or
    # spaces) are emitted without the extra double-quote wrap so that
    # their internal OR/AND operators are parsed as boolean logic
    # rather than matched as a literal phrase.
    scoped_terms = []
    for kw in clean:
        if _needs_grouping(kw):
            scoped_terms.append(f"{kw}{scope}")
        else:
            scoped_terms.append(f'"{kw}"{scope}')
    result = f" {op} ".join(scoped_terms)

    for term in keyword_not:
        t = term.strip()
        if t:
            result += f' NOT "{t}"'

    return result


def _needs_grouping(term: str) -> bool:
    """Return True when *term* is a pre-grouped boolean sub-expression.

    Wildcard expansions like ``(analyse OR analyze)`` must NOT be wrapped
    in an additional pair of double-quotes (which would turn them into a
    literal-phrase search).  A term only qualifies when it starts with
    ``(``, ends with ``)``, **and** parses as a valid boolean expression —
    code-like keywords such as ``c(++)`` stay quoted phrases instead of
    being emitted as unquoted (and likely invalid) GitHub syntax.

    Args:
        term: A single keyword string from the list path.

    Returns:
        True if the term is parenthesised and parses via
        :func:`parse_boolean_query`; False otherwise (including when
        parsing raises ``ValueError``).
    """
    if not (term.startswith("(") and term.endswith(")")):
        return False
    try:
        parse_boolean_query(term)
    except ValueError:
        return False
    return True


def _scoped_ast_fragment(node: Union[Term, BoolNode], scope: str) -> str:
    """Serialise an AST child, appending *scope* to every leaf term.

    A :class:`Term` becomes ``[NOT ]"<value>"<scope>``. A nested
    :class:`BoolNode` is serialised recursively and wrapped in
    parentheses, so the joined result stays well-formed regardless of
    the surrounding operator.

    Args:
        node: AST node to serialise (``Term`` or ``BoolNode``).
        scope: ``in:`` scope string appended after every leaf term,
            e.g. ``" in:name,description"`` (note the leading space).

    Returns:
        The serialised fragment string.
    """
    if isinstance(node, Term):
        quoted = f'"{node.value}"'
        negated = "NOT " if node.negated else ""
        return f"{negated}{quoted}{scope}"
    # BoolNode child: recurse into its children, then join.
    parts = [_scoped_ast_fragment(child, scope) for child in node.children]
    inner = f" {node.op} ".join(parts)
    return f"({inner})"


# ──────────────────────────────────────────────
# Client-side boolean matching
# ──────────────────────────────────────────────
# GitHub's Search API understands the full qualifier syntax natively, but
# GitLab, Gitea and Bitbucket do not.  The functions below evaluate the
# same keyword semantics locally so those forges can honour --keywords,
# --keyword-not, and --bool-query instead of silently ignoring them.


def evaluate_bool_node(node: Union[Term, BoolNode], text_lower: str) -> bool:
    """
    Evaluate a ``Term`` / ``BoolNode`` AST against a lower-cased haystack.

    Terms match as case-insensitive substrings.  Negated terms invert the
    match.  ``BoolNode`` children are combined with ``all()`` for AND
    and ``any()`` for OR.  This is the client-side engine used by the
    forges that lack native qualifier support.

    Args:
        node:       Parsed AST (from :func:`parse_boolean_query`).
        text_lower: Pre-lower-cased text to match against (e.g. a
            repository's full name plus description).

    Returns:
        True when the text satisfies the expression.
    """
    if isinstance(node, Term):
        found = node.value.lower() in text_lower
        return (not found) if node.negated else found
    results = [evaluate_bool_node(child, text_lower) for child in node.children]
    if node.op == "AND":
        return all(results)
    return any(results)


def _keyword_expression_matches(kw: str, text_lower: str) -> bool:
    """Match one keyword-list entry against a lower-cased haystack.

    Plain terms (including multi-word phrases) are substring-matched
    case-insensitively. Entries containing both ``(`` and ``)`` are
    first tried as boolean sub-expressions via
    :func:`parse_boolean_query` / :func:`evaluate_bool_node` (this is
    how wildcard expansions like ``(analyse OR analyze)`` match); if
    parsing fails the entry falls back to a literal substring match.

    Args:
        kw: One keyword string from a ``--keywords`` / ``--keyword-not``
            list.
        text_lower: Pre-lower-cased haystack.

    Returns:
        True when the keyword matches the haystack.
    """
    if "(" in kw and ")" in kw:
        try:
            return evaluate_bool_node(parse_boolean_query(kw), text_lower)
        except ValueError:
            pass  # not a valid expression — fall through to substring match
    return kw.lower() in text_lower


def matches_query_list(
    keywords: list[str],
    keyword_op: str,
    keyword_not: list[str] | None,
    text_lower: str,
) -> bool:
    """
    Evaluate the list-path keyword semantics against a haystack.

    Mirrors the list path of :func:`build_keyword_qualifier` so
    client-side filtering agrees with the server-side GitHub qualifier
    path: positive terms (blank entries dropped) are combined with
    *keyword_op*; if any match, each non-empty *keyword_not* term then
    excludes the text when it matches. An empty positive list matches
    everything (``True``), leaving only the exclusions to filter.

    Args:
        keywords: Positive keyword strings.
        keyword_op: ``"AND"`` or ``"OR"`` (case-insensitive,
            whitespace-stripped).
        keyword_not: Exclusion terms, or ``None``/empty for none.
        text_lower: Pre-lower-cased haystack.

    Returns:
        True when the text should be kept.

    Raises:
        ValueError: If *keyword_op* is not ``AND``/``OR``. Raises
            instead of coercing to ``AND`` so the client and server
            paths cannot disagree (R6-11).

    Examples:
        matches_query_list(["llm", "agent"], "AND", None,
                           "llm agent toolkit")   # True
        matches_query_list(["llm"], "AND", ["llm"], "llm agent")  # False
    """
    op = keyword_op.strip().upper()
    if op not in VALID_KEYWORD_OPS:
        # Raise instead of coercing to AND — the GitHub qualifier path
        # (build_keyword_qualifier) rejects invalid ops too; the two
        # client/server paths must not disagree (R6-11).
        raise ValueError(
            f"Invalid keyword_op '{keyword_op}'. "
            f"Valid options: {sorted(VALID_KEYWORD_OPS)}"
        )

    positive = [kw.strip() for kw in keywords if kw and kw.strip()]
    if positive:
        results = [_keyword_expression_matches(kw, text_lower) for kw in positive]
        matched = all(results) if op == "AND" else any(results)
    else:
        matched = True

    if not matched:
        return False

    for term in keyword_not or []:
        t = term.strip()
        if t and _keyword_expression_matches(t, text_lower):
            return False
    return True


def repo_matches_query(repo: object, q: object) -> bool:
    """
    Client-side boolean filter for forges without native qualifier support.

    GitLab, Gitea and Bitbucket search endpoints cannot express GitHub's
    ``in:``/``NOT`` qualifier syntax, so their clients call this function
    to honour ``--keywords``, ``--keyword-not``, and ``--bool-query``
    locally instead of silently ignoring them.

    ``repo`` must expose ``full_name`` and ``description`` attributes
    (i.e. a :class:`~daily_github_pulse.forges.base.ForgeRepo`; missing
    attributes fall back to ``""``).  ``q`` is duck-typed as a
    :class:`~daily_github_pulse.core.query.SearchQuery` and read via
    ``getattr`` with defaults, using ``bool_query``, ``keywords``,
    ``keyword``, ``keyword_op``, ``keyword_not``, and ``search_in``.

    Behaviour, in priority order:

    #. Builds the haystack from the ``search_in`` fields that exist in
       forge payloads (``name`` → ``full_name``, ``description`` →
       ``description``), lower-cased and space-joined.  A missing or
       empty ``search_in`` defaults to ``"name,description"``.
       ``search_in`` scoping note: only ``name`` and ``description``
       exist in forge search payloads.  A ``readme`` scope is
       unavailable client-side and ignored; a ``readme``-only scope
       cannot be honoured and matches everything (better a wide net
       than silently dropping all results).
    #. ``bool_query`` set → evaluate it with :func:`evaluate_bool_node`.
    #. ``keywords`` set (non-empty) → evaluate with
       :func:`matches_query_list`.
    #. Legacy ``keyword`` set → plain case-insensitive substring match;
       ``keyword_not`` is *not* applied (GitHub ignores it on the
       single-keyword path too, so the mirror is intentional).
    #. Only ``keyword_not`` set → keep repos matching none of the
       exclusion terms.
    #. Browse mode (no keyword constraints at all) matches everything.

    Args:
        repo: Repository object exposing ``full_name`` and
            ``description`` (a ``ForgeRepo``).
        q: Query object exposing the ``SearchQuery`` keyword fields.

    Returns:
        True when the repo should be kept.

    Raises:
        ValueError: Propagated from :func:`matches_query_list` when
            ``q.keyword_op`` is not ``AND``/``OR`` and ``keywords`` is
            set.
    """
    fields = {
        t.strip().lower()
        for t in str(getattr(q, "search_in", "") or "name,description").split(",")
        if t.strip()
    }
    parts: list[str] = []
    if "name" in fields:
        parts.append(str(getattr(repo, "full_name", "") or ""))
    if "description" in fields:
        parts.append(str(getattr(repo, "description", "") or ""))
    if not parts:
        # Scope not available client-side (e.g. readme-only) — keep repo.
        return True
    text = " ".join(parts).lower()

    bool_query = getattr(q, "bool_query", None)
    keywords = getattr(q, "keywords", None) or ()
    keyword = getattr(q, "keyword", None)
    keyword_not = getattr(q, "keyword_not", None) or ()

    if bool_query is not None:
        return evaluate_bool_node(bool_query, text)
    if keywords:
        return matches_query_list(
            list(keywords),
            str(getattr(q, "keyword_op", "AND") or "AND"),
            list(keyword_not),
            text,
        )
    if keyword is not None:
        # Legacy single-keyword path mirrors the server-side qualifier:
        # keyword_not is not applied (GitHub ignores it there too).
        return str(keyword).lower() in text
    if keyword_not:
        # Only exclusions given — keep repos that match none of them.
        return not any(
            t.strip() and t.strip().lower() in text for t in keyword_not if t.strip()
        )
    return True


def _load_wordlist() -> set[str] | None:
    """Load the NLTK ``words`` corpus as a lower-cased set.

    Default word list for wildcard expansion. Imports ``nltk`` lazily;
    ``nltk.corpus.words`` raises ``LookupError`` until the corpus has
    been downloaded, so on first use the function downloads it quietly
    — a network access during the first wildcard expansion.

    Returns:
        Set of lower-cased English words, or ``None`` when NLTK is not
        installed (``ImportError``); callers then degrade to returning
        wildcard terms unchanged.
    """
    try:
        import nltk  # type: ignore
        from nltk.corpus import words as nltk_words  # type: ignore

        try:
            return set(w.lower() for w in nltk_words.words())
        except LookupError:
            nltk.download("words", quiet=True)
            return set(w.lower() for w in nltk_words.words())
    except ImportError:
        return None


def expand_wildcards(
    term: str,
    wordlist: set[str] | None = None,
    max_variants: int = 20,
) -> list[str]:
    """
    Expand a wildcard term into matching English words.

    If *term* contains neither ``?`` nor ``*`` it is returned as-is in
    a single-element list. Otherwise the term is converted to an
    anchored, case-insensitive regular expression (``?`` → ``.``,
    ``*`` → ``.*``, everything else regex-escaped) and matched against
    *wordlist* (loaded via :func:`_load_wordlist` when not supplied).
    Matches are de-duplicated, sorted alphabetically, and truncated to
    *max_variants*.

    Args:
        term:         Keyword that may contain ``?`` (one character)
            and/or ``*`` (any run of characters).
        wordlist:     Optional pre-loaded word set; ``None`` loads the
            NLTK corpus (possibly downloading it on first use).
        max_variants: Upper bound on returned variants. Default ``20``.

    Returns:
        Sorted list of matching words, or ``[term]`` when the term has
        no wildcards, no word list is available, or nothing matches.
    """
    if "?" not in term and "*" not in term:
        return [term]

    if wordlist is None:
        wordlist = _load_wordlist()

    if wordlist is None:
        return [term]

    escaped = re.escape(term)
    pattern = escaped.replace(re.escape("?"), r".").replace(re.escape("*"), r".*")
    regex = re.compile(r"^" + pattern + r"$", re.IGNORECASE)

    matches = sorted({w for w in wordlist if regex.match(w)})[:max_variants]
    return matches if matches else [term]


def apply_wildcards_to_keywords(
    keywords: list[str],
    wordlist: set[str] | None = None,
) -> list[str]:
    """
    Expand wildcard patterns inside a keyword list.

    Terms without ``?`` or ``*`` pass through unchanged. Wildcard terms
    are expanded with :func:`expand_wildcards`; when the expansion
    produces anything other than exactly the original term, the
    variants are joined as a ``(a OR b OR ...)`` group so downstream
    consumers (:func:`build_keyword_qualifier` /
    :func:`matches_query_list`) treat it as a boolean sub-expression.

    Args:
        keywords: Raw keyword strings.
        wordlist: Optional pre-loaded word set; ``None`` loads it
            lazily once and shares it across all wildcard terms.

    Returns:
        New list with wildcard terms replaced by ``(a OR b OR ...)``
        groups. When no term contains a wildcard, the *original list
        object* is returned (not a copy).
    """
    if not any("?" in kw or "*" in kw for kw in keywords):
        return keywords

    wl = wordlist if wordlist is not None else _load_wordlist()

    result: list[str] = []
    for kw in keywords:
        if "?" not in kw and "*" not in kw:
            result.append(kw)
        else:
            variants = expand_wildcards(kw, wordlist=wl)
            if len(variants) == 1 and variants[0] == kw:
                result.append(kw)
            else:
                result.append("(" + " OR ".join(variants) + ")")
    return result
