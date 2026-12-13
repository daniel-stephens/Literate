"""Settings bundles per review type (SPEC §3.3).

One :class:`ReviewSettings` per review type says how strict the pipeline is: how many reviewers,
whether the agent may exclude a paper alone, which decisions a human must check, whether quality
is scored, which metadata fields are required, which reporting checklist applies and how many
papers the calibration uses. Stages read the bundle instead of hard-coding behaviour. v0 implements
``scoping``; ``systematic`` and ``rapid`` exist and validate, and their extra features are later
backlog items.

Bundles are frozen: stage code cannot change one, and a project's ``project.yaml`` names the bundle
it was created with.
"""

from __future__ import annotations

import re
from types import MappingProxyType
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from literate.core.models import DecisionValue
from literate.core.stages import APPRAISAL, CHECKPOINTS, FULLTEXT

ReviewType = Literal["scoping", "systematic", "rapid"]
REVIEW_TYPES: tuple[str, ...] = get_args(ReviewType)
DECISION_VALUES: tuple[str, ...] = get_args(DecisionValue)

HumanChecksMode = Literal["all", "unsure_and_includes", "spot_check"]
ReportingChecklist = Literal["PRISMA-ScR", "PRISMA-2020+PRISMA-S", "PRISMA-RR-draft"]

SPOT_CHECK_PREFIX = "spot_check:"
_FRACTION = re.compile(r"^(0|1|0?\.\d+|1\.0+)$")
"""A plain decimal fraction: ``0.2``, ``.25``, ``1``; no exponents, spaces or underscores."""


class UnknownBundleError(ValueError):
    """The named review type or settings bundle does not exist."""


class HumanChecks(BaseModel):
    """Which screening decisions a human must check: the parsed form of ``human_checks``.

    ``all``: every decision. ``unsure_and_includes``: includes and unsures (the agent's excludes
    stand unless the bundle says otherwise). ``spot_check:<fraction>``: a random sample of that
    fraction, drawn by the filter stage; :meth:`applies_to` is ``False`` because no single decision
    is required by rule.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: HumanChecksMode
    fraction: float | None = Field(default=None, gt=0.0, le=1.0)
    """Required for ``spot_check``, forbidden otherwise."""

    @model_validator(mode="after")
    def _fraction_matches_mode(self) -> HumanChecks:
        if self.mode == "spot_check" and self.fraction is None:
            raise ValueError("spot_check needs a fraction")
        if self.mode != "spot_check" and self.fraction is not None:
            raise ValueError(f"{self.mode} takes no fraction")
        return self

    @classmethod
    def parse(cls, text: str) -> HumanChecks:
        """From the spec's string form: ``all``, ``unsure_and_includes`` or ``spot_check:0.2``.

        The fraction must be a plain decimal in (0, 1] (``0.2``, ``.25``, ``1``); exponents,
        spaces and underscores are rejected so the stored string is exactly what was written.

        Raises:
            ValueError: the text is not one of those forms or the fraction is not in (0, 1].
        """
        if text == "all":
            return cls(mode="all")
        if text == "unsure_and_includes":
            return cls(mode="unsure_and_includes")
        if text.startswith(SPOT_CHECK_PREFIX):
            raw = text[len(SPOT_CHECK_PREFIX) :]
            if not _FRACTION.match(raw):
                raise ValueError(f"spot_check fraction {raw!r} must be a decimal in (0, 1]")
            return cls(mode="spot_check", fraction=float(raw))
        raise ValueError(
            f"human_checks must be 'all', 'unsure_and_includes' or 'spot_check:<fraction>', "
            f"not {text!r}"
        )

    def __str__(self) -> str:
        if self.mode == "spot_check":
            return f"{SPOT_CHECK_PREFIX}{self.fraction!r}"
        return self.mode

    def applies_to(self, decision: DecisionValue) -> bool:
        """Whether a human must check a decision with this value by rule.

        Raises:
            ValueError: ``decision`` is not ``include``, ``exclude`` or ``unsure``; a typo must not
            read as "nobody needs to look".
        """
        if decision not in DECISION_VALUES:
            raise ValueError(
                f"unknown decision {decision!r}; expected one of {', '.join(DECISION_VALUES)}"
            )
        if self.mode == "all":
            return True
        if self.mode == "unsure_and_includes":
            return decision in ("include", "unsure")
        return False


CORE_CHECKPOINTS: tuple[str, ...] = (
    "project",
    "scoping",
    "gather.upload",
    "filter",
    "review",
    "synthesis",
    "done",
)
"""Checkpoints every review type has."""


class ReviewSettings(BaseModel):
    """The settings bundle of one review type (SPEC §3.3).

    Frozen, and its only collection is a tuple, so stage code cannot change a bundle in place;
    unknown fields are an error; values are checked strictly (``"yes"`` is not a bool), so a typo
    in a bundle fails at import rather than changing how strict a review is.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str = Field(min_length=1)
    reviewers: Literal[1, 2]
    agent_may_exclude_alone: bool
    human_checks: str
    """The spec's string form; :attr:`checks` is the parsed one."""
    quality_scoring: bool
    required_fields: tuple[str, ...] = Field(min_length=1)
    reporting_checklist: ReportingChecklist
    calibration_size: int = Field(default=20, ge=1)
    checkpoints: tuple[str, ...] = tuple(c for c in CHECKPOINTS if c not in (FULLTEXT, APPRAISAL))
    """The checkpoints this review type's method has, in order (H8-0, contract C2); the stage
    machine skips the rest. Every type has the core path from ``project`` to ``done``."""
    appraisal_tool: str | None = None
    """The quality appraisal tool a project of this type uses by default (H8-5): a file name under
    ``skills/appraisal/`` without ``.yaml``; ``None`` when the type does not appraise."""

    @field_validator("checkpoints", mode="before")
    @classmethod
    def _checkpoints_tuple(cls, value: object) -> object:
        return tuple(value) if isinstance(value, list) else value

    @field_validator("checkpoints")
    @classmethod
    def _known_ordered_core(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        unknown = [c for c in value if c not in CHECKPOINTS]
        if unknown:
            raise ValueError(f"unknown checkpoints {unknown}")
        if list(value) != [c for c in CHECKPOINTS if c in value]:
            raise ValueError("checkpoints must be in pipeline order, without duplicates")
        missing = [c for c in CORE_CHECKPOINTS if c not in value]
        if missing:
            raise ValueError(f"checkpoints must include {missing}")
        return value

    @model_validator(mode="after")
    def _appraisal_matches(self) -> ReviewSettings:
        if (APPRAISAL in self.checkpoints) != (self.appraisal_tool is not None):
            raise ValueError("appraisal_tool is set exactly when the appraisal checkpoint is used")
        return self

    @field_validator("human_checks")
    @classmethod
    def _parses(cls, text: str) -> str:
        return str(HumanChecks.parse(text))

    @field_validator("required_fields", mode="before")
    @classmethod
    def _tuple_from_list(cls, fields: object) -> object:
        # A JSON dump or a parsed YAML/JSON dict carries a list; accept it on the way in but keep
        # the tuple inside, so the shared bundle cannot be changed in place. Never a bare string.
        return tuple(fields) if isinstance(fields, list) else fields

    @field_validator("required_fields")
    @classmethod
    def _non_empty_names(cls, fields: tuple[str, ...]) -> tuple[str, ...]:
        if any(not f or f != f.strip() for f in fields):
            raise ValueError("required_fields must be non-empty names without surrounding spaces")
        if len(set(fields)) != len(fields):
            raise ValueError("required_fields has duplicates")
        return fields

    @property
    def checks(self) -> HumanChecks:
        """The parsed ``human_checks``."""
        return HumanChecks.parse(self.human_checks)


SYSTEMATIC_APPRAISAL_TOOL = "se-quality-2008"
"""The systematic bundle's appraisal tool: quality criteria for software-engineering studies after
Dybå & Dingsøyr (2008), since the first users review computing and AI literature (DECISIONS,
H8 field assumption). ``mmat-2018`` is the alternative for health and social-science studies."""

BUNDLES: MappingProxyType[str, ReviewSettings] = MappingProxyType(
    {
        "scoping": ReviewSettings(
            name="scoping",
            reviewers=1,
            agent_may_exclude_alone=False,
            human_checks="unsure_and_includes",
            quality_scoring=False,
            required_fields=("title", "year", "source"),
            reporting_checklist="PRISMA-ScR",
            calibration_size=20,
        ),
        "systematic": ReviewSettings(
            name="systematic",
            reviewers=2,
            agent_may_exclude_alone=False,
            human_checks="all",
            quality_scoring=True,
            required_fields=("title", "year", "source", "doi"),
            reporting_checklist="PRISMA-2020+PRISMA-S",
            calibration_size=20,
            checkpoints=CHECKPOINTS,
            appraisal_tool=SYSTEMATIC_APPRAISAL_TOOL,
        ),
        "rapid": ReviewSettings(
            name="rapid",
            reviewers=1,
            agent_may_exclude_alone=True,
            human_checks="spot_check:0.2",
            quality_scoring=False,
            required_fields=("title", "year", "source"),
            reporting_checklist="PRISMA-RR-draft",
            calibration_size=10,
        ),
    }
)
"""The built-in bundles, one per review type, read-only."""


def bundle_names() -> list[str]:
    """Names of the built-in bundles, sorted."""
    return sorted(BUNDLES)


def get_bundle(name: str) -> ReviewSettings:
    """The bundle called ``name``.

    Raises:
        UnknownBundleError: no such bundle.
    """
    try:
        return BUNDLES[name]
    except KeyError:
        raise UnknownBundleError(
            f"unknown settings bundle {name!r}; expected one of {', '.join(bundle_names())}"
        ) from None


def validate_bundle(review_type: str, settings_bundle: str | None = None) -> ReviewSettings:
    """Check a review type and bundle name as given to ``ProjectStore.create``; returns the bundle.

    Raises:
        UnknownBundleError: the review type is not one of :data:`REVIEW_TYPES`, or the bundle is
        not a built-in one.
    """
    if review_type not in REVIEW_TYPES:
        raise UnknownBundleError(
            f"unknown review type {review_type!r}; expected one of {', '.join(REVIEW_TYPES)}"
        )
    return get_bundle(settings_bundle or review_type)
