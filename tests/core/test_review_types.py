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
from literate.core.stages import CHECKPOINTS

SCOPING = dict(
    name="scoping",
    reviewers=1,
    agent_may_exclude_alone=False,
    human_checks="unsure_and_includes",
    quality_scoring=False,
    required_fields=("title", "year", "source"),
    reporting_checklist="PRISMA-ScR",
    calibration_size=20,
)


def test_fields_and_validation() -> None:
    settings = ReviewSettings(**SCOPING)
    # the SPEC §3.3 fields, plus the H8 checkpoints and appraisal tool (contract C2, C7)
    assert set(ReviewSettings.model_fields) == set(SCOPING) | {"checkpoints", "appraisal_tool"}
    assert settings.calibration_size == 20
    assert ReviewSettings(**{**SCOPING, "calibration_size": 5}).calibration_size == 5
    assert ReviewSettings.model_fields["calibration_size"].default == 20
    with pytest.raises(ValidationError):
        ReviewSettings(**{**SCOPING, "extra": 1})  # unknown field
    bad_values = [
        {"reviewers": 3},
        {"reviewers": 0},
        {"agent_may_exclude_alone": "yes"},
        {"human_checks": "sometimes"},
        {"quality_scoring": None},
        {"required_fields": ()},
        {"required_fields": ("title", "title")},
        {"required_fields": (" title",)},
        {"required_fields": "title"},  # a bare string is not a list of names
        {"reporting_checklist": "PRISMA-2020"},
        {"calibration_size": 0},
        {"name": ""},
        {"checkpoints": ("project", "scoping")},  # missing the core path
        {"checkpoints": ("nowhere",)},
        {"checkpoints": tuple(reversed(get_bundle("systematic").checkpoints))},  # out of order
        {"appraisal_tool": "mmat-2018"},  # a tool without the appraisal checkpoint
    ]
    for change in bad_values:
        with pytest.raises(ValidationError):
            ReviewSettings(**{**SCOPING, **change})
    # frozen: stage code cannot mutate a bundle, not even its collection in place
    with pytest.raises(ValidationError):
        settings.reviewers = 2  # type: ignore[misc]
    assert isinstance(settings.required_fields, tuple)
    assert not hasattr(settings.required_fields, "append")
    assert settings.checks == HumanChecks(mode="unsure_and_includes")


def test_spot_check_fraction() -> None:
    settings = ReviewSettings(**{**SCOPING, "human_checks": "spot_check:0.25"})
    assert settings.human_checks == "spot_check:0.25"
    assert settings.checks.mode == "spot_check" and settings.checks.fraction == 0.25
    assert ReviewSettings(**{**SCOPING, "human_checks": "spot_check:1"}).human_checks == (
        "spot_check:1.0"
    )
    # the stored string is exact, not rounded
    exact = ReviewSettings(**{**SCOPING, "human_checks": "spot_check:0.1234567"})
    assert exact.human_checks == "spot_check:0.1234567" and exact.checks.fraction == 0.1234567
    assert ReviewSettings(**{**SCOPING, "human_checks": "spot_check:.25"}).checks.fraction == 0.25
    bad_fractions = (
        "spot_check:0",
        "spot_check:1.5",
        "spot_check:-0.1",
        "spot_check:",
        "spot_check:x",
        "spot_check:1e-1",  # lenient float syntax is rejected
        "spot_check: 0.2",
        "spot_check:0.2_5",
        "spot_check:nan",
    )
    for bad in bad_fractions:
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
    # mode and fraction must agree
    with pytest.raises(ValidationError, match="needs a fraction"):
        HumanChecks(mode="spot_check")
    with pytest.raises(ValidationError, match="takes no fraction"):
        HumanChecks(mode="all", fraction=0.5)
    # a typo never reads as "nobody needs to look"
    for bad in ("Include", "included", "", "maybe"):
        with pytest.raises(ValueError, match="unknown decision"):
            some.applies_to(bad)  # type: ignore[arg-type]


def test_builtin_bundles() -> None:
    assert REVIEW_TYPES == ("scoping", "systematic", "rapid")
    assert set(BUNDLES) == set(REVIEW_TYPES)
    assert bundle_names() == ["rapid", "scoping", "systematic"]
    for name, bundle in BUNDLES.items():
        assert bundle.name == name
    assert BUNDLES["scoping"] == ReviewSettings(**SCOPING)
    assert "filter.fulltext" not in BUNDLES["scoping"].checkpoints
    assert "appraisal" not in BUNDLES["rapid"].checkpoints
    assert BUNDLES["systematic"].checkpoints == CHECKPOINTS
    assert BUNDLES["systematic"].appraisal_tool == "se-quality-2008"
    assert BUNDLES["systematic"] == ReviewSettings(
        name="systematic",
        reviewers=2,
        agent_may_exclude_alone=False,
        human_checks="all",
        quality_scoring=True,
        required_fields=("title", "year", "source", "doi"),
        reporting_checklist="PRISMA-2020+PRISMA-S",
        calibration_size=20,
        checkpoints=CHECKPOINTS,
        appraisal_tool="se-quality-2008",
    )
    assert BUNDLES["rapid"] == ReviewSettings(
        name="rapid",
        reviewers=1,
        agent_may_exclude_alone=True,
        human_checks="spot_check:0.2",
        quality_scoring=False,
        required_fields=("title", "year", "source"),
        reporting_checklist="PRISMA-RR-draft",
        calibration_size=10,
    )
    # the mapping itself is read-only
    with pytest.raises(TypeError):
        BUNDLES["mine"] = BUNDLES["scoping"]  # type: ignore[index]
    assert tuple(BUNDLES) == REVIEW_TYPES  # same order, derived from one Literal


def test_round_trips_through_json_and_dicts() -> None:
    for bundle in BUNDLES.values():
        dumped = bundle.model_dump(mode="json")
        assert dumped["required_fields"] == list(bundle.required_fields)  # a list in JSON form
        again = ReviewSettings.model_validate(dumped)  # a list on the way in …
        assert again == bundle
        assert isinstance(again.required_fields, tuple)  # … a tuple inside
        assert ReviewSettings.model_validate_json(bundle.model_dump_json()) == bundle
    with_list = ReviewSettings(**{**SCOPING, "required_fields": ["title", "year"]})
    assert with_list.required_fields == ("title", "year")


def test_bundles_cannot_be_changed_in_place() -> None:
    before = BUNDLES["scoping"].model_dump()
    shared = get_bundle("scoping")
    with pytest.raises(AttributeError):
        shared.required_fields.append("doi")  # type: ignore[attr-defined]
    with pytest.raises(TypeError):
        shared.required_fields[0] = "x"  # type: ignore[index]
    with pytest.raises(ValidationError):
        shared.calibration_size = 1  # type: ignore[misc]
    assert BUNDLES["scoping"].model_dump() == before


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
