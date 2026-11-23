"""Read-only projections from comparable baseline metrics to brand opportunities."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from datetime import datetime
from typing import Any

from core.discovery_brand_matching import BrandAliasSet, matches_brand_mention
from core.discovery_competitor_registry import DiscoveryCompetitorRegistry
from core.discovery_metric_aggregation import (
    DiscoveryQuery,
    RegisteredDiscoveryMetricsInputs,
)
from core.discovery_metrics import UNPROMPTED_BASELINE, classify_observation
from core.discovery_metrics_adapters import ObservationAdapterResult
from core.discovery_metrics_registry import DiscoveryMetricsRegistry
from core.discovery_metrics_service import DiscoveryMetricsServiceResult
from core.evaluator import answer_body
from workbench.store import fact_is_current

_EXCERPT_LIMIT = 280
_FACT_REVIEW_FINGERPRINT_ALGORITHM = "fact-review-v1"
_FACT_REVIEW_FINGERPRINT_FIELDS = (
    "fact_id",
    "brand_id",
    "subject",
    "claim",
    "status",
    "valid_until",
    "source_url",
    "source_note",
)


def fact_review_fingerprint(fact: dict[str, Any]) -> dict[str, str]:
    """Fingerprint the exact fact content used by a manual conflict review."""
    payload: dict[str, str | None] = {}
    for field in _FACT_REVIEW_FINGERPRINT_FIELDS:
        value = fact.get("id") if field == "fact_id" else fact.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"fact fingerprint field {field} must be text or null")
        payload[field] = unicodedata.normalize("NFC", value) if value is not None else None
    canonical = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {
        "fact_id": payload["fact_id"] or "",
        "algorithm": _FACT_REVIEW_FINGERPRINT_ALGORITHM,
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value
        )
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _inside_query(item: ObservationAdapterResult, query: DiscoveryQuery) -> bool:
    observation = item.observation
    if query.platforms and observation.platform not in query.platforms:
        return False
    if query.start_at is None and query.end_at is None:
        return True
    collected = _timestamp(str(item.provenance.collected_at_raw or ""))
    # The metrics classifier excludes invalid dates when a time window is requested.
    if collected is None:
        return False
    if query.start_at and collected < query.start_at:
        return False
    return query.end_at is None or collected < query.end_at


def _source_identity(item: ObservationAdapterResult) -> tuple[str, str, str]:
    provenance = item.provenance
    return (
        provenance.source_kind,
        provenance.source or "unknown",
        item.observation.observation_id or "",
    )


def _source_conflicts(
    result: DiscoveryMetricsServiceResult,
) -> set[tuple[str, str, str]]:
    signatures: dict[tuple[str, str, str], set[tuple[object, ...]]] = defaultdict(set)
    for item in result.adapted_observations:
        identity = _source_identity(item)
        signatures[identity].add(
            (item.observation, item.issues, item.provenance.collected_at_raw)
        )
    return {identity for identity, values in signatures.items() if len(values) > 1}


def _scope_matches(
    item: ObservationAdapterResult,
    *,
    brand_id: str,
    queue_version: str,
    question_id: str,
    question_version: str,
    question_type: str,
    platform: str,
    channel: str,
    config_fingerprint: str,
    alias_version: str,
    query: DiscoveryQuery,
) -> bool:
    observation = item.observation
    return (
        observation.brand_id == brand_id
        and observation.geo_core_version == queue_version
        and observation.question_id == question_id
        and observation.question_version == question_version
        and observation.question_type == question_type == UNPROMPTED_BASELINE
        and observation.platform == platform
        and (observation.channel or "unknown") == channel
        and (observation.effective_config_fingerprint or "unknown")
        == config_fingerprint
        and (observation.alias_version or "unknown") == alias_version
        and item.provenance.is_mock is not True
        and _inside_query(item, query)
    )


def _member_for(inputs, cohort, question_id, question_version):
    return next(
        (
            member
            for question_set in inputs.fixed_question_sets
            if question_set.brand_id == cohort.brand_id
            and question_set.version == cohort.queue_version
            for member in question_set.members
            if member.question_id == question_id
            and member.question_version == question_version
            and member.question_type == UNPROMPTED_BASELINE
            and all(platform in member.applicable_platforms for platform in cohort.platforms)
        ),
        None,
    )


def _opportunity_id(parts: tuple[str, ...]) -> str:
    digest = hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"absence_{digest}"


def _accuracy_opportunity_id(kind: str, *parts: str) -> str:
    digest = hashlib.sha256("\0".join((kind, *parts)).encode("utf-8")).hexdigest()[:24]
    return f"{kind}_{digest}"


def _last_review(record: dict[str, Any]) -> dict[str, Any] | None:
    history = record.get("review_history")
    if not isinstance(history, list) or not history or not isinstance(history[-1], dict):
        return None
    return history[-1]


def _conflict_candidates(
    observations: list[dict[str, Any]], diagnoses: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], str | None, str | None, bool]]:
    candidates: dict[tuple[str, str | None, str | None], tuple[dict[str, Any], str | None, str | None, bool]] = {}
    for observation in observations:
        observation_id = observation.get("id")
        if not isinstance(observation_id, str) or observation.get("is_mock"):
            continue
        conflicts = observation.get("fact_conflicts")
        if not isinstance(conflicts, list):
            continue
        for conflict in conflicts:
            if not isinstance(conflict, dict):
                continue
            fact_id = conflict.get("fact_id")
            claim = conflict.get("claim")
            fact_id = fact_id if isinstance(fact_id, str) and fact_id else None
            claim = claim if isinstance(claim, str) and claim else None
            key = (observation_id, fact_id, claim)
            candidates[key] = (observation, fact_id, claim, True)

    observations_by_id = {
        item.get("id"): item
        for item in observations
        if isinstance(item.get("id"), str) and not item.get("is_mock")
    }
    for diagnosis in diagnoses:
        if diagnosis.get("kind") != "fact_conflict" or diagnosis.get("status") == "superseded":
            continue
        observation = observations_by_id.get(diagnosis.get("observation_id"))
        if observation is None:
            continue
        proof = diagnosis.get("evidence")
        if not isinstance(proof, list):
            continue
        for item in proof:
            if not isinstance(item, dict) or item.get("type") != "verified_fact":
                continue
            fact_id = item.get("fact_id")
            claim = item.get("reported_claim")
            fact_id = fact_id if isinstance(fact_id, str) and fact_id else None
            claim = claim if isinstance(claim, str) and claim else None
            key = (observation["id"], fact_id, claim)
            candidates.setdefault(key, (observation, fact_id, claim, False))
    return list(candidates.values())


def build_brand_accuracy_opportunities(
    *,
    brand_id: str,
    observations: list[dict[str, Any]],
    diagnoses: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    evidence_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project manually reviewed fact and source evidence without writes or I/O."""
    brand_observations = {
        item["id"]: item
        for item in observations
        if item.get("brand_id") == brand_id
        and isinstance(item.get("id"), str)
        and not item.get("is_mock")
    }
    brand_facts = {
        item["id"]: item
        for item in facts
        if item.get("brand_id") == brand_id and isinstance(item.get("id"), str)
    }
    opportunities: list[dict[str, Any]] = []

    for observation, fact_id, claim, has_manual_marker in _conflict_candidates(
        list(brand_observations.values()),
        [item for item in diagnoses if item.get("brand_id") == brand_id],
    ):
        observation_id = observation["id"]
        answer = observation.get("answer")
        fact = brand_facts.get(fact_id) if fact_id else None
        latest_review = _last_review(observation)
        reviewed_conflicts = latest_review.get("fact_conflicts") if latest_review else None
        reviewed_fingerprints = latest_review.get("fact_fingerprints") if latest_review else None
        manually_reviewed = bool(
            has_manual_marker
            and isinstance(reviewed_conflicts, list)
            and any(
                isinstance(item, dict)
                and item.get("fact_id") == fact_id
                and item.get("claim") == claim
                for item in reviewed_conflicts
            )
        )
        claim_in_answer = bool(
            isinstance(answer, str) and isinstance(claim, str) and claim in answer
        )
        current_fact = bool(fact and fact_is_current(fact))
        missing = []
        if observation.get("status") not in {"completed", "success"}:
            missing.append("observation_not_successful")
        if not isinstance(answer, str) or not answer:
            missing.append("original_answer_missing")
        if not fact:
            missing.append("fact_record_missing")
        elif not current_fact:
            missing.append("fact_not_current_or_unverified")
        if not fact or not (fact.get("source_url") or fact.get("source_note")):
            missing.append("fact_proof_missing")
        if not claim:
            missing.append("conflict_claim_missing")
        elif not claim_in_answer:
            missing.append("conflict_claim_not_in_original_answer")
        if not manually_reviewed:
            missing.append("manual_review_not_current")
        fingerprint = None
        if fact is None:
            missing.append("fact_fingerprint_unavailable")
        elif not isinstance(reviewed_fingerprints, list):
            missing.append("fact_fingerprint_missing")
        else:
            matching_fingerprints = [
                item
                for item in reviewed_fingerprints
                if isinstance(item, dict) and item.get("fact_id") == fact_id
            ]
            if len(matching_fingerprints) != 1:
                missing.append("fact_fingerprint_missing_or_ambiguous")
            else:
                recorded_fingerprint = matching_fingerprints[0]
                if recorded_fingerprint.get("algorithm") != _FACT_REVIEW_FINGERPRINT_ALGORITHM:
                    missing.append("fact_fingerprint_algorithm_unknown")
                else:
                    recorded_digest = recorded_fingerprint.get("sha256")
                    if (
                        not isinstance(recorded_digest, str)
                        or len(recorded_digest) != 64
                        or any(char not in "0123456789abcdef" for char in recorded_digest)
                    ):
                        missing.append("fact_fingerprint_invalid")
                    else:
                        try:
                            fingerprint = fact_review_fingerprint(fact)
                        except ValueError:
                            missing.append("fact_fingerprint_unreadable")
                        else:
                            if fingerprint["sha256"] != recorded_digest:
                                missing.append("fact_fingerprint_mismatch")
        verified = not missing
        opportunities.append(
            {
                "id": _accuracy_opportunity_id(
                    "fact_conflict", brand_id, observation_id, fact_id or "unknown", claim or "unknown"
                ),
                "type": "fact_conflict",
                "brand_id": brand_id,
                "title": "回答与已核实事实存在冲突" if verified else "事实冲突标记待复核",
                "status": "verified_conflict" if verified else "needs_review",
                "evidence_level": "verified" if verified else "insufficient",
                "scope": {
                    "observation_id": observation_id,
                    "collected_at": observation.get("collected_at"),
                    "question_id": observation.get("question_id"),
                    "platform": observation.get("platform"),
                    "channel": observation.get("channel"),
                },
                "evidence": {
                    "fact_id": fact_id,
                    "claim": claim,
                    "claim_in_original_answer": claim_in_answer,
                    "fact_claim": fact.get("claim") if fact else None,
                    "fact_current": current_fact,
                    "fact_fingerprint_match": bool(
                        fingerprint
                        and isinstance(reviewed_fingerprints, list)
                        and any(
                            isinstance(item, dict)
                            and item.get("fact_id") == fact_id
                            and item.get("algorithm") == _FACT_REVIEW_FINGERPRINT_ALGORITHM
                            and item.get("sha256") == fingerprint["sha256"]
                            for item in reviewed_fingerprints
                        )
                    ),
                    "fact_source_url": fact.get("source_url") if fact else None,
                    "fact_source_note": fact.get("source_note") if fact else None,
                    "reviewed_at": latest_review.get("reviewed_at") if latest_review else None,
                    "observation_id": observation_id,
                    "missing_evidence": missing,
                },
                "recommended_action": "人工复核原始回答、事实有效期和证明材料；确认冲突后再决定是否更新公开资料。",
                "interpretation": "仅当人工标记、原文主张、当前同品牌事实和凭证均可追溯时才视为已核实冲突；该状态不代表优化后的回答或业务结果。",
            }
        )

    for evidence in evidence_records:
        if (
            evidence.get("brand_id") != brand_id
            or evidence.get("verification_status") not in {"invalid", "contradicted", "broken"}
            or evidence.get("is_mock")
            or not isinstance(evidence.get("id"), str)
        ):
            continue
        observation_id = evidence.get("observation_id")
        observation = brand_observations.get(observation_id)
        if observation is None:
            continue
        latest_review = _last_review(evidence)
        manually_reviewed = bool(
            latest_review
            and latest_review.get("confirmation_method") == "manual"
            and latest_review.get("verification_status") == evidence.get("verification_status")
        )
        answer_quote = evidence.get("answer_quote")
        answer = observation.get("answer")
        claim_in_answer = bool(
            isinstance(answer_quote, str)
            and answer_quote
            and isinstance(answer, str)
            and answer_quote in answer
        )
        missing = []
        if not manually_reviewed:
            missing.append("manual_review_not_current")
        if not claim_in_answer:
            missing.append("answer_claim_unavailable")
        confirmed = manually_reviewed and claim_in_answer
        verification_status = evidence["verification_status"]
        opportunities.append(
            {
                "id": _accuracy_opportunity_id(
                    "source_verification_issue", brand_id, observation_id, evidence["id"]
                ),
                "type": "source_verification_issue",
                "brand_id": brand_id,
                "title": "来源核验异常" if confirmed else "来源异常信号待复核",
                "status": "confirmed_source_issue" if confirmed else "needs_review",
                "evidence_level": "verified" if confirmed else "insufficient",
                "scope": {
                    "observation_id": observation_id,
                    "collected_at": observation.get("collected_at"),
                    "question_id": observation.get("question_id"),
                    "platform": observation.get("platform"),
                    "channel": observation.get("channel"),
                },
                "evidence": {
                    "evidence_id": evidence.get("id"),
                    "verification_status": verification_status,
                    "url": evidence.get("url"),
                    "url_status": "present" if evidence.get("url") else "missing",
                    "answer_claim": answer_quote,
                    "claim_in_original_answer": claim_in_answer,
                    "source_quote": evidence.get("quote"),
                    "reviewed_at": latest_review.get("reviewed_at") if latest_review else None,
                    "observation_id": observation_id,
                    "missing_evidence": missing,
                },
                "recommended_action": "复核来源状态、原始主张及来源片段；来源异常本身不代表整条回答错误。",
                "interpretation": "该机会描述所关联来源的核验状态，不对回答整体准确性作结论。",
            }
        )
    return opportunities


def _matched_aliases(text: str, alias_set: BrandAliasSet) -> tuple[str, ...]:
    """Return exact alias evidence while delegating matching rules to the shared matcher."""
    return tuple(
        alias
        for alias in alias_set.aliases
        if matches_brand_mention(
            text,
            BrandAliasSet(alias_set.brand_id, alias_set.version, (alias,)),
            brand_id=alias_set.brand_id,
            alias_version=alias_set.version,
        )
    )


def _matched_alias_spans(
    text: str, alias_set: BrandAliasSet
) -> tuple[tuple[str, int, int], ...]:
    """Return match intervals using the shared matcher's exact boundary rules."""
    body = unicodedata.normalize("NFC", answer_body(text))
    spans: list[tuple[str, int, int]] = []
    for alias in alias_set.aliases:
        single_alias_set = BrandAliasSet(
            alias_set.brand_id, alias_set.version, (alias,)
        )
        if not matches_brand_mention(
            body,
            single_alias_set,
            brand_id=alias_set.brand_id,
            alias_version=alias_set.version,
        ):
            continue
        if any(char.isascii() and char.isalpha() for char in alias):
            prefix = r"(?<![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]", alias[0]) else ""
            suffix = r"(?![A-Za-z0-9_])" if re.search(r"[A-Za-z0-9_]", alias[-1]) else ""
            pattern = re.compile(prefix + re.escape(alias) + suffix, re.IGNORECASE)
            spans.extend((alias, match.start(), match.end()) for match in pattern.finditer(body))
        else:
            start = 0
            while (position := body.find(alias, start)) >= 0:
                spans.append((alias, position, position + len(alias)))
                start = position + 1
    return tuple(spans)


def _competitor_alias_set(
    relation, registry: DiscoveryMetricsRegistry
) -> tuple[BrandAliasSet | None, str | None]:
    payload = registry.release_snapshot(
        relation.brand_id, "alias", relation.alias_version
    )
    if payload is None:
        return None, "competitor_alias_version_unavailable"
    try:
        aliases = tuple(item["value"] for item in payload["aliases"])
        return (
            BrandAliasSet(relation.brand_id, relation.alias_version, aliases),
            None,
        )
    except (KeyError, TypeError, ValueError):
        return None, "competitor_alias_snapshot_invalid"


def _empty_competitor_analysis(
    status: str, reason: str | None = None
) -> dict[str, Any]:
    reasons = [reason] if reason else []
    return {
        "status": status,
        "reason_codes": reasons,
        "competitor_set_version": None,
        "competitors": [],
        "opportunities": [],
        "comparisons": [],
    }


def build_brand_competitor_opportunities(
    *,
    brand_id: str,
    metrics_response: dict[str, Any],
    inputs: RegisteredDiscoveryMetricsInputs | None,
    service_result: DiscoveryMetricsServiceResult | None,
    query: DiscoveryQuery | None,
    competitor_registry: DiscoveryCompetitorRegistry,
    metrics_registry: DiscoveryMetricsRegistry,
) -> dict[str, Any]:
    """Map approved competitor mentions and only complete same-answer comparisons."""
    competitor_set = competitor_registry.competitor_set(brand_id)
    if competitor_set is None:
        return _empty_competitor_analysis(
            "not_configured", "competitor_set_not_published"
        )
    response: dict[str, Any] = {
        "status": "configured_empty" if not competitor_set.competitors else "ready",
        "reason_codes": [],
        "competitor_set_version": competitor_set.version,
        "approval": {
            "approved_by": competitor_set.approved_by,
            "approved_at": competitor_set.approved_at,
            "reference": competitor_set.approval_reference,
        },
        "competitors": [],
        "opportunities": [],
        "comparisons": [],
    }
    if not competitor_set.competitors:
        return response
    if inputs is None or service_result is None or query is None:
        response["status"] = "insufficient_data"
        response["reason_codes"].append("fixed_question_metrics_unavailable")
        return response

    aliases_by_competitor: dict[str, BrandAliasSet] = {}
    competitor_status: dict[str, dict[str, Any]] = {}
    for relation in competitor_set.competitors:
        alias_set, error = _competitor_alias_set(relation, metrics_registry)
        if error:
            competitor_status[relation.brand_id] = {
                "brand_id": relation.brand_id,
                "alias_version": relation.alias_version,
                "status": "needs_review",
                "reason_codes": [error],
                "scopes": [],
            }
            response["reason_codes"].append(error)
        else:
            aliases_by_competitor[relation.brand_id] = alias_set
            competitor_status[relation.brand_id] = {
                "brand_id": relation.brand_id,
                "alias_version": relation.alias_version,
                "status": "ready",
                "reason_codes": [],
                "scopes": [],
            }

    conflicts = _source_conflicts(service_result)
    cohorts_by_id = {
        cohort.cohort_id: cohort for cohort in service_result.aggregation.cohorts
    }
    for cohort_payload in metrics_response.get("cohorts", []):
        if not isinstance(cohort_payload, dict):
            continue
        cohort = cohorts_by_id.get(cohort_payload.get("cohort_id"))
        if cohort is None or cohort.brand_id != brand_id:
            continue
        platform = cohort.platforms[0] if len(cohort.platforms) == 1 else None
        if platform is None:
            response["reason_codes"].append("multiple_platforms_in_cohort")
            continue
        metric = (
            cohort_payload.get("metrics", {})
            .get("unprompted_natural_discovery", {})
        )
        for breakdown in metric.get("by_question", []):
            question_id = breakdown.get("key")
            denominator = breakdown.get("denominator", 0)
            target_numerator = breakdown.get("numerator", 0)
            if (
                not isinstance(question_id, str)
                or isinstance(denominator, bool)
                or not isinstance(denominator, int)
                or isinstance(target_numerator, bool)
                or not isinstance(target_numerator, int)
            ):
                continue
            versions = {
                version
                for qid, version, question_type, _pair_id in cohort.member_questions
                if qid == question_id and question_type == UNPROMPTED_BASELINE
            }
            if len(versions) != 1:
                response["reason_codes"].append("question_version_ambiguous")
                continue
            question_version = next(iter(versions))
            member = _member_for(inputs, cohort, question_id, question_version)
            target_alias_set = inputs.aliases.get((brand_id, cohort.alias_version))
            if member is None or target_alias_set is None:
                response["reason_codes"].append("target_scope_or_alias_unavailable")
                continue

            eligible: dict[str, tuple[ObservationAdapterResult, str, tuple[str, ...]]] = {}
            seen_identities: dict[str, tuple[str, str, str]] = {}
            mapping_issues: set[str] = set()
            for item in service_result.adapted_observations:
                if not _scope_matches(
                    item,
                    brand_id=brand_id,
                    queue_version=cohort.queue_version,
                    question_id=question_id,
                    question_version=question_version,
                    question_type=member.question_type,
                    platform=platform,
                    channel=cohort.channel,
                    config_fingerprint=cohort.effective_config_fingerprint,
                    alias_version=cohort.alias_version,
                    query=query,
                ):
                    continue
                identity = _source_identity(item)
                if identity in conflicts:
                    mapping_issues.add("source_identity_conflict")
                    continue
                observation_id = item.observation.observation_id
                if not observation_id:
                    mapping_issues.add("observation_id_missing")
                    continue
                prior_identity = seen_identities.get(observation_id)
                if prior_identity is not None:
                    if prior_identity != identity:
                        mapping_issues.add("observation_id_conflict")
                    continue
                seen_identities[observation_id] = identity
                classification = classify_observation(item.observation)
                if (
                    not classification.general_valid
                    or classification.baseline_metric.status != "eligible"
                ):
                    continue
                target_aliases = _matched_aliases(
                    classification.answer_body, target_alias_set
                )
                eligible[observation_id] = (item, classification.answer_body, target_aliases)

            samples: list[tuple[str, ObservationAdapterResult, str, tuple[str, ...]]] = [
                (observation_id, *value)
                for observation_id, value in sorted(eligible.items())
            ]
            target_mentions = sum(bool(item[3]) for item in samples)
            if len(samples) != denominator:
                mapping_issues.add("valid_observation_count_mismatch")
            if target_mentions != target_numerator:
                mapping_issues.add("target_mention_count_mismatch")
            if mapping_issues:
                response["reason_codes"].extend(sorted(mapping_issues))

            aliases_by_observation: dict[str, dict[str, tuple[str, ...]]] = {}
            ambiguous_by_competitor: dict[str, set[str]] = {
                relation.brand_id: set() for relation in competitor_set.competitors
            }
            for observation_id, _item, body, target_aliases in samples:
                matched_by_brand = {brand_id: target_aliases}
                alias_sets_by_brand = {brand_id: target_alias_set}
                for relation in competitor_set.competitors:
                    alias_set = aliases_by_competitor.get(relation.brand_id)
                    if alias_set is None:
                        continue
                    matched_by_brand[relation.brand_id] = _matched_aliases(body, alias_set)
                    alias_sets_by_brand[relation.brand_id] = alias_set
                spans_by_brand = {
                    matched_brand: _matched_alias_spans(body, alias_set)
                    for matched_brand, alias_set in alias_sets_by_brand.items()
                }
                matched_brands = sorted(spans_by_brand)
                for index, first_brand in enumerate(matched_brands):
                    for second_brand in matched_brands[index + 1 :]:
                        overlaps = any(
                            first_start < second_end and second_start < first_end
                            for _first_alias, first_start, first_end in spans_by_brand[first_brand]
                            for _second_alias, second_start, second_end in spans_by_brand[second_brand]
                        )
                        if overlaps:
                            if first_brand != brand_id:
                                ambiguous_by_competitor[first_brand].add(observation_id)
                            if second_brand != brand_id:
                                ambiguous_by_competitor[second_brand].add(observation_id)
                aliases_by_observation[observation_id] = {
                    matched_brand: matched_aliases
                    for matched_brand, matched_aliases in matched_by_brand.items()
                }

            for relation in competitor_set.competitors:
                result = competitor_status[relation.brand_id]
                alias_set = aliases_by_competitor.get(relation.brand_id)
                if alias_set is None:
                    continue
                target_count = 0
                competitor_count = 0
                both_count = 0
                ambiguous_count = 0
                mention_records: list[dict[str, Any]] = []
                for observation_id, item, _body, target_aliases in samples:
                    competitor_aliases = aliases_by_observation[observation_id].get(
                        relation.brand_id, ()
                    )
                    if observation_id in ambiguous_by_competitor[relation.brand_id]:
                        ambiguous_count += 1
                        continue
                    target_mentioned = bool(target_aliases)
                    competitor_mentioned = bool(competitor_aliases)
                    target_count += int(target_mentioned)
                    competitor_count += int(competitor_mentioned)
                    both_count += int(target_mentioned and competitor_mentioned)
                    if competitor_mentioned:
                        mention_records.append(
                            {
                                "observation_id": observation_id,
                                "matched_aliases": list(competitor_aliases),
                                "collected_at": item.provenance.collected_at_raw,
                                "answer_excerpt": body[:_EXCERPT_LIMIT],
                            }
                        )

                complete = not mapping_issues and ambiguous_count == 0
                scope_result = {
                    "queue_id": cohort.queue_id,
                    "queue_version": cohort.queue_version,
                    "question_id": question_id,
                    "question_version": question_version,
                    "platform": platform,
                    "channel": cohort.channel,
                    "effective_config_fingerprint": cohort.effective_config_fingerprint,
                    "target_alias_version": cohort.alias_version,
                    "competitor_alias_version": relation.alias_version,
                    "observation_window": cohort.observation_window,
                    "status": "comparable" if complete and denominator else (
                        "needs_review" if ambiguous_count else "not_comparable"
                    ),
                    "mention_count": competitor_count,
                    "target_mention_count": target_count,
                    "denominator": denominator,
                    "ambiguous_observation_count": ambiguous_count,
                    "reason_codes": sorted(
                        mapping_issues
                        | ({"alias_identity_conflict"} if ambiguous_count else set())
                        | ({"zero_valid_observations"} if denominator == 0 else set())
                    ),
                    "mentions": mention_records[:20],
                }
                result["scopes"].append(scope_result)
                if ambiguous_count:
                    result["status"] = "needs_review"
                    result["reason_codes"] = sorted(
                        set(result["reason_codes"]) | {"alias_identity_conflict"}
                    )
                elif mapping_issues:
                    if result["status"] == "ready":
                        result["status"] = "not_comparable"
                    result["reason_codes"] = sorted(
                        set(result["reason_codes"]) | mapping_issues
                    )
                elif result["status"] == "ready" and denominator == 0:
                    result["status"] = "insufficient_data"
                    result["reason_codes"] = sorted(
                        set(result["reason_codes"]) | {"zero_valid_observations"}
                    )
                elif result["status"] == "ready":
                    result["status"] = "ready"

                if competitor_count:
                    response.setdefault("opportunities", []).append(
                        {
                            "type": "competitor_mention",
                            "brand_id": brand_id,
                            "competitor_brand_id": relation.brand_id,
                            "status": "verified_mention",
                            "evidence_level": "verified",
                            "scope": {
                                "competitor_set_version": competitor_set.version,
                                "queue_id": cohort.queue_id,
                                "queue_version": cohort.queue_version,
                                "question_id": question_id,
                                "question_version": question_version,
                                "platform": platform,
                                "channel": cohort.channel,
                                "effective_config_fingerprint": cohort.effective_config_fingerprint,
                                "target_alias_version": cohort.alias_version,
                                "competitor_alias_version": relation.alias_version,
                                "observation_window": cohort.observation_window,
                            },
                            "evidence": {
                                "mention_count": competitor_count,
                                "denominator": denominator,
                                "observation_ids": [
                                    item["observation_id"] for item in mention_records
                                ],
                                "mentions": mention_records[:20],
                                    "missing_evidence": sorted(
                                        mapping_issues
                                        | ({"alias_identity_conflict"} if ambiguous_count else set())
                                    ),
                            },
                            "interpretation": "该信号只表示获批竞品别名出现在这些有效回答中，不代表回答推荐该竞品。",
                        }
                    )

                if denominator > 0 and complete:
                    response["comparisons"].append(
                        {
                            "type": "relative_mention_difference",
                            "status": "comparable",
                            "evidence_level": "descriptive",
                            "brand_id": brand_id,
                            "competitor_brand_id": relation.brand_id,
                            "competitor_set_version": competitor_set.version,
                            "queue_id": cohort.queue_id,
                            "queue_version": cohort.queue_version,
                            "question_id": question_id,
                            "question_version": question_version,
                            "platform": platform,
                            "channel": cohort.channel,
                            "effective_config_fingerprint": cohort.effective_config_fingerprint,
                            "target_alias_version": cohort.alias_version,
                            "competitor_alias_version": relation.alias_version,
                            "target_mentions": target_count,
                            "competitor_mentions": competitor_count,
                            "both_mentioned": both_count,
                            "denominator": denominator,
                            "target_rate": target_count / denominator,
                            "competitor_rate": competitor_count / denominator,
                            "difference_percentage_points": (
                                competitor_count - target_count
                            )
                            * 100
                            / denominator,
                            "observation_ids": [item[0] for item in samples],
                            "interpretation": "该差异仅描述同一可比回答样本中的提及比例，不代表市场优势、客户偏好或业务效果。",
                        }
                    )
                elif denominator == 0:
                    result["status"] = "insufficient_data"
                    if "zero_valid_observations" not in result["reason_codes"]:
                        result["reason_codes"].append("zero_valid_observations")

    response["competitors"] = [
        competitor_status[relation.brand_id]
        for relation in competitor_set.competitors
    ]
    for status in response["competitors"]:
        if status["status"] == "ready" and not status["scopes"]:
            status["status"] = "not_comparable"
            status["reason_codes"] = ["no_comparable_cohort"]
    competitor_statuses = {item["status"] for item in response["competitors"]}
    if response["comparisons"]:
        if competitor_statuses & {"needs_review", "not_comparable"}:
            response["status"] = "partial"
    elif "needs_review" in competitor_statuses:
        response["status"] = "needs_review"
    elif "insufficient_data" in competitor_statuses:
        response["status"] = "insufficient_data"
    else:
        response["status"] = "not_comparable"
        if not response["reason_codes"]:
            response["reason_codes"].append("no_complete_comparable_cohort")
    response["reason_codes"] = sorted(set(response["reason_codes"]))
    return response


def _evidence_level(missing_count: int, complete: bool) -> str:
    if not complete or missing_count == 0:
        return "needs_review"
    if missing_count >= 2:
        return "repeated_signal"
    return "initial_signal"


def _priority(missing_count: int, denominator: int, evidence_level: str) -> tuple[str, str]:
    if evidence_level == "repeated_signal" and denominator and missing_count / denominator >= 0.5:
        return "high", "同一可比队列中至少两条已核验的不同缺席观测，且缺席数达到有效样本的一半或以上。"
    return "medium", "存在有效缺席观测；优先复核该需求场景及其证据，排序不代表预期收益。"


def build_brand_absence_opportunities(
    *,
    brand_id: str,
    metrics_response: dict[str, Any],
    inputs: RegisteredDiscoveryMetricsInputs | None,
    service_result: DiscoveryMetricsServiceResult | None,
    query: DiscoveryQuery | None,
) -> dict[str, Any]:
    """Build cohort-specific opportunities without I/O or persistent mutations."""
    status = metrics_response.get("status", "insufficient_data")
    data_quality = metrics_response.get("data_quality", {})
    response = {
        "schema_version": 1,
        "status": status,
        "data_quality": data_quality,
        "brand_id": brand_id,
        "query": metrics_response.get("query", {}),
        "opportunities": [],
    }
    if (
        status == "not_published"
        or inputs is None
        or service_result is None
        or query is None
    ):
        return response

    conflicts = _source_conflicts(service_result)
    cohorts_by_id = {
        cohort.cohort_id: cohort for cohort in service_result.aggregation.cohorts
    }
    for cohort_payload in metrics_response.get("cohorts", []):
        cohort = cohorts_by_id.get(cohort_payload.get("cohort_id"))
        if cohort is None or cohort.brand_id != brand_id:
            continue
        metric = cohort_payload.get("metrics", {}).get("unprompted_natural_discovery", {})
        breakdowns = metric.get("by_question", [])
        platform = cohort.platforms[0] if len(cohort.platforms) == 1 else None
        for breakdown in breakdowns:
            question_id = breakdown.get("key")
            denominator = breakdown.get("denominator", 0)
            numerator = breakdown.get("numerator", 0)
            if (
                not isinstance(question_id, str)
                or not isinstance(denominator, int)
                or not isinstance(numerator, int)
                or denominator <= 0
                or numerator >= denominator
                or platform is None
            ):
                continue
            cohort_versions = {
                version
                for qid, version, question_type, _pair_id in cohort.member_questions
                if qid == question_id and question_type == UNPROMPTED_BASELINE
            }
            question_version = next(iter(cohort_versions)) if len(cohort_versions) == 1 else None
            if question_version is None:
                continue
            member = _member_for(inputs, cohort, question_id, question_version)
            alias_set = inputs.aliases.get((brand_id, cohort.alias_version))
            if member is None or alias_set is None:
                continue

            eligible: dict[tuple[str, str, str], tuple[ObservationAdapterResult, bool]] = {}
            source_identity_conflict = False
            for item in service_result.adapted_observations:
                identity = _source_identity(item)
                if not _scope_matches(
                    item,
                    brand_id=brand_id,
                    queue_version=cohort.queue_version,
                    question_id=question_id,
                    question_version=question_version,
                    question_type=member.question_type,
                    platform=platform,
                    channel=cohort.channel,
                    config_fingerprint=cohort.effective_config_fingerprint,
                    alias_version=cohort.alias_version,
                    query=query,
                ):
                    continue
                if identity in conflicts:
                    source_identity_conflict = True
                    continue
                if not item.observation.observation_id:
                    source_identity_conflict = True
                    continue
                classification = classify_observation(item.observation)
                if not classification.general_valid or classification.baseline_metric.status != "eligible":
                    continue
                mentioned = matches_brand_mention(
                    classification.answer_body,
                    alias_set,
                    brand_id=brand_id,
                    alias_version=cohort.alias_version,
                )
                eligible[identity] = (item, mentioned)

            observed_mentions = sum(mentioned for _, mentioned in eligible.values())
            complete = (
                len(eligible) == denominator
                and observed_mentions == numerator
                and not source_identity_conflict
            )
            mapping_issues = []
            if len(eligible) != denominator:
                mapping_issues.append("valid_observation_count_mismatch")
            if observed_mentions != numerator:
                mapping_issues.append("brand_mention_count_mismatch")
            if source_identity_conflict:
                mapping_issues.append("source_identity_conflict")
            missing = [
                item
                for item, mentioned in eligible.values()
                if not mentioned
            ]
            metric_missing_count = denominator - numerator
            missing_count = len(missing)
            batches = {
                item.provenance.batch_id
                for item in missing
                if item.provenance.batch_id
            }
            evidence_level = _evidence_level(missing_count, complete)
            priority, priority_basis = _priority(
                missing_count, denominator, evidence_level
            )
            examples = []
            for item in sorted(
                missing,
                key=lambda candidate: (
                    str(candidate.provenance.collected_at_raw or ""),
                    candidate.observation.observation_id or "",
                ),
            )[:3]:
                body = classify_observation(item.observation).answer_body
                examples.append(
                    {
                        "observation_id": item.observation.observation_id,
                        "source_kind": item.provenance.source_kind,
                        "source": item.provenance.source,
                        "source_record_id": item.provenance.source_record_id,
                        "batch_id": item.provenance.batch_id,
                        "collected_at": item.provenance.collected_at_raw,
                        "answer_excerpt": body[:_EXCERPT_LIMIT],
                        "excerpt_truncated": len(body) > _EXCERPT_LIMIT,
                    }
                )

            question_metric = {
                **breakdown,
                "missed": missing_count,
                "metric_estimated_missed": metric_missing_count,
                "gap_rate": missing_count / denominator,
                "mapping_status": "complete" if complete else "incomplete",
                "mapping_issues": mapping_issues,
                "distinct_batch_count": len(batches),
                "exclusions": [
                    {"reason": reason, "count": count}
                    for reason, count in breakdown.get("exclusions", [])
                ],
            }
            response["opportunities"].append(
                {
                    "id": _opportunity_id(
                        (
                            brand_id,
                            cohort.queue_id,
                            cohort.queue_version,
                            question_id,
                            question_version,
                            platform,
                            cohort.channel,
                            cohort.effective_config_fingerprint,
                            cohort.alias_version,
                        )
                    ),
                    "type": "brand_absence",
                    "brand_id": brand_id,
                    "title": f"{member.scenario}：品牌在部分回答中未出现",
                    "scenario": member.scenario,
                    "scope": {
                        "queue_id": cohort.queue_id,
                        "queue_version": cohort.queue_version,
                        "question_id": question_id,
                        "question_version": question_version,
                        "platform": platform,
                        "channel": cohort.channel,
                        "effective_config_fingerprint": cohort.effective_config_fingerprint,
                        "alias_version": cohort.alias_version,
                        "observation_window": cohort_payload.get("observation_window"),
                    },
                    "evidence": {
                        **question_metric,
                        "complete": complete,
                        "observation_ids": [item.observation.observation_id for item in missing],
                        "examples": examples,
                    },
                    "evidence_level": evidence_level,
                    "priority": priority,
                    "priority_basis": priority_basis,
                    "recommended_action": "复核该需求场景下的原始回答，并与品牌已核实资料及现有页面对照；确认具体缺口后再决定是否创建优化任务。",
                    "acceptance": {
                        "method": "在公开资料更新并确认后，使用同一固定题集、问题版本、平台、通道、采集配置指纹和别名版本复测。",
                        "scope": {
                            "queue_id": cohort.queue_id,
                            "queue_version": cohort.queue_version,
                            "question_id": question_id,
                            "question_version": question_version,
                            "platform": platform,
                            "channel": cohort.channel,
                            "effective_config_fingerprint": cohort.effective_config_fingerprint,
                            "alias_version": cohort.alias_version,
                        },
                        "possible_results": ["improved", "unchanged", "regressed", "insufficient_evidence"],
                    },
                    "interpretation": "监测回答样本用于描述本队列中的品牌发现情况，不代表客户人数、推荐转化或行动的因果效果。",
                }
            )

    priority_order = {"high": 0, "medium": 1, "low": 2}
    response["opportunities"].sort(
        key=lambda item: (
            priority_order[item["priority"]],
            -item["evidence"]["missed"],
            -item["evidence"]["denominator"],
            item["scope"]["queue_version"],
            item["scope"]["platform"],
            item["scope"]["question_id"],
        )
    )
    return response
