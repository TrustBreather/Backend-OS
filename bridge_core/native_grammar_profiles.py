"""Canonical native grammar profile registry and capability contract."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal


NATIVE_GRAMMAR_SYNTAX_STANDARD = "standard"
NATIVE_GRAMMAR_SYNTAX_BETA = "beta"
NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH = "unicode_batch_v1"
NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME = "unicode_frame_v1"
# New clients use Unicode Frame (v4). Keep the established Standard profile as
# the read-path fallback for legacy/corrupt persisted values.
DEFAULT_NATIVE_GRAMMAR_PROFILE_ID = NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME
LEGACY_NATIVE_GRAMMAR_PROFILE_ID = NATIVE_GRAMMAR_SYNTAX_STANDARD

ProfileStatus = Literal["stable", "experimental", "disabled"]


class NativeGrammarProfileError(ValueError):
    """Raised when a requested native grammar profile is not registered."""


@dataclass(frozen=True)
class NativeGrammarProfile:
    """Stable profile metadata consumed by prompt/parser/output boundaries."""

    id: str
    label: str
    version_label: str
    status: ProfileStatus
    parser_dialect: str
    prompt_dialect: str
    schema_dialect: str
    aecon_dialect: str
    batch_item_prefix: str
    batch_scope_end: str | None
    supports_batch: bool
    # AECON is a downstream result codec, not the request grammar.  Keep
    # path-factorization opt-in so a profile cannot inherit Beta markers by
    # falling through to a request-side dialect.
    aecon_path_factorization_enabled: bool = False
    # Unicode Frame has a separate semantic path-base declaration rendered
    # before result=...; it must not use the legacy AECON envelope.
    aecon_result_path_base_enabled: bool = False
    array_open_marker: str = ""
    array_item_marker: str = ""
    array_scope_close_marker: str = ""
    cdata_open_marker: str = "<![CDATA["
    cdata_close_marker: str = "]]>"
    tool_result_open_marker: str = ""
    tool_result_close_marker: str = ""
    tool_open_marker: str = ":::tool"
    tool_close_marker: str = ":::"
    checkpoint_open_marker: str = ":::checkpoint"
    example_open_marker: str = ":::#"

    @property
    def requires_explicit_scope_end(self) -> bool:
        return self.batch_scope_end is not None

    @property
    def uses_explicit_scope_rules(self) -> bool:
        return self.parser_dialect == "beta_v2"

    @property
    def uses_unicode_batch_rules(self) -> bool:
        return self.parser_dialect == "unicode_batch_v1"

    @property
    def uses_unicode_frame_boundary(self) -> bool:
        return any(
            (
                self.tool_open_marker != ":::tool",
                self.tool_close_marker != ":::",
                self.checkpoint_open_marker != ":::checkpoint",
                self.example_open_marker != ":::#",
            )
        )

    @property
    def uses_tool_result_frame(self) -> bool:
        return bool(self.tool_result_open_marker and self.tool_result_close_marker)

    @property
    def allows_standard_markdown_recovery(self) -> bool:
        return self.parser_dialect == "standard_v1"

    @property
    def preserves_literal_backslash_n(self) -> bool:
        return self.parser_dialect in {"beta_v2", "unicode_batch_v1"}

    @property
    def accepts_min_items_schema_constraint(self) -> bool:
        return self.schema_dialect in {"beta_v2", "unicode_batch_v1"}

    @property
    def displays_array_item_type(self) -> bool:
        return self.schema_dialect in {"beta_v2", "unicode_batch_v1"}

    @property
    def object_array_label(self) -> str:
        return "ObjectArray" if self.schema_dialect in {"beta_v2", "unicode_batch_v1"} else "ObjectBatch"

    @property
    def scalar_array_label(self) -> str:
        return "ScalarArray" if self.schema_dialect in {"beta_v2", "unicode_batch_v1"} else "ScalarBatch"

    def to_metadata(self) -> dict[str, Any]:
        """Return only safe metadata suitable for the local Extension API."""

        return {
            "id": self.id,
            "label": self.label,
            "version_label": self.version_label,
            "status": self.status,
            "supports_batch": self.supports_batch,
            "tool_open_marker": self.tool_open_marker,
            "tool_close_marker": self.tool_close_marker,
            "tool_result_open_marker": self.tool_result_open_marker,
            "tool_result_close_marker": self.tool_result_close_marker,
            "checkpoint_open_marker": self.checkpoint_open_marker,
            "example_open_marker": self.example_open_marker,
        }


_PROFILE_REGISTRY = MappingProxyType(
    {
        NATIVE_GRAMMAR_SYNTAX_STANDARD: NativeGrammarProfile(
            id=NATIVE_GRAMMAR_SYNTAX_STANDARD,
            label="Standard",
            version_label="v1",
            status="stable",
            parser_dialect="standard_v1",
            prompt_dialect="standard_v1",
            schema_dialect="standard_v1",
            aecon_dialect="standard_v1",
            aecon_path_factorization_enabled=True,
            aecon_result_path_base_enabled=True,
            batch_item_prefix="+ ",
            batch_scope_end=None,
            supports_batch=True,
            tool_result_open_marker=":::tool_result",
            tool_result_close_marker=":::",
        ),
        NATIVE_GRAMMAR_SYNTAX_BETA: NativeGrammarProfile(
            id=NATIVE_GRAMMAR_SYNTAX_BETA,
            label="Beta",
            version_label="v2",
            status="experimental",
            parser_dialect="beta_v2",
            prompt_dialect="beta_v2",
            schema_dialect="beta_v2",
            aecon_dialect="beta_v2",
            aecon_path_factorization_enabled=True,
            aecon_result_path_base_enabled=True,
            batch_item_prefix="+= ",
            batch_scope_end="@@end",
            supports_batch=True,
            array_open_marker="@@",
            array_item_marker="+= ",
            array_scope_close_marker="@@end",
            cdata_open_marker="<![CDATA[",
            cdata_close_marker="]]>",
            tool_result_open_marker=":::tool_result",
            tool_result_close_marker=":::",
        ),
        NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH: NativeGrammarProfile(
            id=NATIVE_GRAMMAR_SYNTAX_UNICODE_BATCH,
            label="Unicode Batch",
            version_label="v3",
            status="experimental",
            parser_dialect="unicode_batch_v1",
            prompt_dialect="unicode_batch_v1",
            schema_dialect="unicode_batch_v1",
            aecon_dialect="neutral_v1",
            aecon_path_factorization_enabled=False,
            aecon_result_path_base_enabled=True,
            batch_item_prefix="＋",
            batch_scope_end="－",
            supports_batch=True,
            array_open_marker="＠",
            array_item_marker="＋",
            array_scope_close_marker="－",
            cdata_open_marker="「",
            cdata_close_marker="」",
            tool_result_open_marker=":::tool_result",
            tool_result_close_marker=":::",
        ),
        NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME: NativeGrammarProfile(
            id=NATIVE_GRAMMAR_SYNTAX_UNICODE_FRAME,
            label="Unicode Frame",
            version_label="v4",
            status="experimental",
            parser_dialect="unicode_batch_v1",
            prompt_dialect="unicode_frame_v1",
            schema_dialect="unicode_batch_v1",
            aecon_dialect="path_base_v1",
            aecon_path_factorization_enabled=False,
            aecon_result_path_base_enabled=True,
            batch_item_prefix="＋",
            batch_scope_end="－",
            supports_batch=True,
            array_open_marker="＠",
            array_item_marker="＋",
            array_scope_close_marker="－",
            cdata_open_marker="「",
            cdata_close_marker="」",
            tool_open_marker="⟶tool",
            tool_close_marker="⟵",
            tool_result_open_marker="⟶tool_result",
            tool_result_close_marker="⟵",
            checkpoint_open_marker="⟶checkpoint",
            example_open_marker="⟶#",
        ),
    }
)


def get_native_grammar_profiles(
    *, include_disabled: bool = False
) -> tuple[NativeGrammarProfile, ...]:
    """Return registered profiles in stable insertion order."""

    profiles = tuple(_PROFILE_REGISTRY.values())
    if include_disabled:
        return profiles
    return tuple(profile for profile in profiles if profile.status != "disabled")


def get_native_grammar_profile_metadata(
    *, include_disabled: bool = False
) -> list[dict[str, Any]]:
    return [
        profile.to_metadata()
        for profile in get_native_grammar_profiles(include_disabled=include_disabled)
    ]


def resolve_native_grammar_profile(
    value: Any,
    *,
    strict: bool = False,
) -> NativeGrammarProfile:
    """Resolve a profile while keeping legacy fallback explicit."""

    candidate = str(value or "").strip().lower()
    profile = _PROFILE_REGISTRY.get(candidate)
    if profile is not None and profile.status != "disabled":
        return profile
    if strict:
        supported = ", ".join(_PROFILE_REGISTRY)
        if profile is not None and profile.status == "disabled":
            raise NativeGrammarProfileError(
                f"native grammar profile {candidate!r} is disabled; "
                "select an enabled profile"
            )
        raise NativeGrammarProfileError(
            f"unsupported native grammar profile {candidate!r}; "
            f"supported profiles: {supported}"
        )
    return _PROFILE_REGISTRY[LEGACY_NATIVE_GRAMMAR_PROFILE_ID]


def normalize_native_grammar_syntax_version(value: Any) -> str:
    """Legacy normalizer: unknown read-path values safely use Standard."""

    return resolve_native_grammar_profile(value).id


def validate_native_grammar_syntax_version(value: Any) -> str:
    """Strict write-path validation for an explicitly selected profile."""

    return resolve_native_grammar_profile(value, strict=True).id
