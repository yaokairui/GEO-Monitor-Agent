"""发现指标观测有效性、范围资格与固定题集配对校验。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, TypeAlias

from core.evaluator import answer_body

UNKNOWN_VALUE = "unknown"

UNPROMPTED_BASELINE = "unprompted_baseline"
BRANDED_BASELINE = "branded_baseline"
BRANDED_CONTROL = "branded_control"
EXPLORATION = "exploration"

QUESTION_TYPES = frozenset(
    {UNPROMPTED_BASELINE, BRANDED_BASELINE, BRANDED_CONTROL, EXPLORATION}
)

_SUCCESS_STATUSES = frozenset({"completed", "success"})
_FAILURE_STATUS_REASONS = {
    "failed": "status_failed",
    "partial": "status_partial",
    "timeout": "status_timeout",
    "cancelled": "status_cancelled",
    "interrupted": "status_interrupted",
}
_KNOWN_NOT_COMPLETED_STATUSES = frozenset(
    {"dry-run", "dry_run", "queued", "running", "pending", "skipped", "not_started"}
)
_CONFIG_FINGERPRINT_RE = re.compile(r"sha256:v1:[0-9a-fA-F]{64}\Z")

EligibilityStatus: TypeAlias = Literal["eligible", "not_applicable", "ineligible"]
MemberIdentity: TypeAlias = tuple[
    str | None,
    str | None,
    str | None,
    str | None,
    str | None,
]


@dataclass(frozen=True, slots=True)
class NormalizedObservation:
    """供分类器使用的观测快照；None 表示缺失，unknown 表示未知。"""

    observation_id: str | None
    brand_id: str | None
    question_id: str | None
    question_version: str | None
    question_type: str | None
    status: str | None
    answer: str | None
    platform: str | None
    channel: str | None
    geo_core_version: str | None = None
    exploration_queue_id: str | None = None
    exploration_queue_version: str | None = None
    alias_version: str | None = None
    effective_config_fingerprint: str | None = None
    pair_id: str | None = None


@dataclass(frozen=True, slots=True)
class ScopeEligibility:
    status: EligibilityStatus
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ObservationClassification:
    answer_body: str
    general_valid: bool
    general_exclusion_reasons: tuple[str, ...]
    baseline_metric: ScopeEligibility
    control_independent: ScopeEligibility
    exploration_independent: ScopeEligibility


@dataclass(frozen=True, slots=True)
class PairMember:
    """不可变题集清单中的一个成员，而非一次观测。"""

    brand_id: str | None
    geo_core_version: str | None
    question_id: str | None
    question_version: str | None
    question_type: str | None
    scenario: str
    applicable_platforms: tuple[str, ...]
    pair_id: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.scenario, str)
            or not self.scenario.strip()
            or self.scenario.strip().casefold() == UNKNOWN_VALUE
        ):
            raise ValueError("scenario must be a known non-empty string")
        if isinstance(self.applicable_platforms, (str, bytes)):
            raise TypeError("applicable_platforms must be a sequence of platform names")
        platforms = tuple(self.applicable_platforms)
        if not platforms or any(
            not isinstance(platform, str)
            or not platform.strip()
            or platform.strip().casefold() == UNKNOWN_VALUE
            for platform in platforms
        ):
            raise ValueError(
                "applicable_platforms must contain known non-empty strings"
            )
        if len(set(platforms)) != len(platforms):
            raise ValueError("applicable_platforms must not contain duplicates")
        object.__setattr__(self, "scenario", self.scenario.strip())
        object.__setattr__(self, "applicable_platforms", platforms)

    @property
    def identity(self) -> MemberIdentity:
        """成员身份不含 pair_id，以便发现同一成员被多个配对复用。"""
        return (
            self.brand_id,
            self.geo_core_version,
            self.question_id,
            self.question_version,
            self.question_type,
        )


@dataclass(frozen=True, slots=True)
class ControlPair:
    pair_id: str
    baseline_member: PairMember
    control_member: PairMember


@dataclass(frozen=True, slots=True)
class PairIssue:
    pair_id: str
    reasons: tuple[str, ...]
    member_identities: tuple[MemberIdentity, ...]


@dataclass(frozen=True, slots=True)
class MemberIssue:
    pair_id: str | None
    member_identity: MemberIdentity
    reasons: tuple[str, ...]
    related_pair_ids: tuple[str, ...] = ()
    occurrences: int = 1


@dataclass(frozen=True, slots=True)
class PairValidationResult:
    valid_pairs: tuple[ControlPair, ...]
    pair_issues: tuple[PairIssue, ...]
    member_issues: tuple[MemberIssue, ...]


def _known_value(value: str | None) -> bool:
    return value is not None and bool(value.strip()) and value != UNKNOWN_VALUE


def _missing_or_unknown_reason(
    value: str | None,
    missing_reason: str,
    unknown_reason: str,
) -> str | None:
    if value is None or not value.strip():
        return missing_reason
    if value == UNKNOWN_VALUE:
        return unknown_reason
    return None


def _status_reason(status: str | None) -> str | None:
    if status is None or not status.strip():
        return "status_missing"
    if status in _SUCCESS_STATUSES:
        return None
    if status == UNKNOWN_VALUE:
        return "status_unknown"
    if status in _FAILURE_STATUS_REASONS:
        return _FAILURE_STATUS_REASONS[status]
    if status in _KNOWN_NOT_COMPLETED_STATUSES:
        return "status_not_completed"
    return "status_unknown"


def _sorted_reasons(reasons: set[str]) -> tuple[str, ...]:
    return tuple(sorted(reasons))


def _scope(
    question_type: str | None,
    applicable_types: frozenset[str],
    general_reasons: set[str],
    type_reason: str | None,
    scope_reasons: set[str],
    shared_scope_reasons: set[str],
) -> ScopeEligibility:
    if type_reason is not None:
        # 题型无法判定时，仅保留适用于所有范围的共同元数据原因。
        reasons = general_reasons | {type_reason} | shared_scope_reasons
        return ScopeEligibility("ineligible", _sorted_reasons(reasons))
    if question_type not in applicable_types:
        return ScopeEligibility("not_applicable", ())
    reasons = general_reasons | scope_reasons
    if reasons:
        return ScopeEligibility("ineligible", _sorted_reasons(reasons))
    return ScopeEligibility("eligible", ())


def classify_observation(
    observation: NormalizedObservation,
) -> ObservationClassification:
    """分类一条观测；不做品牌匹配、去重、聚合或 IO。"""
    body = answer_body(observation.answer)
    general_reasons: set[str] = set()

    status_reason = _status_reason(observation.status)
    if status_reason is not None:
        general_reasons.add(status_reason)
    if not body:
        general_reasons.add("answer_empty")
    for value, reason in (
        (observation.observation_id, "observation_id_missing"),
        (observation.brand_id, "brand_id_missing"),
        (observation.question_id, "question_id_missing"),
        (observation.platform, "platform_missing"),
    ):
        if not _known_value(value):
            general_reasons.add(reason)

    if observation.question_type is None:
        type_reason = "question_type_missing"
    elif observation.question_type == UNKNOWN_VALUE:
        type_reason = "question_type_unknown"
    elif observation.question_type not in QUESTION_TYPES:
        type_reason = "question_type_invalid"
    else:
        type_reason = None

    baseline_reasons: set[str] = set()
    control_reasons: set[str] = set()
    exploration_reasons: set[str] = set()

    question_version_reason = _missing_or_unknown_reason(
        observation.question_version,
        "question_version_missing",
        "question_version_unknown",
    )
    if question_version_reason:
        baseline_reasons.add(question_version_reason)
        control_reasons.add(question_version_reason)
        exploration_reasons.add(question_version_reason)

    alias_reason = _missing_or_unknown_reason(
        observation.alias_version,
        "alias_version_missing",
        "alias_version_unknown",
    )
    if alias_reason:
        baseline_reasons.add(alias_reason)
        control_reasons.add(alias_reason)
        exploration_reasons.add(alias_reason)

    if not _known_value(observation.channel):
        baseline_reasons.add("channel_missing")
        control_reasons.add("channel_missing")
        exploration_reasons.add("channel_missing")

    fingerprint = observation.effective_config_fingerprint
    if fingerprint is None or not fingerprint.strip():
        config_reason = "config_fingerprint_missing"
    elif fingerprint == UNKNOWN_VALUE:
        config_reason = "config_fingerprint_unknown"
    elif not _CONFIG_FINGERPRINT_RE.fullmatch(fingerprint):
        config_reason = "config_fingerprint_invalid"
    else:
        config_reason = None
    if config_reason:
        baseline_reasons.add(config_reason)
        control_reasons.add(config_reason)
        exploration_reasons.add(config_reason)

    geo_reason = _missing_or_unknown_reason(
        observation.geo_core_version,
        "geo_core_version_missing",
        "geo_core_version_unknown",
    )
    if geo_reason:
        baseline_reasons.add(geo_reason)
        control_reasons.add(geo_reason)

    queue_id_missing = not _known_value(observation.exploration_queue_id)
    queue_version_reason = _missing_or_unknown_reason(
        observation.exploration_queue_version,
        "exploration_queue_version_missing",
        "exploration_queue_version_unknown",
    )
    if queue_id_missing:
        exploration_reasons.add("exploration_queue_missing")
    if queue_version_reason:
        exploration_reasons.add(queue_version_reason)

    shared_scope_reasons = baseline_reasons & control_reasons & exploration_reasons

    return ObservationClassification(
        answer_body=body,
        general_valid=not general_reasons,
        general_exclusion_reasons=_sorted_reasons(general_reasons),
        baseline_metric=_scope(
            observation.question_type,
            frozenset({UNPROMPTED_BASELINE, BRANDED_BASELINE}),
            general_reasons,
            type_reason,
            baseline_reasons,
            shared_scope_reasons,
        ),
        control_independent=_scope(
            observation.question_type,
            frozenset({BRANDED_CONTROL}),
            general_reasons,
            type_reason,
            control_reasons,
            shared_scope_reasons,
        ),
        exploration_independent=_scope(
            observation.question_type,
            frozenset({EXPLORATION}),
            general_reasons,
            type_reason,
            exploration_reasons,
            shared_scope_reasons,
        ),
    )


def _pair_id(member: PairMember) -> str | None:
    if not _known_value(member.pair_id):
        return None
    return member.pair_id


def _identity_sort_key(identity: MemberIdentity) -> tuple[str, ...]:
    return tuple("" if value is None else value for value in identity)


def validate_control_pairs(
    members: tuple[PairMember, ...] | list[PairMember],
) -> PairValidationResult:
    """校验完整题集成员清单中的控制配对，不读取实际观测采样。"""
    grouped: dict[str, list[PairMember]] = {}
    member_issue_data: dict[
        tuple[str | None, MemberIdentity, tuple[str, ...]],
        tuple[set[str], set[str], int],
    ] = {}
    invalid_pair_ids: set[str] = set()

    def add_member_issue(
        pair_id: str | None,
        identity: MemberIdentity,
        reason: str,
        related_pair_ids: set[str] | None = None,
        occurrences: int = 1,
    ) -> None:
        key = (pair_id, identity, tuple(sorted(related_pair_ids or set())))
        existing = member_issue_data.get(key)
        if existing is None:
            member_issue_data[key] = (
                {reason},
                set(related_pair_ids or set()),
                max(1, occurrences),
            )
        else:
            reasons, related, count = existing
            reasons.add(reason)
            member_issue_data[key] = (reasons, related, count + occurrences - 1)

    for member in members:
        pair_id = _pair_id(member)
        if member.question_type == BRANDED_CONTROL and pair_id is None:
            add_member_issue(None, member.identity, "pair_id_missing")
            for value, label in (
                (member.question_id, "pair_question_id"),
                (member.question_version, "pair_question_version"),
            ):
                reason = _missing_or_unknown_reason(
                    value, f"{label}_missing", f"{label}_unknown"
                )
                if reason:
                    add_member_issue(None, member.identity, reason)
            continue
        if pair_id is None:
            # 未提示基线可以没有 pair_id；其它无配对成员不属于本函数范围。
            continue
        grouped.setdefault(pair_id, []).append(member)
        for value, label in (
            (member.question_id, "pair_question_id"),
            (member.question_version, "pair_question_version"),
        ):
            reason = _missing_or_unknown_reason(
                value, f"{label}_missing", f"{label}_unknown"
            )
            if reason:
                invalid_pair_ids.add(pair_id)
                add_member_issue(pair_id, member.identity, reason)

    # 按完整输入集合检查成员重复和跨 pair_id 复用；pair_id 不属于成员身份。
    identity_pairs: dict[MemberIdentity, set[str]] = {}
    identity_occurrences: dict[tuple[str, MemberIdentity], int] = {}
    for pair_id, group in grouped.items():
        for member in group:
            identity_pairs.setdefault(member.identity, set()).add(pair_id)
            key = (pair_id, member.identity)
            identity_occurrences[key] = identity_occurrences.get(key, 0) + 1

    for (pair_id, identity), occurrences in identity_occurrences.items():
        if occurrences > 1:
            invalid_pair_ids.add(pair_id)
            add_member_issue(
                pair_id, identity, "pair_member_duplicate", occurrences=occurrences
            )

    for identity, pair_ids in identity_pairs.items():
        if len(pair_ids) > 1:
            invalid_pair_ids.update(pair_ids)
            for pair_id in pair_ids:
                add_member_issue(
                    pair_id, identity, "pair_member_reused", related_pair_ids=pair_ids
                )

    pair_issue_data: dict[str, tuple[set[str], set[MemberIdentity]]] = {}
    valid_pairs: list[ControlPair] = []

    def add_pair_issue(
        pair_id: str, members_for_issue: list[PairMember], reason: str
    ) -> None:
        reasons, identities = pair_issue_data.setdefault(pair_id, (set(), set()))
        reasons.add(reason)
        identities.update(member.identity for member in members_for_issue)

    for pair_id, group in grouped.items():
        # 完全重复记录单独报告，端点数量按身份去重，避免重复错误被混成多端点错误。
        distinct_by_identity: dict[MemberIdentity, PairMember] = {}
        for member in group:
            distinct_by_identity.setdefault(member.identity, member)
        distinct_members = list(distinct_by_identity.values())

        invalid_types = [
            m
            for m in distinct_members
            if m.question_type not in {UNPROMPTED_BASELINE, BRANDED_CONTROL}
        ]
        for member in invalid_types:
            add_pair_issue(pair_id, [member], "pair_question_type_invalid")

        baselines = [
            m for m in distinct_members if m.question_type == UNPROMPTED_BASELINE
        ]
        controls = [m for m in distinct_members if m.question_type == BRANDED_CONTROL]
        if len(baselines) > 1 or len(controls) > 1:
            add_pair_issue(pair_id, distinct_members, "pair_duplicate_endpoint")
        if not baselines or not controls:
            add_pair_issue(pair_id, distinct_members, "pair_endpoint_missing")

        brands = {m.brand_id for m in distinct_members if _known_value(m.brand_id)}
        if len(brands) != 1 or any(
            not _known_value(m.brand_id) for m in distinct_members
        ):
            add_pair_issue(pair_id, distinct_members, "pair_brand_mismatch")
        versions = {
            m.geo_core_version
            for m in distinct_members
            if _known_value(m.geo_core_version)
        }
        if len(versions) != 1 or any(
            not _known_value(m.geo_core_version) for m in distinct_members
        ):
            add_pair_issue(pair_id, distinct_members, "pair_geo_core_version_mismatch")

        if (
            pair_id not in invalid_pair_ids
            and pair_id not in pair_issue_data
            and len(baselines) == 1
            and len(controls) == 1
        ):
            valid_pairs.append(ControlPair(pair_id, baselines[0], controls[0]))

    pair_issues = tuple(
        PairIssue(
            pair_id=pair_id,
            reasons=tuple(sorted(reasons)),
            member_identities=tuple(sorted(identities, key=_identity_sort_key)),
        )
        for pair_id, (reasons, identities) in sorted(pair_issue_data.items())
    )
    member_issues = tuple(
        MemberIssue(
            pair_id=pair_id,
            member_identity=identity,
            reasons=tuple(sorted(reasons)),
            related_pair_ids=tuple(sorted(related)),
            occurrences=count,
        )
        for (pair_id, identity, _), (reasons, related, count) in sorted(
            member_issue_data.items(),
            key=lambda item: (
                item[0][0] or "",
                _identity_sort_key(item[0][1]),
                item[0][2],
            ),
        )
    )
    return PairValidationResult(
        valid_pairs=tuple(sorted(valid_pairs, key=lambda pair: pair.pair_id)),
        pair_issues=pair_issues,
        member_issues=member_issues,
    )
