"""Boolean keyword search: AST nodes, parser, and qualifier builder."""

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

    Attributes:
        value:   The raw term string (stripped of surrounding quotes).
        negated: True when this term was preceded by NOT.
    """

    value: str
    negated: bool = False


@dataclass(frozen=True, eq=True)
class BoolNode:
    """
    A binary/n-ary boolean expression node.

    Attributes:
        op:       The boolean operator: ``"AND"`` or ``"OR"``.
        children: Two or more child nodes, each a ``Term`` or ``BoolNode``.
    """

    op: str
    children: list[Union["Term", "BoolNode"]] = field(default_factory=list)


_TOKEN_RE = re.compile(
    r'"[^"]*"'
    r"|\("
    r"|\)"
    r'|[^\s()"]+',
    re.IGNORECASE,
)


def _tokenise(expr: str) -> list[str]:
    """Split expression into a flat token list."""
    return _TOKEN_RE.findall(expr)


def _parse_expr(
    tokens: list[str], pos: int, inside_group: bool = False
) -> tuple[Union[Term, BoolNode], int]:
    """Parse tokens[pos:] into an AST node. Returns ``(node, new_pos)``."""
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

    Args:
        expr: Boolean keyword string, e.g. ``'(LLM OR GPT) AND agent'``.

    Returns:
        A ``Term`` or ``BoolNode``.

    Raises:
        ValueError: Empty expression, unbalanced parentheses, missing
            operators, or dangling operators.

    Examples:
        >>> parse_boolean_query("LLM")
        Term(value='LLM', negated=False)
        >>> parse_boolean_query("LLM AND agent")
        BoolNode(op='AND', children=[Term(value='LLM', ...), Term(value='agent', ...)])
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
    """Raise ValueError if *search_in* names no fields or any invalid token."""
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

    Args:
        keywords:    ``list[str]``, a ``Term``, or a ``BoolNode``.
        keyword_op:  Connector for list path: ``"AND"`` or ``"OR"``.
        keyword_not: Exclusion terms for list path.
        search_in:   Comma-separated scope fields.

    Returns:
        Keyword fragment ready to append to a search query.

    Raises:
        ValueError: Invalid ``keyword_op`` or ``search_in`` tokens.

    Examples:
        >>> build_keyword_qualifier(["LLM"])
        '"LLM" in:name,description'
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
    """
    if not (term.startswith("(") and term.endswith(")")):
        return False
    try:
        parse_boolean_query(term)
    except ValueError:
        return False
    return True


def _scoped_ast_fragment(node: Union[Term, BoolNode], scope: str) -> str:
    """Serialise an AST child, appending *scope* to every leaf term."""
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
    match.  ``BoolNode`` children are combined with AND / OR.

    Args:
        node:       Parsed AST (from :func:`parse_boolean_query`).
        text_lower: Pre-lower-cased text to match against.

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

    Plain terms (including multi-word phrases) are substring-matched.
    Wildcard-expanded groups like ``(analyse OR analyze)`` are parsed as
    boolean sub-expressions; if parsing fails the term falls back to a
    literal substring match.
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

    Positive terms are combined with ``keyword_op`` (AND / OR); each
    ``keyword_not`` term then excludes the text when it matches.
    """
    op = keyword_op.strip().upper()
    if op not in VALID_KEYWORD_OPS:
        op = "AND"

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

    ``repo`` must expose ``full_name`` and ``description`` attributes
    (i.e. a :class:`~daily_github_pulse.forges.base.ForgeRepo`).  ``q`` is
    duck-typed as a ``SearchQuery`` (uses ``bool_query``, ``keywords``,
    ``keyword``, ``keyword_op``, ``keyword_not``, ``search_in``).

    ``search_in`` scoping note: only ``name`` and ``description`` exist in
    forge search payloads.  A ``readme`` scope is unavailable client-side
    and ignored; a ``readme``-only scope cannot be honoured and matches
    everything (better a wide net than silently dropping all results).

    Browse mode (no keyword constraints at all) matches everything.

    Returns:
        True when the repo should be kept.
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
    """Load the NLTK words corpus as a lower-cased set, or None."""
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

    Args:
        term:         Keyword that may contain ``?`` and/or ``*``.
        wordlist:     Optional pre-loaded word set.
        max_variants: Upper bound on variants (default 20).

    Returns:
        Matching words, or ``[term]`` when no expansion applies.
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

    Args:
        keywords: Raw keyword strings.
        wordlist: Optional pre-loaded word set.

    Returns:
        New list with wildcard terms replaced by ``(a OR b OR ...)``.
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
