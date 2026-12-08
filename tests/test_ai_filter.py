"""
tests/test_ai_filter.py — LLM relevance filter unit tests.

Covers ``daily_github_pulse.ai.filter`` (round-6 gap, was 48% coverage):
environment-based config loading, repo identity extraction, the OpenAI
and Anthropic call wrappers, per-repo relevance verdicts, the fallback
policy in ``apply_ai_filter``, and GitHub README snippet fetching.

All network and LLM calls are mocked (``requests`` is patched, the
optional ``anthropic`` package is faked via ``sys.modules``) — no network
access or real API keys are required.

Run:
    pytest tests/test_ai_filter.py -v
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock, patch

import pytest

from daily_github_pulse.ai.filter import (
    AIFilterConfig,
    apply_ai_filter,
    call_anthropic,
    call_openai_compatible,
    fetch_readme_snippet,
    is_repo_relevant,
    load_ai_filter_config,
    repo_identity,
)
from daily_github_pulse.forges.base import ForgeRepo


def _repo(full_name: str = "owner/repo", description: str | None = "desc"):
    """Build a minimal ``ForgeRepo`` fixture for the filter tests.

    Args:
        full_name: Repository slug to embed in the fixture.
        description: Repository description, or None for no description.

    Returns:
        A ``ForgeRepo`` with fixed id/URL and the given name and
        description — enough surface for identity and relevance checks.
    """
    return ForgeRepo(
        forge="github",
        id="1",
        full_name=full_name,
        stars=1,
        forks=0,
        language=None,
        description=description,
        created_at="",
        updated_at="",
        url=f"https://github.com/{full_name}",
    )


class TestLoadAiFilterConfig:
    """Environment-driven config loading for the AI filter.

    Verifies that filtering stays disabled without credentials and that
    provider defaults, overrides, and per-provider key requirements behave
    as documented — a misconfigured loader would silently enable or skip
    LLM filtering in production.
    """

    def test_none_without_key(self, monkeypatch):
        """No AI credentials in the environment → config is None.

        With AI_API_KEY, ANTHROPIC_API_KEY and AI_PROVIDER all removed,
        ``load_ai_filter_config()`` must return None so the CLI skips
        filtering; catches a regression that enables the filter without a
        key (guaranteed API failures).
        """
        for var in ("AI_API_KEY", "ANTHROPIC_API_KEY", "AI_PROVIDER"):
            monkeypatch.delenv(var, raising=False)
        assert load_ai_filter_config() is None

    def test_openai_defaults(self, monkeypatch):
        """AI_API_KEY alone selects the OpenAI provider with defaults.

        With only AI_API_KEY set, the config must use provider
        "openai", model "gpt-4o-mini" and base URL
        "https://api.openai.com/v1"; catches silent drift of the default
        endpoint or model.
        """
        monkeypatch.setenv("AI_API_KEY", "sk-test")
        for var in ("AI_PROVIDER", "AI_BASE_URL", "AI_MODEL", "ANTHROPIC_API_KEY"):
            monkeypatch.delenv(var, raising=False)
        cfg = load_ai_filter_config()
        assert cfg is not None
        assert cfg.provider == "openai"
        assert cfg.model == "gpt-4o-mini"
        assert cfg.base_url == "https://api.openai.com/v1"

    def test_openai_env_overrides(self, monkeypatch):
        """AI_BASE_URL/AI_MODEL override defaults; trailing slash stripped.

        With AI_BASE_URL="http://localhost:11434/v1/" and
        AI_MODEL="llama3.2", the config keeps the custom base URL with the
        trailing slash removed and the custom model — catches URL-join
        breakage from an unstripped slash and ignored overrides.
        """
        monkeypatch.setenv("AI_API_KEY", "sk-test")
        monkeypatch.setenv("AI_BASE_URL", "http://localhost:11434/v1/")
        monkeypatch.setenv("AI_MODEL", "llama3.2")
        cfg = load_ai_filter_config()
        assert cfg is not None
        assert cfg.base_url == "http://localhost:11434/v1"  # slash stripped
        assert cfg.model == "llama3.2"

    def test_anthropic(self, monkeypatch):
        """AI_PROVIDER=anthropic + ANTHROPIC_API_KEY → anthropic config.

        The config must use provider "anthropic" and default to model
        "claude-haiku-4-5" when ANTHROPIC_MODEL is unset; catches the
        provider switch not selecting the Anthropic code path.
        """
        monkeypatch.setenv("AI_PROVIDER", "anthropic")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
        cfg = load_ai_filter_config()
        assert cfg is not None
        assert cfg.provider == "anthropic"
        assert cfg.model == "claude-haiku-4-5"

    def test_anthropic_without_key_is_none(self, monkeypatch):
        """Anthropic provider without its key → config is None.

        With AI_PROVIDER=anthropic but ANTHROPIC_API_KEY removed, the
        loader must return None rather than a half-configured Anthropic
        config; catches key checks that only look at AI_API_KEY.
        """
        monkeypatch.setenv("AI_PROVIDER", "anthropic")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        assert load_ai_filter_config() is None


class TestRepoIdentity:
    """``repo_identity`` normalisation across input shapes.

    The filter identifies repos by (full_name, description); this group
    pins that extraction for ForgeRepo objects, plain dicts, and rejects
    unsupported types instead of guessing.
    """

    def test_forge_repo(self):
        """A ForgeRepo yields its (full_name, description) tuple.

        ``repo_identity(_repo())`` must return ("owner/repo", "desc");
        catches the ForgeRepo branch reading the wrong attributes.
        """
        assert repo_identity(_repo()) == ("owner/repo", "desc")

    def test_dict_missing_description(self):
        """A dict without 'description' normalises to an empty string.

        ``repo_identity({"full_name": "a/b"})`` returns ("a/b", "");
        catches None leaking through as the description (crashes or
        'None' in prompts).
        """
        assert repo_identity({"full_name": "a/b"}) == ("a/b", "")

    def test_unsupported_raises(self):
        """An unsupported input type raises ValueError.

        Passing 42 must raise ValueError rather than being silently
        coerced; catches over-permissive identity extraction.
        """
        with pytest.raises(ValueError):
            repo_identity(42)


class TestCallOpenaiCompatible:
    """The OpenAI-compatible chat-completions HTTP wrapper.

    Verifies response unwrapping/stripping and that a malformed payload
    surfaces as a clear ValueError instead of a KeyError deep in parsing.
    """

    def test_success(self):
        """A well-shaped 200 response returns the stripped message.

        With ``requests.post`` mocked to return choices[0].message.content
        " YES: ok ", the wrapper returns "YES: ok" (whitespace stripped);
        catches lost stripping that would corrupt verdict parsing.
        """
        resp = MagicMock()
        resp.json.return_value = {"choices": [{"message": {"content": " YES: ok "}}]}
        resp.raise_for_status.return_value = None
        with patch("daily_github_pulse.ai.filter.requests.post", return_value=resp):
            out = call_openai_compatible(AIFilterConfig(api_key="k"), "sys", "user")
        assert out == "YES: ok"

    def test_bad_shape_raises(self):
        """An unexpected JSON shape raises ValueError, not KeyError.

        A response whose JSON lacks "choices" must raise ValueError
        matching "Unexpected LLM response shape"; catches raw dict indexing
        that would crash with an opaque KeyError.
        """
        resp = MagicMock()
        resp.json.return_value = {"unexpected": True}
        resp.raise_for_status.return_value = None
        with patch("daily_github_pulse.ai.filter.requests.post", return_value=resp):
            with pytest.raises(ValueError, match="Unexpected LLM response shape"):
                call_openai_compatible(AIFilterConfig(api_key="k"), "sys", "user")


class TestCallAnthropic:
    """The optional Anthropic SDK wrapper.

    Verifies text-block extraction from a faked SDK, the friendly error
    when no text block is returned, and the actionable ImportError when
    the ``anthropic`` package is not installed.
    """

    def test_success_text_block(self):
        """A faked SDK response with a text block returns its text.

        With ``sys.modules["anthropic"]`` faked so messages.create returns
        a content list containing one block with .text="YES: ok", the
        wrapper returns "YES: ok"; catches content-block unwrapping bugs.
        """
        fake_module = MagicMock()
        block = MagicMock(spec=["text"])
        block.text = "YES: ok"
        fake_module.Anthropic.return_value.messages.create.return_value = MagicMock(
            content=[block]
        )
        with patch.dict(sys.modules, {"anthropic": fake_module}):
            out = call_anthropic(
                AIFilterConfig(api_key="k", provider="anthropic"), "sys", "user"
            )
        assert out == "YES: ok"

    def test_no_text_block_raises(self):
        """A content list without a text block raises RuntimeError.

        When the faked SDK returns a block lacking ``.text``, the wrapper
        must raise RuntimeError matching "no text block" rather than
        AttributeError; catches unguarded block attribute access.
        """
        fake_module = MagicMock()
        block = MagicMock(spec=["type"])  # no .text attribute
        fake_module.Anthropic.return_value.messages.create.return_value = MagicMock(
            content=[block]
        )
        with patch.dict(sys.modules, {"anthropic": fake_module}):
            with pytest.raises(RuntimeError, match="no text block"):
                call_anthropic(AIFilterConfig(api_key="k"), "sys", "user")

    def test_missing_package_raises_friendly_importerror(self, monkeypatch):
        """A missing 'anthropic' package raises a friendly ImportError.

        Setting sys.modules["anthropic"] = None makes ``import anthropic``
        fail; the wrapper must surface an ImportError mentioning
        "anthropic" (installation hint) instead of a bare traceback.
        """
        # sys.modules[name] = None makes `import name` raise ImportError.
        monkeypatch.setitem(sys.modules, "anthropic", None)
        with pytest.raises(ImportError, match="anthropic"):
            call_anthropic(AIFilterConfig(api_key="k"), "sys", "user")


class TestIsRepoRelevant:
    """Per-repo verdict parsing in ``is_repo_relevant``.

    With the README fetch and the LLM call stubbed, pins how YES/other
    replies are parsed into (relevant, reason) and that transport failures
    are wrapped in RuntimeError for the caller's fallback policy.
    """

    def _run(self, llm_reply):
        """Run ``is_repo_relevant`` with the LLM and README fetch stubbed.

        Args:
            llm_reply: Canned string the fake OpenAI-compatible call
                returns as the LLM verdict.

        Returns:
            The ``(relevant, reason)`` tuple produced by
            ``is_repo_relevant`` for the fixture repo and query "q".
        """
        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet", return_value=""
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            return_value=llm_reply,
        ):
            return is_repo_relevant(_repo(), "q", AIFilterConfig(api_key="k"))

    def test_yes_parses_reason(self):
        """A "YES: reason" reply parses into (True, reason).

        The reply "YES: implements the pattern" must yield relevant=True
        and reason="implements the pattern"; catches the YES branch
        dropping or mangling the reason text.
        """
        relevant, reason = self._run("YES: implements the pattern")
        assert relevant is True
        assert reason == "implements the pattern"

    def test_non_yes_is_not_relevant(self):
        """Any non-YES reply is treated as not relevant.

        The reply "MAYBE: unclear" must yield relevant=False (the
        underscore-reason is discarded); catches over-eager matching that
        accepts replies other than a leading YES.
        """
        relevant, _ = self._run("MAYBE: unclear")
        assert relevant is False

    def test_reply_without_colon_kept_as_reason(self):
        """A bare "YES" (no colon) is relevant with the reply as reason.

        The reply "YES" must yield relevant=True and reason="YES" — the
        whole reply is kept when there is no colon; catches an off-by-one
        or split-error on colon-less replies.
        """
        relevant, reason = self._run("YES")
        assert relevant is True
        assert reason == "YES"

    def test_transport_failure_raises_runtimeerror(self):
        """A requests transport error is wrapped in RuntimeError.

        When the LLM call raises requests.ConnectionError,
        ``is_repo_relevant`` must raise RuntimeError matching "LLM call
        failed" so ``apply_ai_filter``'s fallback policy can catch it;
        catches the raw exception leaking past the wrapper.
        """
        import requests

        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet", return_value=""
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            side_effect=requests.ConnectionError("down"),
        ):
            with pytest.raises(RuntimeError, match="LLM call failed"):
                is_repo_relevant(_repo(), "q", AIFilterConfig(api_key="k"))


class TestApplyAiFilter:
    """Fallback policy and reporting in ``apply_ai_filter``.

    Verifies that an invalid fallback is rejected up front, that
    "passthrough" returns the original dict when filtering fails, that
    "fail" re-raises, and that verbose mode prints per-repo verdicts.
    """

    def test_invalid_fallback_raises(self):
        """An unknown fallback value raises ValueError immediately.

        fallback="bogus" must raise ValueError matching "Invalid
        fallback" before any repo is filtered; catches silent acceptance
        of a typo'd fallback mode.
        """
        with pytest.raises(ValueError, match="Invalid fallback"):
            apply_ai_filter(
                {"C": []}, "q", AIFilterConfig(api_key="k"), fallback="bogus"
            )

    def test_passthrough_returns_unfiltered_original(self):
        """fallback="passthrough" returns the original dict on failure.

        With ``is_repo_relevant`` raising, the result must be the very
        same object passed in (``out is repos``) — unfiltered but not
        rebuilt; catches passthrough cloning or partially filtering.
        """
        repos = {"C": [_repo()]}
        with patch(
            "daily_github_pulse.ai.filter.is_repo_relevant",
            side_effect=RuntimeError("down"),
        ):
            out = apply_ai_filter(
                repos, "q", AIFilterConfig(api_key="k"),
                fallback="passthrough", verbose=False,
            )
        assert out is repos

    def test_fail_reraises(self):
        """fallback="fail" re-raises the filtering error.

        With ``is_repo_relevant`` raising RuntimeError, ``apply_ai_filter``
        must propagate it rather than swallowing it; catches the fail mode
        behaving like passthrough.
        """
        with patch(
            "daily_github_pulse.ai.filter.is_repo_relevant",
            side_effect=RuntimeError("down"),
        ):
            with pytest.raises(RuntimeError):
                apply_ai_filter(
                    {"C": [_repo()]}, "q", AIFilterConfig(api_key="k"),
                    fallback="fail", verbose=False,
                )

    def test_verbose_prints_verdicts(self, capsys):
        """verbose=True prints each repo's verdict to stderr.

        With a mocked "YES: ok" reply, stderr must contain the repo name
        "owner/repo" and the "✓" marker; catches verbose output being
        dropped or written to stdout instead of stderr.
        """
        with patch(
            "daily_github_pulse.ai.filter.fetch_readme_snippet", return_value=""
        ), patch(
            "daily_github_pulse.ai.filter.call_openai_compatible",
            return_value="YES: ok",
        ):
            apply_ai_filter(
                {"C": [_repo()]}, "q", AIFilterConfig(api_key="k"), verbose=True
            )
        err = capsys.readouterr().err
        assert "owner/repo" in err
        assert "✓" in err


class TestFetchReadmeSnippetGithubPath:
    """GitHub raw-README fetching in ``fetch_readme_snippet``.

    Pins best-effort behaviour: any failure (404 or transport error)
    degrades to an empty string so a missing README never aborts
    filtering, while a successful fetch returns the snippet.
    """

    def test_404_returns_empty(self):
        """A 404 response degrades to an empty string.

        With ``requests.get`` returning status_code 404,
        ``fetch_readme_snippet("a/b")`` returns ""; catches a missing
        README being treated as an error instead of "no snippet".
        """
        with patch(
            "daily_github_pulse.ai.filter.requests.get",
            return_value=MagicMock(status_code=404),
        ):
            assert fetch_readme_snippet("a/b") == ""

    def test_success_returns_snippet(self):
        """A 200 response returns the README text verbatim.

        With status_code 200 and text "# readme", the function returns
        "# readme"; catches the success path mangling or emptying the
        snippet.
        """
        resp = MagicMock(status_code=200)
        resp.text = "# readme"
        with patch("daily_github_pulse.ai.filter.requests.get", return_value=resp):
            assert fetch_readme_snippet("a/b") == "# readme"

    def test_transport_error_returns_empty(self):
        """A transport error degrades to an empty string.

        With ``requests.get`` raising requests.ConnectionError, the
        function returns "" instead of propagating; catches network errors
        aborting the whole filter run.
        """
        import requests

        with patch(
            "daily_github_pulse.ai.filter.requests.get",
            side_effect=requests.ConnectionError("x"),
        ):
            assert fetch_readme_snippet("a/b") == ""