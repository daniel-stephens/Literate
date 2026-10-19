"""Settings bundles per review type (issue #16, H0-7)."""

import pytest
from pydantic import ValidationError

from literate.core.review_types import (
    BUNDLES,
    REVIEW_TYPES,
    HumanChecks,
    ReviewSettings,
    UnknownBundleError,
    bundle_names,
    get_bundle,
    validate_bundle,
)

SCOPING = dict(
    name="scoping",
    reviewers=1,
    agent_may_exclude_alone=False,
    human_checks="unsure_and_includes",
    quality_scoring=False,
    required_fields=["title", "year", "source"],
    reporting_checklist="PRISMA-ScR",
    calibration_size=20,
)


def test_fields_and_validation() -> None:
    settings = ReviewSettings(**SCOPING)
    assert set(ReviewSettings.model_fields) == set(SCOPING)  # exactly the SPEC §3.3 fields
    assert settings.calibration_size == 20
    assert ReviewSettings(**{**SCOPING, "calibration_size": 5}).calibration_size == 5
    assert "calibration_size" not in ReviewSettings.model_fields["calibration_size"].metadata
    assert ReviewSettings.model_fields["calibration_size"].default == 20
    with pytest.raises(ValidationError):
        ReviewSettings(**{**SCOPING, "extra": 1})  # unknown field
    bad_values = [
        {"reviewers": 3},
        {"reviewers": 0},
        {"agent_may_exclude_alone": "yes"},
        {"human_checks": "sometimes"},
        {"quality_scoring": None},
        {"required_fields": []},
        {"required_fields": ["title", "title"]},
        {"required_fields": [" title"]},
        {"reporting_checklist": "PRISMA-2020"},
        {"calibration_size": 0},
        {"name": ""},
    ]
    for change in bad_values:
        with pytest.raises(ValidationError):
            ReviewSettings(**{**SCOPING, **change})
    # frozen: stage code cannot mutate a bundle
    with pytest.raises(ValidationError):
        settings.reviewers = 2  # type: ignore[misc]
    assert settings.checks == HumanChecks(mode="unsure_and_includes")


def test_spot_check_fraction() -> None:
    settings = ReviewSettings(**{**SCOPING, "human_checks": "spot_check:0.25"})
    assert settings.human_checks == "spot_check:0.25"
    assert settings.checks.mode == "spot_check" and settings.checks.fraction == 0.25
    assert (
        ReviewSettings(**{**SCOPING, "human_checks": "spot_check:1"}).human_checks == "spot_check:1"
    )
    for bad in ("spot_check:0", "spot_check:1.5", "spot_check:-0.1", "spot_check:", "spot_check:x"):
        with pytest.raises(ValidationError):
            ReviewSettings(**{**SCOPING, "human_checks": bad})
        with pytest.raises(ValueError):
            HumanChecks.parse(bad)


def test_human_checks() -> None:
    spot = HumanChecks.parse("spot_check:0.2")
    assert spot == HumanChecks(mode="spot_check", fraction=0.2)
    assert str(spot) == "spot_check:0.2"
    every = HumanChecks.parse("all")
    assert every == HumanChecks(mode="all") and every.fraction is None and str(every) == "all"
    some = HumanChecks.parse("unsure_and_includes")
    assert str(some) == "unsure_and_includes"
    for text in ("all", "unsure_and_includes", "spot_check:0.2", "spot_check:0.05"):
        assert str(HumanChecks.parse(text)) == text  # round-trips
    assert [every.applies_to(d) for d in ("include", "exclude", "unsure")] == [True, True, True]
    assert [some.applies_to(d) for d in ("include", "exclude", "unsure")] == [True, False, True]
    assert [spot.applies_to(d) for d in ("include", "exclude", "unsure")] == [False, False, False]
    with pytest.raises(ValueError, match="human_checks must be"):
        HumanChecks.parse("most")
    with pytest.raises(ValidationError):
        HumanChecks(mode="all", fraction=2.0)


def test_builtin_bundles() -> None:
    assert REVIEW_TYPES == ("scoping", "systematic", "rapid")
    assert set(BUNDLES) == set(REVIEW_TYPES)
    assert bundle_names() == ["rapid", "scoping", "systematic"]
    for name, bundle in BUNDLES.items():
        assert bundle.name == name
    assert BUNDLES["scoping"] == ReviewSettings(**SCOPING)
    assert BUNDLES["systematic"] == ReviewSettings(
        name="systematic",
        reviewers=2,
        agent_may_exclude_alone=False,
        human_checks="all",
        quality_scoring=True,
        required_fields=["title", "year", "source", "doi"],
        reporting_checklist="PRISMA-2020+PRISMA-S",
        calibration_size=20,
    )
    assert BUNDLES["rapid"] == ReviewSettings(
        name="rapid",
        reviewers=1,
        agent_may_exclude_alone=True,
        human_checks="spot_check:0.2",
        quality_scoring=False,
        required_fields=["title", "year", "source"],
        reporting_checklist="PRISMA-RR-draft",
        calibration_size=10,
    )
    # the mapping itself is read-only
    with pytest.raises(TypeError):
        BUNDLES["mine"] = BUNDLES["scoping"]  # type: ignore[index]


def test_get_bundle() -> None:
    assert get_bundle("scoping") is BUNDLES["scoping"]
    with pytest.raises(UnknownBundleError, match="unknown settings bundle 'fast'"):
        get_bundle("fast")
    assert validate_bundle("rapid") is BUNDLES["rapid"]
    assert validate_bundle("rapid", "systematic") is BUNDLES["systematic"]
    assert validate_bundle("scoping", None) is BUNDLES["scoping"]
    with pytest.raises(UnknownBundleError, match="unknown review type 'umbrella'"):
        validate_bundle("umbrella")
    with pytest.raises(UnknownBundleError, match="unknown settings bundle 'fast'"):
        validate_bundle("scoping", "fast")
    assert issubclass(UnknownBundleError, ValueError)
