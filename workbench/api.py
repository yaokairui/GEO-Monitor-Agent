"""Local-only HTTP boundary. Construction never starts a collector or worker."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from datetime import date, datetime
from typing import Annotated
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import WithJsonSchema
from starlette.requests import ClientDisconnect

from core.discovery_competitor_registry import (
    DiscoveryCompetitorRegistryError,
    load_discovery_competitor_registry,
)
from core.discovery_metric_aggregation import (
    DiscoveryQuery,
    discovery_metrics_inputs_from_registry,
)
from core.discovery_metrics_contract import (
    NOT_COMPARABLE_REASON_CODES,
    cohort_payload,
    discovery_response,
    empty_baseline_metrics,
    exploration_cohort_payload,
)
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)
from core.discovery_metrics_service import (
    SQLiteSourceBatch,
    aggregate_discovery_metrics_from_sources,
)
from core.evaluator import answer_body
from workbench import material_imports
from workbench.audience_intent_service import AudienceIntentService, RecordNotFound
from workbench.content_strategy import generate_strategy
from workbench.diagnostics import run_diagnostics
from workbench.discovery_opportunities import (
    build_brand_absence_opportunities,
    build_brand_accuracy_opportunities,
    build_brand_competitor_opportunities,
    fact_review_fingerprint,
)
from workbench.fact_sources import scan_fact_source_candidates
from workbench.models import (
    BRAND_ID_JSON_SCHEMA,
    CURSOR_JSON_SCHEMA,
    LIMIT_JSON_SCHEMA,
    AssetRequest,
    AudienceCreate,
    AudienceUpdate,
    BatchRequest,
    BrandId,
    ContentStrategyRequest,
    DiagnosisRequest,
    DiscoveryOpportunityTaskRequest,
    EvidenceReview,
    ExecutionRequest,
    FactCandidateAcceptRequest,
    FactCandidateScanRequest,
    FactRequest,
    ImportRequest,
    IntentCreate,
    IntentQuestionLinkCreate,
    IntentUpdate,
    MaterialAnalyzeRequest,
    MaterialLocalRequest,
    MaterialReviewRequest,
    MonitorRequest,
    ObservationReview,
    RetestRequest,
    RetryRequest,
    StrategyIdeaUpdateRequest,
    TaskPlanRequest,
    TaskRequest,
    TransitionRequest,
    WebsiteScanRequest,
    WebsiteTaskRequest,
)
from workbench.optimization_models import (
    IntentLinkRequest,
    OptimizationUnitCreate,
    OptimizationUnitUpdate,
    QuestionScopeReviewRequest,
    TaskAssociationRequest,
    UnitTransition,
)
from workbench.optimization_service import (
    OptimizationError,
    OptimizationService,
    UnitNotFound,
)
from workbench.store import BRANDS, ConflictError, dumps, fact_is_current, now
from workbench.website_seo import analyze_website

TRANSITIONS = {
    'pending_review': {'approved', 'deferred', 'rejected', 'blocked'},
    'approved': {'in_progress', 'deferred', 'blocked'},
    'in_progress': {'awaiting_acceptance', 'deferred', 'blocked'},
    'awaiting_acceptance': {'awaiting_retest', 'in_progress', 'blocked', 'deferred'},
    'awaiting_retest': {'closed', 'in_progress', 'blocked'},
    'deferred': {'pending_review'}, 'blocked': {'pending_review'},
    'rejected': set(), 'closed': set(),
}

DISCOVERY_OPPORTUNITY_ACTIONS = {
    'brand_absence': ('continue_observing', 'update_article', 'optimize_faq'),
    'fact_conflict': ('verify_credentials',),
    'source_verification_issue': ('supplement_sources',),
    'competitor_mention': ('continue_observing',),
}
CONTENT_ACTIONS = {'create_article', 'update_article', 'improve_product', 'optimize_faq'}
LOCAL_HOSTS = {'localhost', '127.0.0.1', '::1'}
IMPORTED_OBSERVATION_SOURCES = {
    "feishu_v1",
    "feishu_v2",
    "wecom",
    "geo_article_writer",
    "geo_writer_distribution",
    "local_content_archive",
}


def _discovery_time(value, name):
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a timezone-aware ISO 8601 timestamp")
    try:
        parsed = datetime.fromisoformat(
            value[:-1] + "+00:00" if value.endswith("Z") else value
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a timezone-aware ISO 8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware ISO 8601 timestamp")
    return parsed


def _discovery_data_quality(
    result,
    source_identity_counts,
    cohorts,
    adapter_diagnostics,
    in_scope_conflicts,
):
    reason_codes = {
        reason for reason, _ in result.aggregation.unassigned_exclusions
    }
    for cohort in cohorts:
        for metric in (
            cohort.combined_fixed_baseline,
            cohort.unprompted_natural_discovery,
            cohort.branded_baseline,
        ):
            reason_codes.update(reason for reason, _ in metric.exclusions)
        for stats in cohort.independent_by_type:
            reason_codes.update(reason for reason, _ in stats.exclusions)
        reason_codes.update(issue for issue, _ in cohort.adapter_diagnostics)
    reason_codes.update(source_identity_counts)
    reason_codes.update(item["issue"] for item in adapter_diagnostics)
    if in_scope_conflicts:
        reason_codes.add("imported_identity_conflict")
    if not reason_codes and not cohorts:
        reason_codes.add("no_observations_in_scope")
    if len(cohorts) > 1:
        reason_codes.add("multiple_cohorts")

    valid_cohort_count = sum(
        any(
            metric.denominator > 0
            for metric in (
                cohort.combined_fixed_baseline,
                cohort.unprompted_natural_discovery,
                cohort.branded_baseline,
            )
        )
        for cohort in cohorts
    )
    comparable = len(cohorts) == 1 and valid_cohort_count == 1
    return {
        "comparable": comparable,
        "reason_codes": sorted(reason_codes),
        "cohort_count": len(cohorts),
        "valid_cohort_count": valid_cohort_count,
    }


def _discovery_scope_contains(platform, collected_at, query):
    if query.platforms and platform and platform not in query.platforms:
        return False
    if query.start_at is None and query.end_at is None:
        return True
    try:
        parsed = _discovery_time(collected_at, "collected_at")
    except (TypeError, ValueError):
        return True
    if parsed is None:
        return True
    if query.start_at and parsed < query.start_at:
        return False
    return not (query.end_at and parsed >= query.end_at)


def _discovery_row_in_query(row, query):
    raw_record = row.get("raw_record")
    fields = raw_record.get("fields") if isinstance(raw_record, dict) else None
    if not isinstance(fields, dict):
        fields = {}
    platform = fields.get("platform") or fields.get("平台") or row.get("platform")
    collected_at = (
        fields.get("collected_at")
        or fields.get("monitor_time")
        or fields.get("监测时间")
        or row.get("collected_at")
    )
    return _discovery_scope_contains(platform, collected_at, query)


def _discovery_adapter_diagnostics(result, query):
    counts = Counter()
    conflict_keys = {
        (item.source, item.source_record_id) for item in result.identity_conflicts
    }
    in_scope_conflicts = set()
    for item in result.adapted_observations:
        if not _discovery_scope_contains(
            item.observation.platform, item.provenance.collected_at_raw, query
        ):
            continue
        counts.update((item.provenance.source_kind, issue) for issue in item.issues)
        identity = (
            item.provenance.source,
            item.provenance.source_record_id,
        )
        if identity in conflict_keys:
            in_scope_conflicts.add(identity)
    diagnostics = [
        {"source_kind": source_kind, "issue": issue, "count": count}
        for (source_kind, issue), count in sorted(counts.items())
    ]
    return diagnostics, in_scope_conflicts


def verified_facts(store, brand_id):
    return [f for f in store.list('facts', brand_id) if fact_is_current(f, date.today())]


def selected_facts(store, task):
    available = {f['id']: f for f in verified_facts(store, task['brand_id'])}
    selected = task.get('required_fact_ids', [])
    return [available[fid] for fid in selected if fid in available]


def fact_gate(store, task):
    if task['action_type'] not in CONTENT_ACTIONS:
        return 'clear'
    ids = task.get('required_fact_ids', [])
    return 'clear' if ids and len(selected_facts(store, task)) == len(ids) else 'blocked'


def create_app(store, runtime, strategy_analyzer=None, material_analyzer=None):
    app = FastAPI(title='GEO Monitor', docs_url='/api/docs', openapi_url='/api/openapi.json')
    app.state.store, app.state.runtime = store, runtime
    demo = bool(getattr(runtime, 'demo', False))

    @app.middleware('http')
    async def localhost_only(request: Request, call_next):
        try:
            host = urlparse('http://' + request.headers.get('host', '')).hostname
        except ValueError:
            return JSONResponse({'detail': '无效的本机 Host'}, status_code=403)
        origin = request.headers.get('origin')
        if host not in LOCAL_HOSTS:
            return JSONResponse({'detail': '工作台仅接受本机 Host'}, status_code=403)
        if origin:
            parsed = urlparse(origin)
            if parsed.scheme not in ('http', 'https') or parsed.hostname not in LOCAL_HOSTS or parsed.netloc != request.headers.get('host'):
                return JSONResponse({'detail': '不允许跨来源访问本地工作台'}, status_code=403)
        if request.url.path.startswith('/api/material-imports') and request.method == 'POST':
            chunks = []
            count = 0
            try:
                async for chunk in request.stream():
                    count += len(chunk)
                    if count > material_imports.MAX_REQUEST_BYTES:
                        return JSONResponse({'detail': '资料上传请求超过 36 MB 上限，请分批导入'}, status_code=413)
                    chunks.append(chunk)
            except (ClientDisconnect, OSError):
                return JSONResponse({'detail': '资料上传中断，请重试'}, status_code=400)
            request._body = b''.join(chunks)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def request_handler(request, exc):
        fields = '、'.join('.'.join(map(str, err['loc'])) for err in exc.errors())
        return JSONResponse({'detail': '请求字段无效或缺失：' + fields}, status_code=422)

    @app.exception_handler(ConflictError)
    async def conflict_handler(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def value_handler(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=422)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_handler(request, exc):
        return JSONResponse({'detail': '本地数据库暂不可用，请检查数据库路径、磁盘空间或写入锁'}, status_code=503)

    def require(table, record_id):
        obj = store.get(table, record_id)
        if not obj or ('is_mock' in obj and obj['is_mock'] != demo):
            raise HTTPException(404, '未找到记录')
        return obj

    def listing(table, brand_id=None, **filters):
        rows = store.list(table, brand_id, include_mock=demo, **filters)
        return [r for r in rows if 'is_mock' not in r or r['is_mock'] == demo]

    def valid_opportunity_snapshot(snapshot):
        if not isinstance(snapshot, dict) or snapshot.get('schema_version') != 1:
            return False
        digest = snapshot.get('snapshot_sha256')
        if not isinstance(digest, str) or len(digest) != 64:
            return False
        payload = {
            key: value for key, value in snapshot.items()
            if key not in {'source_key', 'snapshot_sha256'}
        }
        try:
            return _canonical_sha256(payload) == digest
        except (TypeError, ValueError):
            return False

    def opportunity_feedback(task, baseline, followup, execution_id):
        snapshot = task.get('discovery_opportunity')
        if not isinstance(snapshot, dict):
            return None

        reasons = set()
        mismatches = set()
        baseline_id = baseline.get('id')
        observations = snapshot.get('observation_scope')
        if not isinstance(observations, list):
            reasons.add('opportunity_observation_scope_missing')
            source_rows = []
        else:
            source_rows = [
                row for row in observations
                if isinstance(row, dict) and row.get('id') == baseline_id
            ]
        if not source_rows:
            referenced_ids = snapshot.get('observation_ids')
            if not isinstance(referenced_ids, list) or not referenced_ids:
                reasons.add('opportunity_observation_ids_missing')
            elif baseline_id not in referenced_ids:
                mismatches.add('baseline_not_in_opportunity_scope')
            else:
                reasons.add('baseline_opportunity_scope_entry_missing')
            source = None
        elif len(source_rows) != 1:
            reasons.add('opportunity_observation_identity_ambiguous')
            source = None
        else:
            source = source_rows[0]

        question_type = (source or baseline).get('question_type')
        fields = [
            'question_id', 'question_version', 'question_type', 'platform',
            'channel', 'alias_version', 'effective_config_fingerprint',
        ]
        if question_type in {
            'unprompted_baseline', 'branded_baseline', 'branded_control',
        }:
            fields.append('geo_core_version')
        elif question_type == 'exploration':
            fields.extend(('exploration_queue_id', 'exploration_queue_version'))
        else:
            reasons.add('question_type_unknown')

        scope = snapshot.get('scope')
        if not isinstance(scope, dict):
            reasons.add('opportunity_scope_missing')
            scope = {}
        if not snapshot.get('opportunity_id') or not snapshot.get('brand_id'):
            reasons.add('opportunity_identity_missing')

        compared_fields = []
        for field in fields:
            original = source.get(field) if source else None
            before = baseline.get(field)
            after = followup.get(field)
            expected = scope.get(field)
            if original in (None, '') or before in (None, '') or after in (None, ''):
                reasons.add(f'{field}_missing')
                continue
            if field == 'question_version':
                if any(
                    isinstance(value, bool) or not isinstance(value, (str, int))
                    for value in (original, before, after)
                ):
                    reasons.add('question_version_invalid')
                    continue
            elif any(
                not isinstance(value, str) or not value.strip()
                for value in (original, before, after)
            ):
                reasons.add(f'{field}_invalid')
                continue
            versions_match = (
                field == 'question_version'
                and not isinstance(original, bool)
                and not isinstance(before, bool)
                and not isinstance(after, bool)
                and str(original) == str(before) == str(after)
            )
            same_values = original == before == after or versions_match
            if not same_values:
                mismatches.add(f'{field}_mismatch')
            expected_matches = expected == before or (
                field == 'question_version'
                and expected not in (None, '')
                and before not in (None, '')
                and not isinstance(expected, bool)
                and not isinstance(before, bool)
                and str(expected) == str(before)
            )
            if expected not in (None, '') and not expected_matches:
                mismatches.add(f'{field}_opportunity_scope_mismatch')
            compared_fields.append(field)

        opportunity_type = snapshot.get('opportunity_type')
        opportunity_scope_fields = []
        if question_type in {
            'unprompted_baseline', 'branded_baseline', 'branded_control',
        }:
            opportunity_scope_fields.append(('queue_version', 'geo_core_version'))
        elif question_type == 'exploration':
            opportunity_scope_fields.extend((
                ('queue_id', 'exploration_queue_id'),
                ('queue_version', 'exploration_queue_version'),
            ))
        if opportunity_type == 'competitor_mention':
            opportunity_scope_fields.append(('target_alias_version', 'alias_version'))

        for scope_field, observation_field in opportunity_scope_fields:
            expected = scope.get(scope_field)
            original = source.get(observation_field) if source else None
            before = baseline.get(observation_field)
            after = followup.get(observation_field)
            if any(value in (None, '') for value in (expected, original, before, after)):
                reasons.add(f'opportunity_{scope_field}_missing')
            elif not (expected == original == before == after):
                mismatches.add(f'{observation_field}_opportunity_scope_mismatch')
            compared_fields.append(scope_field)

        snapshot_brand_id = snapshot.get('brand_id')
        if not snapshot_brand_id or not baseline.get('brand_id') or not followup.get('brand_id'):
            reasons.add('brand_id_missing')
        elif baseline.get('brand_id') != snapshot_brand_id:
            mismatches.add('brand_id_mismatch')
        if snapshot_brand_id and followup.get('brand_id') and followup.get('brand_id') != snapshot_brand_id:
            mismatches.add('brand_id_mismatch')

        if opportunity_type == 'competitor_mention':
            competitor_version = snapshot.get('competitor_set_version')
            if not competitor_version:
                reasons.add('competitor_set_version_missing')
            observed_versions = [
                baseline.get('competitor_set_version'),
                followup.get('competitor_set_version'),
            ]
            if any(not value for value in observed_versions):
                reasons.add('competitor_set_version_unverified')
            elif any(value != competitor_version for value in observed_versions):
                mismatches.add('competitor_set_version_mismatch')
            if not scope.get('competitor_alias_version'):
                reasons.add('competitor_alias_version_missing')
            elif not baseline.get('competitor_alias_version') or not followup.get('competitor_alias_version'):
                reasons.add('competitor_alias_version_unverified')
            elif (
                baseline.get('competitor_alias_version') != scope['competitor_alias_version']
                or followup.get('competitor_alias_version') != scope['competitor_alias_version']
            ):
                mismatches.add('competitor_alias_version_mismatch')

        if snapshot.get('schema_version') != 1:
            reasons.add('opportunity_snapshot_schema_unknown')
        elif not valid_opportunity_snapshot(snapshot):
            reasons.add('opportunity_snapshot_digest_invalid')
        if not answer_body(baseline.get('answer')) or not answer_body(followup.get('answer')):
            reasons.add('answer_body_empty')
        if mismatches:
            status = 'not_comparable'
            reason_codes = sorted(mismatches | reasons)
        elif reasons:
            status = 'insufficient_data'
            reason_codes = sorted(reasons)
        else:
            status = 'comparable'
            reason_codes = []

        reason_messages = {
            'baseline_not_in_opportunity_scope': '基线观测不属于原机会引用的来源范围',
            'baseline_opportunity_scope_entry_missing': '原机会快照缺少基线观测的范围记录',
            'opportunity_observation_scope_missing': '原机会快照缺少观测范围',
            'opportunity_observation_ids_missing': '原机会快照缺少来源观测 ID',
            'opportunity_observation_identity_ambiguous': '原机会快照中的基线观测身份不唯一',
            'opportunity_scope_missing': '原机会快照缺少比较范围',
            'opportunity_identity_missing': '原机会快照缺少稳定身份',
            'question_type_unknown': '题型未知，无法确定适用的题集版本',
            'competitor_set_version_missing': '原机会快照缺少竞品集合版本',
            'competitor_set_version_unverified': '观测未记录竞品集合版本，无法验证比较范围',
            'competitor_set_version_mismatch': '竞品集合版本与原机会快照不一致',
            'opportunity_snapshot_schema_unknown': '原机会快照版本未知',
            'opportunity_snapshot_digest_invalid': '原机会快照摘要校验失败',
            'answer_body_empty': '去除引用附录后回答正文为空',
        }
        feedback_reasons = []
        for code in reason_codes:
            field_name = code.removesuffix('_missing')
            message = reason_messages.get(code)
            if message is None and code.endswith('_opportunity_scope_mismatch'):
                message = f'原机会范围与基线不一致：{code.removesuffix("_opportunity_scope_mismatch")}'
            elif message is None and code.endswith('_missing'):
                message = f'缺少必要范围字段：{field_name}'
            elif message is None and code.endswith('_mismatch'):
                message = f'范围字段不一致：{code.removesuffix("_mismatch")}'
            elif message is None and code.endswith('_invalid'):
                message = f'范围字段格式无效：{code.removesuffix("_invalid")}'
            elif message is None:
                message = '比较范围无法确认'
            feedback_reasons.append({'code': code, 'message': message})

        return {
            'opportunity_id': snapshot.get('opportunity_id'),
            'execution_id': execution_id,
            'status': status,
            'reason_codes': reason_codes,
            'reasons': feedback_reasons,
            'compared_fields': compared_fields,
            'comparability_scope': 'single_observation_pair',
            'attribution': '指定条件下的单次观察比较，不能证明任务执行导致变化',
        }

    def task_opportunity_feedback(task, retests):
        snapshot = task.get('discovery_opportunity')
        if not isinstance(snapshot, dict):
            if not retests:
                return None
            results = [
                {
                    'retest_id': retest.get('id'),
                    'opportunity_id': None,
                    'status': 'insufficient_data',
                    'reason_codes': ['opportunity_snapshot_missing'],
                    'reasons': [{
                        'code': 'opportunity_snapshot_missing',
                        'message': '任务没有原始机会快照，不能推断机会来源',
                    }],
                    'comparability_scope': 'single_observation_pair',
                    'attribution': '没有原始机会快照，不能推断比较结果或行动效果',
                }
                for retest in retests
            ]
            return {
                'opportunity_id': None,
                'retest_count': len(results),
                'results': results,
            }
        results = []
        for retest in retests:
            result = retest.get('result')
            feedback = result.get('opportunity_feedback') if isinstance(result, dict) else None
            if not valid_opportunity_snapshot(snapshot):
                feedback = {
                    'opportunity_id': snapshot.get('opportunity_id'),
                    'status': 'insufficient_data',
                    'reason_codes': ['opportunity_snapshot_digest_invalid'],
                    'reasons': [{
                        'code': 'opportunity_snapshot_digest_invalid',
                        'message': '原机会快照摘要校验失败',
                    }],
                    'comparability_scope': 'single_observation_pair',
                    'attribution': '原机会快照完整性无法验证，不能推断比较结果',
                }
            elif not isinstance(feedback, dict):
                feedback = {
                    'opportunity_id': snapshot.get('opportunity_id'),
                    'status': 'insufficient_data',
                    'reason_codes': ['historical_feedback_not_recorded'],
                    'comparability_scope': 'single_observation_pair',
                    'attribution': '历史复测没有机会反馈快照，不能推断比较结果',
                }
            results.append({'retest_id': retest.get('id'), **feedback})
        return {
            'opportunity_id': snapshot.get('opportunity_id'),
            'retest_count': len(results),
            'results': results,
        }

    def task_result(task):
        return {**task, 'fact_gate': fact_gate(store, task)}

    def _registry_signature(brand_id, metrics_registry, competitor_registry, competitor_error):
        metrics_brand = next(
            (item for item in metrics_registry.brands if item.brand_id == brand_id),
            None,
        )
        if metrics_brand is None:
            raise HTTPException(422, 'unknown discovery metrics brand')
        metrics_identity = {
            'revision': metrics_registry.registry_revision,
            'brand': metrics_brand.to_dict(),
        }
        competitor_set = (
            competitor_registry.competitor_set(brand_id)
            if competitor_registry is not None
            else None
        )
        related_brands = {brand_id}
        if competitor_set:
            related_brands.update(
                relation.brand_id for relation in competitor_set.competitors
            )
        brands_by_id = {item.brand_id: item for item in metrics_registry.brands}
        release_digests = []
        active_pointers = []
        for related_brand_id in sorted(related_brands):
            related_brand = brands_by_id.get(related_brand_id)
            if related_brand is None:
                raise HTTPException(503, 'related discovery brand is unavailable')
            active_pointers.append(related_brand.to_dict())
            for release_type in ('geo_core', 'exploration_queue', 'alias'):
                for version in metrics_registry.release_versions(
                    related_brand_id, release_type
                ):
                    snapshot = metrics_registry.release_snapshot(
                        related_brand_id, release_type, version
                    )
                    if snapshot is None:
                        digest = None
                    else:
                        digest = _canonical_sha256(snapshot)
                    release_digests.append(
                        {
                            'brand_id': related_brand_id,
                            'release_type': release_type,
                            'version': version,
                            'normalized_snapshot_sha256': digest,
                        }
                    )
        competitor_releases = []
        if competitor_registry is not None:
            for related_brand_id in sorted(related_brands):
                for version in competitor_registry.versions(related_brand_id):
                    release = competitor_registry.competitor_set(
                        related_brand_id, version
                    )
                    if release is not None:
                        competitor_releases.append(
                            {
                                'brand_id': related_brand_id,
                                'version': version,
                                'snapshot_sha256': release.snapshot_sha256,
                            }
                        )
        manifest = {
            'discovery_metrics': metrics_identity,
            'related_active_pointers': active_pointers,
            'discovery_metric_releases': release_digests,
            'competitor_set': (
                {
                    'active_version': competitor_set.version,
                    'active_snapshot_sha256': competitor_set.snapshot_sha256,
                    'published_releases': competitor_releases,
                }
                if competitor_set
                else {
                    'published_releases': competitor_releases,
                    'unavailable': competitor_error,
                }
            ),
        }
        return {'manifest': manifest, 'sha256': _canonical_sha256(manifest)}

    def _load_discovery_registry_bundle(brand_id):
        try:
            metrics_registry = load_discovery_metrics_registry()
        except DiscoveryMetricsRegistryError as exc:
            raise HTTPException(
                status_code=503, detail='discovery registry is unavailable'
            ) from exc
        try:
            competitor_registry = load_discovery_competitor_registry()
            competitor_error = None
        except DiscoveryCompetitorRegistryError as exc:
            competitor_registry = None
            competitor_error = exc.code
        signature = _registry_signature(
            brand_id, metrics_registry, competitor_registry, competitor_error
        )
        return metrics_registry, competitor_registry, competitor_error, signature

    def _canonical_sha256(value):
        canonical = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(',', ':'),
            allow_nan=False,
        ).encode('utf-8')
        return hashlib.sha256(canonical).hexdigest()

    def _opportunity_projection_digest(
        opportunity, query_scope, published_scope, registry_identity
    ):
        projection = {
            'schema_version': 1,
            'opportunity': opportunity,
            'query': query_scope or {},
            'published_scope': published_scope or {},
            'registry_identity': registry_identity,
        }
        return 'sha256:' + _canonical_sha256(projection)

    def _add_competitor_opportunity_ids(brand_id, competitor_analysis):
        for opportunity in competitor_analysis.get('opportunities', []):
            scope = opportunity.get('scope') or {}
            stable_parts = (
                brand_id,
                opportunity.get('competitor_brand_id'),
                scope.get('competitor_set_version'),
                scope.get('queue_id'),
                scope.get('queue_version'),
                scope.get('question_id'),
                scope.get('question_version'),
                scope.get('platform'),
                scope.get('channel'),
                scope.get('effective_config_fingerprint'),
                scope.get('target_alias_version'),
                scope.get('competitor_alias_version'),
            )
            opportunity['id'] = 'competitor_' + hashlib.sha256(
                '\0'.join(str(part) for part in stable_parts).encode('utf-8')
            ).hexdigest()[:24]

    def _discovery_opportunity_payload(
        brand_id, metrics_response, context, observations, diagnoses, facts, evidence,
        *, competitor_registry=None, competitor_error=None,
    ):
        inputs, result, query, metrics_registry = (
            context if context is not None else (None, None, None, None)
        )
        payload = build_brand_absence_opportunities(
            brand_id=brand_id,
            metrics_response=metrics_response,
            inputs=inputs,
            service_result=result,
            query=query,
        )
        payload['opportunities'].extend(
            build_brand_accuracy_opportunities(
                brand_id=brand_id,
                observations=observations,
                diagnoses=diagnoses,
                facts=facts,
                evidence_records=evidence,
            )
        )
        if competitor_error is None and competitor_registry is None:
            try:
                competitor_registry = load_discovery_competitor_registry()
            except DiscoveryCompetitorRegistryError as exc:
                competitor_error = exc.code
        if competitor_error is not None:
            payload['competitor_analysis'] = {
                'status': 'unavailable',
                'reason_codes': [competitor_error],
                'competitor_set_version': None,
                'competitors': [],
                'opportunities': [],
                'comparisons': [],
            }
        else:
            if metrics_registry is None:
                raise RuntimeError('shared discovery registry context is unavailable')
            payload['competitor_analysis'] = build_brand_competitor_opportunities(
                brand_id=brand_id,
                metrics_response=metrics_response,
                inputs=inputs,
                service_result=result,
                query=query,
                competitor_registry=competitor_registry,
                metrics_registry=metrics_registry,
            )
            _add_competitor_opportunity_ids(
                brand_id, payload['competitor_analysis']
            )
            payload['opportunities'].extend(
                payload['competitor_analysis'].get('opportunities', [])
            )
        return payload

    def valid_content_brief(brief):
        required = ('angle', 'main_title', 'outline', 'information_gain',
                    'materials_to_collect', 'channels', 'acceptance', 'retest')
        return isinstance(brief, dict) and all(brief.get(key) for key in required)

    @app.get('/api/material-imports')
    def material_batches(brand_id: str | None = None):
        if brand_id:
            store.validate_brand(brand_id)
        with store.connect() as conn:
            sql = 'SELECT id,brand_id,source,status,created_at FROM material_imports'
            if brand_id:
                sql += ' WHERE brand_id=?'
            return [dict(row) for row in conn.execute(sql + ' ORDER BY created_at DESC,id DESC',
                                                     (brand_id,) if brand_id else ())]

    @app.get('/api/material-imports/model-config')
    def material_model_config():
        from workbench.material_analysis import configuration
        return configuration()

    @app.post('/api/material-imports/local')
    def material_local(payload: MaterialLocalRequest):
        if demo:
            raise ValueError('演示模式不允许导入真实品牌资料')
        return material_imports.import_local(store, payload.brand_id, [f.model_dump() for f in payload.files])

    @app.post('/api/material-imports/website')
    def material_website(payload: WebsiteScanRequest):
        if demo:
            raise ValueError('演示模式不允许读取真实官网资料')
        return material_imports.import_website(store, payload.brand_id, payload.url)

    @app.get('/api/material-imports/{batch_id}')
    def material_detail(batch_id: str):
        require('material_imports', batch_id)
        return material_imports.detail(store, batch_id)

    @app.post('/api/material-imports/{batch_id}/review')
    def material_review(batch_id: str, payload: MaterialReviewRequest):
        require('material_imports', batch_id)
        return material_imports.review(store, batch_id, payload.asset_ids, payload.fact_ids, payload.decision, payload.confirm_updates)

    @app.post('/api/material-imports/{batch_id}/analyze')
    def material_analyze(batch_id: str, payload: MaterialAnalyzeRequest):
        require('material_imports', batch_id)
        if demo:
            raise ValueError('演示模式不允许发送真实资料到模型')
        return material_imports.analyze_batch(store, batch_id, payload.confirm, payload.source_ids, analyzer=material_analyzer)

    @app.get('/api/website-seo/scans')
    def website_scans(brand_id: str | None = None):
        return listing('website_scans', brand_id)

    @app.post('/api/website-seo/scans')
    def create_website_scan(payload: WebsiteScanRequest):
        result = analyze_website(payload.url)
        return store.insert('website_scans', {**result, 'brand_id': payload.brand_id, 'created_at': now()})

    @app.get('/api/website-seo/scans/{scan_id}')
    def website_scan(scan_id: str):
        return require('website_scans', scan_id)

    @app.post('/api/website-seo/scans/{scan_id}/task')
    def website_scan_task(scan_id: str, payload: WebsiteTaskRequest):
        scan = require('website_scans', scan_id)
        findings = scan.get('findings') or []
        if payload.finding_index >= len(findings):
            raise ValueError('该扫描结果不存在，请刷新后重试')
        finding = findings[payload.finding_index]
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute(
                "SELECT * FROM tasks WHERE json_extract(extra,'$.website_scan_id')=? AND json_extract(extra,'$.finding_index')=? ORDER BY created_at LIMIT 1",
                (scan_id, payload.finding_index),
            ).fetchone()
            if existing:
                return task_result(store.decode(existing))
            task = store.insert('tasks', {
                'brand_id': scan['brand_id'], 'diagnosis_id': None,
                'title': finding['title'] + '：' + urlparse(finding.get('url') or scan['url']).path,
                'action_type': 'optimize_website', 'status': 'pending_review',
                'priority': finding.get('severity', 'medium'),
                'acceptance': finding.get('recommendation', '人工复核并完成官网优化建议'),
                'fact_gate': 'clear', 'created_at': now(), 'updated_at': now(),
                'extra': {'source': 'website_seo', 'website_scan_id': scan_id,
                          'finding_index': payload.finding_index, 'finding': finding,
                          'website_url': scan['url'], 'manual_review_required': True,
                          'auto_modify_website': False},
            }, conn)
            return task_result(task)

    @app.get('/api/health')
    def health():
        return runtime.health()

    @app.get('/api/brands')
    def brands():
        return BRANDS

    @app.get('/api/discovery/registry')
    def discovery_registry():
        try:
            return load_discovery_metrics_registry().to_dict()
        except DiscoveryMetricsRegistryError as exc:
            raise HTTPException(
                status_code=503, detail='discovery registry is unavailable'
            ) from exc

    @app.get('/api/discovery/windows')
    def discovery_windows(
        brand_id: str,
        limit: Annotated[int, Query(ge=1, le=50)] = 50,
    ):
        """List closed windows for comparison without exposing their observations."""
        if brand_id not in {brand['id'] for brand in BRANDS}:
            raise HTTPException(status_code=422, detail='a valid brand ID is required')

        from workbench.runtime import _discovery_coverage

        try:
            with store.read_connection() as conn:
                rows = conn.execute(
                    '''SELECT w.* FROM discovery_windows AS w
                       JOIN batches AS b ON b.id=w.batch_id
                       WHERE w.brand_id=? AND w.status='closed' AND b.is_mock=?
                       ORDER BY w.end_at DESC, w.start_at DESC, w.id DESC
                       LIMIT ?''',
                    (brand_id, int(demo), limit),
                ).fetchall()
                items = []
                for row in rows:
                    coverage = _discovery_coverage(conn, row)
                    items.append({
                        'id': row['id'],
                        'batch_id': row['batch_id'],
                        'brand_id': row['brand_id'],
                        'start_at': row['start_at'],
                        'end_at': row['end_at'],
                        'status': row['status'],
                        'plan_status': row['plan_status'],
                        'geo_core_version': row['geo_core_version'],
                        'member_set_digest': row['member_set_digest'],
                        'alias_version': row['alias_version'],
                        'sampling_rule_version': row['sampling_rule_version'],
                        'coverage': {
                            field: coverage.get(field)
                            for field in (
                                'expected_slots', 'scheduled_slots', 'successful_slots',
                                'failed_slots', 'missing_slots', 'duplicate_slots',
                                'unknown_slots', 'unscheduled_slots', 'incomplete_slots',
                                'coverage_ratio', 'coverage_complete',
                            )
                        },
                    })
                return {'brand_id': brand_id, 'items': items}
        except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=503, detail='discovery windows are unavailable'
            ) from exc

    @app.get('/api/discovery/windows/{window_id}/coverage')
    def discovery_window_coverage(window_id: str):
        from workbench.runtime import _discovery_coverage

        try:
            with store.read_connection() as conn:
                row = conn.execute(
                    '''SELECT w.* FROM discovery_windows AS w
                       JOIN batches AS b ON b.id=w.batch_id
                       WHERE w.id=? AND b.is_mock=?''',
                    (window_id, int(demo)),
                ).fetchone()
                if row is None:
                    raise HTTPException(status_code=404, detail='discovery window not found')
                return _discovery_coverage(conn, row)
        except HTTPException:
            raise
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise HTTPException(
                status_code=503, detail='discovery window coverage is unavailable'
            ) from exc

    @app.get('/api/discovery/windows/compare')
    def compare_discovery_windows(before_window_id: str, after_window_id: str):
        """Return a read-only, descriptive comparison of two frozen cohorts."""
        if (
            not before_window_id.strip()
            or not after_window_id.strip()
            or before_window_id == after_window_id
        ):
            raise HTTPException(status_code=422, detail='distinct window IDs are required')

        def not_comparable(*reasons):
            return {
                'status': 'not_comparable',
                'reason_codes': sorted(set(reasons)),
                'before_window_id': before_window_id,
                'after_window_id': after_window_id,
            }

        def comparison_status(status, *reasons):
            return {
                'status': status,
                'reason_codes': sorted(set(reasons)),
                'before_window_id': before_window_id,
                'after_window_id': after_window_id,
            }

        try:
            from core.discovery_brand_matching import BrandAliasSet
            from core.discovery_metric_aggregation import (
                DiscoveryQuery,
                FixedQuestionSet,
                aggregate_discovery_metrics,
                compare_discovery_aggregations,
            )
            from core.discovery_metrics import PairMember
            from core.discovery_metrics_adapters import adapt_sqlite_observation
            from workbench.runtime import (
                UNKNOWN_CONFIG_FINGERPRINT,
                _discovery_job_in_window_batch,
                _frozen_position_identity_valid,
                _frozen_release_identity_valid,
                _utc_datetime,
            )

            windows_data = []
            with store.read_connection() as conn:
                preliminary = []
                for window_id in (before_window_id, after_window_id):
                    row = conn.execute(
                        '''SELECT w.* FROM discovery_windows AS w
                           JOIN batches AS b ON b.id=w.batch_id
                           WHERE w.id=? AND b.is_mock=?''',
                        (window_id, int(demo)),
                    ).fetchone()
                    if row is None:
                        raise HTTPException(status_code=404, detail='discovery window not found')
                    preliminary.append(dict(row))
                if preliminary[0]['brand_id'] != preliminary[1]['brand_id']:
                    return not_comparable('brand_mismatch')
                try:
                    if _utc_datetime(preliminary[0]['end_at'], 'before.end_at') > _utc_datetime(
                        preliminary[1]['start_at'], 'after.start_at'
                    ):
                        raise HTTPException(
                            status_code=422,
                            detail='windows must be non-overlapping and ordered',
                        )
                except (KeyError, TypeError, ValueError):
                    return not_comparable('window_bounds_invalid')
                for window_id in (before_window_id, after_window_id):
                    raw_window = conn.execute(
                        '''SELECT w.* FROM discovery_windows AS w
                           JOIN batches AS b ON b.id=w.batch_id
                           WHERE w.id=? AND b.is_mock=?''',
                        (window_id, int(demo)),
                    ).fetchone()
                    if raw_window is None:
                        raise HTTPException(status_code=404, detail='discovery window not found')
                    window = dict(raw_window)
                    if window['status'] != 'closed' or not window.get('closed_at'):
                        return comparison_status('insufficient_data', 'window_not_closed')
                    if not all(
                        window.get(field)
                        for field in ('geo_core_version', 'member_set_digest', 'alias_version')
                    ):
                        return comparison_status('not_published', 'frozen_release_missing')
                    if window.get('plan_status') != 'available':
                        return comparison_status('not_published', 'frozen_release_unavailable')
                    if raw_window['coverage_snapshot'] is None or not window.get('coverage_digest'):
                        return comparison_status('insufficient_data', 'coverage_snapshot_missing')
                    try:
                        plan = raw_window['plan_snapshot']
                        if isinstance(plan, str):
                            plan = json.loads(plan)
                        snapshot = raw_window['coverage_snapshot']
                        if isinstance(snapshot, str):
                            snapshot = json.loads(snapshot)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        return not_comparable('frozen_snapshot_invalid')
                    try:
                        if (
                            not isinstance(plan, dict)
                            or not isinstance(snapshot, dict)
                            or not isinstance(plan.get('geo_core_snapshot'), dict)
                            or not isinstance(plan.get('alias_snapshot'), dict)
                        ):
                            return not_comparable('frozen_snapshot_invalid')
                        stored_digest = hashlib.sha256(
                            json.dumps(
                                snapshot,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(',', ':'),
                                default=str,
                            ).encode('utf-8')
                        ).hexdigest()
                        slots = conn.execute(
                            'SELECT * FROM discovery_slots WHERE window_id=? ORDER BY slot_key',
                            (window_id,),
                        ).fetchall()
                        frozen_slots = snapshot.get('slots')
                        failed_counts = (
                            'failed_slots',
                            'missing_slots',
                            'duplicate_slots',
                            'unknown_slots',
                            'unscheduled_slots',
                            'incomplete_slots',
                        )
                        if stored_digest != window['coverage_digest']:
                            return not_comparable('coverage_digest_mismatch')
                        if (
                            snapshot.get('window_id') != window_id
                            or snapshot.get('brand_id') != window['brand_id']
                            or snapshot.get('batch_id') != window['batch_id']
                            or snapshot.get('status') != 'closed'
                            or snapshot.get('plan_status') != 'available'
                            or snapshot.get('sampling_rule_version') != window['sampling_rule_version']
                        ):
                            return not_comparable('frozen_snapshot_or_coverage_mismatch')
                        if (
                            snapshot.get('coverage_complete') is not True
                            or snapshot.get('expected_slots') != len(slots)
                            or not slots
                            or snapshot.get('scheduled_slots') != len(slots)
                            or snapshot.get('successful_slots') != len(slots)
                            or any(snapshot.get(key) != 0 for key in failed_counts)
                        ):
                            return comparison_status('insufficient_data', 'coverage_incomplete')
                        if (
                            not isinstance(frozen_slots, list)
                            or len(frozen_slots) != len(slots)
                        ):
                            return not_comparable('frozen_slot_snapshot_mismatch')
                        if not _frozen_release_identity_valid(window, plan):
                            return not_comparable('frozen_release_identity_mismatch')
                        if not _frozen_position_identity_valid(window, plan, slots):
                            return not_comparable('frozen_position_identity_mismatch')
                        frozen_by_id = {
                            item.get('slot_id'): item
                            for item in frozen_slots
                            if isinstance(item, dict)
                        }
                        if len(frozen_by_id) != len(slots) or any(
                            slot['id'] not in frozen_by_id
                            or frozen_by_id[slot['id']].get('status') != 'successful'
                            or not isinstance(frozen_by_id[slot['id']].get('observation_id'), str)
                            or not frozen_by_id[slot['id']]['observation_id']
                            or not isinstance(frozen_by_id[slot['id']].get('lineage'), dict)
                            or frozen_by_id[slot['id']].get('question_id') != slot['question_id']
                            or str(frozen_by_id[slot['id']].get('question_version'))
                            != str(slot['question_version'])
                            or frozen_by_id[slot['id']].get('question_type') != slot['question_type']
                            or frozen_by_id[slot['id']].get('platform') != slot['platform']
                            or frozen_by_id[slot['id']].get('sample_ordinal') != slot['sample_ordinal']
                            for slot in slots
                        ):
                            return not_comparable('frozen_slot_snapshot_mismatch')
                        start_at = _utc_datetime(window['start_at'], 'start_at')
                        end_at = _utc_datetime(window['end_at'], 'end_at')
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        return not_comparable('frozen_snapshot_invalid')

                    window['plan_snapshot'] = plan
                    window['coverage_snapshot'] = snapshot

                    members_payload = plan['geo_core_snapshot']['members']
                    try:
                        members = tuple(
                            PairMember(
                                brand_id=window['brand_id'],
                                geo_core_version=window['geo_core_version'],
                                question_id=item['question_id'],
                                question_version=str(item['question_version']),
                                question_type=item['question_type'],
                                scenario=item['scenario'],
                                applicable_platforms=tuple(item['applicable_platforms']),
                                pair_id=item.get('pair_id'),
                            )
                            for item in members_payload
                        )
                        fixed_set = FixedQuestionSet(
                            brand_id=window['brand_id'],
                            version=window['geo_core_version'],
                            members=members,
                        )
                        alias_set = BrandAliasSet(
                            brand_id=window['brand_id'],
                            version=window['alias_version'],
                            aliases=tuple(
                                item['value'] for item in plan['alias_snapshot']['aliases']
                            ),
                        )
                    except (KeyError, TypeError, ValueError):
                        return not_comparable('frozen_release_unavailable')

                    adapted = []
                    position_identity = {}
                    for slot in slots:
                        frozen_slot = frozen_by_id[slot['id']]
                        frozen_observation_id = frozen_slot['observation_id']
                        frozen_lineage = frozen_slot['lineage']
                        if frozen_lineage.get('observation_id') != frozen_observation_id:
                            return not_comparable('frozen_slot_lineage_mismatch')
                        attempts = (frozen_lineage,)
                        successes = []
                        for attempt in attempts:
                            if (
                                attempt['observation_id']
                                and attempt['linked_observation_id']
                                and attempt['observation_id'] != attempt['linked_observation_id']
                            ):
                                return not_comparable('observation_lineage_conflict')
                            observation_id = attempt['observation_id'] or attempt['linked_observation_id']
                            if not observation_id:
                                continue
                            obs_row = conn.execute(
                                'SELECT * FROM observations WHERE id=?', (observation_id,)
                            ).fetchone()
                            if obs_row is None:
                                continue
                            observation = store.decode(obs_row)
                            frozen_answer_digest = frozen_slot.get('answer_sha256')
                            answer = observation.get('answer')
                            if (
                                not isinstance(frozen_answer_digest, str)
                                or not isinstance(answer, str)
                                or hashlib.sha256(answer.encode('utf-8')).hexdigest()
                                != frozen_answer_digest
                            ):
                                return not_comparable('frozen_answer_changed_or_unavailable')
                            if observation.get('status') not in {'completed', 'success'}:
                                continue
                            if attempt['status'] not in {'successful', 'completed', 'success'}:
                                continue
                            if (
                                not attempt.get('job_id')
                                or not attempt.get('linked_job_id')
                                or attempt.get('job_id') != attempt.get('linked_job_id')
                                or attempt['linked_job_status'] not in {'completed', 'success'}
                            ):
                                return not_comparable('successful_lineage_invalid')
                            linked_job = conn.execute(
                                '''SELECT id,batch_id,brand_id,question_id,question_version,
                                          platform,channel,status,observation_id
                                   FROM jobs WHERE id=?''',
                                (attempt['job_id'],),
                            ).fetchone()
                            if linked_job is None:
                                return not_comparable('successful_lineage_invalid')
                            linked_attempt = conn.execute(
                                '''SELECT id,slot_id,job_id,observation_id,status,
                                          actual_question_id,actual_question_version,
                                          actual_platform,actual_channel,
                                          actual_config_fingerprint,actual_alias_version,
                                          actual_release_version
                                   FROM discovery_slot_attempts WHERE id=?''',
                                (attempt.get('attempt_id'),),
                            ).fetchone()
                            if linked_attempt is None:
                                return not_comparable('successful_lineage_invalid')
                            if not _discovery_job_in_window_batch(
                                conn,
                                attempt['job_id'],
                                window['batch_id'],
                                slot['id'],
                                window['id'],
                            ):
                                return not_comparable('successful_lineage_invalid')
                            if (
                                linked_job['id'] != attempt['linked_job_id']
                                or linked_job['batch_id'] != attempt['linked_batch_id']
                                or linked_job['brand_id'] != attempt['linked_brand_id']
                                or linked_job['question_id'] != attempt['linked_question_id']
                                or str(linked_job['question_version'])
                                != str(attempt['linked_question_version'])
                                or linked_job['platform'] != attempt['linked_platform']
                                or linked_job['channel'] != attempt['linked_channel']
                                or linked_job['observation_id']
                                != attempt.get('linked_observation_id')
                                or linked_job['status'] not in {'completed', 'success'}
                                or linked_attempt['id'] != attempt['attempt_id']
                                or linked_attempt['slot_id'] != slot['id']
                                or linked_attempt['job_id'] != attempt['job_id']
                                or linked_attempt['observation_id']
                                != attempt.get('attempt_observation_id')
                                or linked_attempt['status'] != attempt['status']
                                or linked_attempt['status'] not in {'successful', 'completed', 'success'}
                                or linked_attempt['actual_question_id'] != attempt['actual_question_id']
                                or str(linked_attempt['actual_question_version'])
                                != str(attempt['actual_question_version'])
                                or linked_attempt['actual_platform'] != attempt['actual_platform']
                                or linked_attempt['actual_channel'] != attempt['actual_channel']
                                or linked_attempt['actual_config_fingerprint']
                                != attempt['actual_config_fingerprint']
                                or linked_attempt['actual_alias_version']
                                != attempt['actual_alias_version']
                                or linked_attempt['actual_release_version']
                                != attempt['actual_release_version']
                            ):
                                return not_comparable('observation_lineage_or_scope_mismatch')
                            if not answer_body(answer):
                                return not_comparable('successful_answer_body_empty')
                            if (
                                attempt['linked_batch_id'] != linked_job['batch_id']
                                or attempt['linked_brand_id'] != window['brand_id']
                                or attempt['linked_question_id'] != slot['question_id']
                                or str(attempt['linked_question_version']) != str(slot['question_version'])
                                or attempt['linked_platform'] != slot['platform']
                                or attempt['actual_question_id'] != slot['question_id']
                                or str(attempt['actual_question_version']) != str(slot['question_version'])
                                or attempt['actual_platform'] != slot['platform']
                                or attempt['actual_channel'] != slot['expected_channel']
                                or not slot['expected_channel']
                                or attempt['actual_config_fingerprint'] != slot['expected_config_fingerprint']
                                or not slot['expected_config_fingerprint']
                                or slot['expected_config_fingerprint'] == UNKNOWN_CONFIG_FINGERPRINT
                                or attempt['actual_alias_version'] != f"{window['alias_version']}:{plan['alias_digest']}"
                                or attempt['actual_release_version'] != f"{window['geo_core_version']}:{window['member_set_digest']}"
                                or attempt['linked_channel'] != slot['expected_channel']
                                or observation.get('brand_id') != window['brand_id']
                                or observation.get('question_id') != slot['question_id']
                                or str(observation.get('question_version')) != str(slot['question_version'])
                                or observation.get('question_type') != slot['question_type']
                                or observation.get('platform') != slot['platform']
                                or observation.get('channel') != slot['expected_channel']
                                or observation.get('effective_config_fingerprint') != slot['expected_config_fingerprint']
                                or observation.get('effective_config_fingerprint') != attempt['actual_config_fingerprint']
                                or observation.get('alias_version') != window['alias_version']
                                or observation.get('geo_core_version') != window['geo_core_version']
                                or observation.get('discovery_binding_status') != 'bound'
                                or not isinstance(observation.get('discovery_execution_identity'), dict)
                                or observation['discovery_execution_identity'].get('alias_version') != attempt['actual_alias_version']
                                or observation['discovery_execution_identity'].get('release_version') != attempt['actual_release_version']
                                or observation.get('batch_id') != attempt['linked_batch_id']
                                or observation.get('job_id') != attempt['job_id']
                                or not start_at <= _utc_datetime(observation.get('collected_at'), 'collected_at') < end_at
                                or observation.get('is_mock') is not demo
                            ):
                                return not_comparable('observation_lineage_or_scope_mismatch')
                            successes.append((observation_id, observation))
                        unique_successes = {item[0]: item[1] for item in successes}
                        if len(unique_successes) != 1:
                            return not_comparable('successful_observation_count_mismatch')
                        observation_id, observation = next(iter(unique_successes.items()))
                        position_key = (
                            slot['question_id'],
                            str(slot['question_version']),
                            slot['question_type'],
                            slot['platform'],
                            slot['sample_ordinal'],
                        )
                        if position_key in position_identity:
                            return not_comparable('duplicate_position_identity')
                        position_identity[position_key] = (
                            slot['expected_channel'],
                            slot['expected_config_fingerprint'],
                            window['alias_version'],
                        )
                        adapted.append(
                            adapt_sqlite_observation(
                                observation,
                                origin='runtime',
                                canonical_brand_ids=(window['brand_id'],),
                            )
                        )

                    aggregation = aggregate_discovery_metrics(
                        observations=adapted,
                        fixed_question_sets=(fixed_set,),
                        aliases={(window['brand_id'], alias_set.version): alias_set},
                        query=DiscoveryQuery(start_at=start_at, end_at=end_at),
                    )
                    release_identity = (
                        window['brand_id'],
                        window['geo_core_version'],
                        window['member_set_digest'],
                        plan['geo_core_snapshot'],
                        window['alias_version'],
                        plan['alias_digest'],
                        plan['alias_snapshot'],
                        window['sampling_rule_version'],
                        position_identity,
                    )
                    windows_data.append((window, aggregation, release_identity))

            before_window, before_aggregation, before_identity = windows_data[0]
            after_window, after_aggregation, after_identity = windows_data[1]
            if before_identity[:-1] != after_identity[:-1]:
                return not_comparable('frozen_release_identity_mismatch')
            comparison = compare_discovery_aggregations(
                before_aggregation,
                after_aggregation,
                before_positions=before_identity[-1],
                after_positions=after_identity[-1],
            )
            return {
                **comparison,
                'before_window_id': before_window['id'],
                'after_window_id': after_window['id'],
                'brand_id': before_window['brand_id'],
                'before': {
                    'start_at': before_window['start_at'],
                    'end_at': before_window['end_at'],
                    'coverage_snapshot': before_window['coverage_snapshot'],
                },
                'after': {
                    'start_at': after_window['start_at'],
                    'end_at': after_window['end_at'],
                    'coverage_snapshot': after_window['coverage_snapshot'],
                },
                'comparison_type': 'descriptive',
            }
        except HTTPException:
            raise
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(
                status_code=503, detail='discovery window comparison is unavailable'
            ) from exc

    def _build_discovery_metrics(
        brand_id: str,
        start_at: str | None = None,
        end_at: str | None = None,
        platforms: Annotated[list[str] | None, Query()] = None,
        *,
        observation_rows=None,
        metrics_registry=None,
    ):
        if metrics_registry is None:
            try:
                registry = load_discovery_metrics_registry()
            except DiscoveryMetricsRegistryError as exc:
                raise HTTPException(
                    status_code=503, detail="discovery registry is unavailable"
                ) from exc
        else:
            registry = metrics_registry

        if brand_id not in {brand.brand_id for brand in registry.brands}:
            raise HTTPException(
                status_code=422, detail="unknown discovery metrics brand"
            )
        source_identity_counts = {}

        start = _discovery_time(start_at, "start_at")
        end = _discovery_time(end_at, "end_at")
        if start is not None and end is not None and start >= end:
            raise HTTPException(
                status_code=422, detail="start_at must be earlier than end_at"
            )

        try:
            inputs = discovery_metrics_inputs_from_registry(registry, brand_id=brand_id)
        except DiscoveryMetricsRegistryError as exc:
            raise HTTPException(
                status_code=503, detail="discovery registry is unavailable"
            ) from exc

        if not inputs.fixed_question_sets and not inputs.exploration_queues:
            return discovery_response(
                brand_id=brand_id,
                status="not_published",
                data_quality={
                    "comparable": False,
                    "reason_codes": ["fixed_question_set_not_published"],
                    "cohort_count": 0,
                    "valid_cohort_count": 0,
                },
                query={
                    "start_at": start.isoformat() if start else None,
                    "end_at": end.isoformat() if end else None,
                    "platforms": sorted(set(platforms)) if platforms else None,
                    "window_semantics": "[start_at, end_at)",
                },
                metrics=empty_baseline_metrics("not_published"),
                cohorts=[],
                published_scope={
                    "geo_core_version": None,
                    "alias_versions": [],
                    "member_questions": [],
                    "exploration_queues": [],
                },
                exploration={
                    "status": "not_published",
                    "data_quality": {
                        "comparable": False,
                        "reason_codes": ["exploration_queue_not_published"],
                        "cohort_count": 0,
                        "valid_cohort_count": 0,
                    },
                    "published_queues": [],
                    "metric": None,
                    "cohorts": [],
                    "unassigned_exclusions": [],
                },
            ), (None, None, None, registry)

        known_platforms = set()
        if inputs.fixed_question_sets:
            known_platforms.update(
                platform
                for question_set in inputs.fixed_question_sets
                for member in question_set.members
                for platform in member.applicable_platforms
            )
        known_platforms.update(
            platform
            for queue in inputs.exploration_queues
            for member in queue.members
            for platform in member.applicable_platforms
        )
        normalized_platforms = tuple(sorted(set(platforms))) if platforms else None
        if normalized_platforms is not None and (
            any(not platform.strip() for platform in normalized_platforms)
            or set(normalized_platforms) - known_platforms
        ):
            raise HTTPException(
                status_code=422, detail="platforms contains an unknown platform"
            )

        query = DiscoveryQuery(
            start_at=start,
            end_at=end,
            platforms=normalized_platforms,
        )
        rows = observation_rows
        if rows is None:
            try:
                with store.read_connection() as conn:
                    rows = [
                        store.decode(row)
                        for row in conn.execute(
                            """SELECT * FROM observations
                               WHERE brand_id=? AND is_mock=?
                               ORDER BY created_at DESC, id DESC""",
                            (brand_id, int(demo)),
                        ).fetchall()
                    ]
            except (OSError, sqlite3.Error, ValueError) as exc:
                raise HTTPException(
                    status_code=503,
                    detail="discovery observations are unavailable",
                ) from exc
        runtime_rows, imported_rows = [], []
        for row in rows:
            source = row.get("source")
            row_id = row.get("id")
            runtime_identity = isinstance(row_id, str) and row_id.startswith("obs_")
            imported_identity = isinstance(row_id, str) and row_id.startswith("imp_")
            has_raw_record = row.get("raw_record") is not None
            known_import_source = source in IMPORTED_OBSERVATION_SOURCES
            if (
                runtime_identity
                and (has_raw_record or known_import_source or source)
                or imported_identity
                and source
                and not known_import_source
            ):
                issue = "source_identity_conflict"
            elif runtime_identity:
                runtime_rows.append(row)
                continue
            elif imported_identity or known_import_source or has_raw_record:
                imported_rows.append(row)
                continue
            else:
                issue = "source_identity_unknown"

            if _discovery_row_in_query(row, query):
                source_identity_counts[issue] = source_identity_counts.get(issue, 0) + 1
            # Keep uncertain rows out of both normalization paths; otherwise an
            # adapter could promote derived SQLite columns into observations.

        sources = []
        canonical_question_ids = {
            member.question_id
            for question_set in inputs.fixed_question_sets
            for member in question_set.members
        }
        canonical_question_ids.update(
            member.question_id
            for queue in inputs.exploration_queues
            for member in queue.members
        )
        question_mappings = tuple(
            (question_id, question_id) for question_id in sorted(canonical_question_ids)
        )
        if runtime_rows:
            sources.append(
                SQLiteSourceBatch(
                    rows=runtime_rows,
                    origin="runtime",
                    question_mappings=question_mappings,
                )
            )
        if imported_rows:
            sources.append(
                SQLiteSourceBatch(
                    rows=imported_rows,
                    origin="imported",
                    question_mappings=question_mappings,
                )
            )
        try:
            result = aggregate_discovery_metrics_from_sources(
                registry=registry,
                brand_id=brand_id,
                sources=sources,
                query=query,
            )
        except DiscoveryMetricsRegistryError as exc:
            raise HTTPException(
                status_code=503, detail="discovery registry is unavailable"
            ) from exc

        aggregation = result.aggregation
        adapter_diagnostics, in_scope_conflicts = _discovery_adapter_diagnostics(
            result, query
        )
        identity_conflicts = [
            conflict
            for conflict in result.identity_conflicts
            if (conflict.source, conflict.source_record_id) in in_scope_conflicts
        ]
        fixed_cohorts = [
            cohort
            for cohort in aggregation.cohorts
            if any(member[2] != "exploration" for member in cohort.member_questions)
        ]
        exploration_cohorts = [
            cohort
            for cohort in aggregation.cohorts
            if cohort.member_questions
            and all(member[2] == "exploration" for member in cohort.member_questions)
        ]
        cohort_payloads = [cohort_payload(cohort) for cohort in fixed_cohorts]
        exploration_cohort_payloads = [
            exploration_cohort_payload(cohort) for cohort in exploration_cohorts
        ]
        data_quality = _discovery_data_quality(
            result,
            source_identity_counts,
            fixed_cohorts,
            adapter_diagnostics,
            in_scope_conflicts,
        )
        comparability_reasons = data_quality["reason_codes"]
        has_uncomparable_evidence = bool(
            set(comparability_reasons) & NOT_COMPARABLE_REASON_CODES
            or adapter_diagnostics
            or source_identity_counts
            or in_scope_conflicts
        )
        if not inputs.fixed_question_sets:
            status = "not_published"
            data_quality = {
                "comparable": False,
                "reason_codes": ["fixed_question_set_not_published"],
                "cohort_count": 0,
                "valid_cohort_count": 0,
            }
        elif data_quality["valid_cohort_count"]:
            status = "ready"
        elif has_uncomparable_evidence:
            status = "not_comparable"
        else:
            status = "insufficient_data"

        if len(fixed_cohorts) == 1 and data_quality["valid_cohort_count"] == 1:
            metrics = cohort_payloads[0]["metrics"]
        elif not fixed_cohorts:
            metrics = empty_baseline_metrics(
                "not_published"
                if not inputs.fixed_question_sets
                else "insufficient_data"
            )
        else:
            metrics = None
        exploration_stats = [
            next(
                (
                    item
                    for item in cohort.independent_by_type
                    if item.question_type == "exploration"
                ),
                None,
            )
            for cohort in exploration_cohorts
        ]
        exploration_valid_cohort_count = sum(
            bool(stats and stats.valid) for stats in exploration_stats
        )
        exploration_reasons = {
            reason
            for stats in exploration_stats
            if stats is not None
            for reason, _ in stats.exclusions
        }
        if len(exploration_cohorts) > 1:
            exploration_reasons.add("multiple_cohorts")
        exploration_published = bool(inputs.exploration_queues)
        if not exploration_published:
            exploration_status = "not_published"
            exploration_reasons.add("exploration_queue_not_published")
        elif exploration_valid_cohort_count:
            exploration_status = "ready"
        elif exploration_reasons & NOT_COMPARABLE_REASON_CODES:
            exploration_status = "not_comparable"
        else:
            exploration_status = "insufficient_data"
            if not exploration_reasons:
                exploration_reasons.add("no_observations_in_scope")
        single_exploration_stats = (
            exploration_stats[0] if len(exploration_stats) == 1 else None
        )
        exploration_metric = None
        if single_exploration_stats is not None:
            stats = single_exploration_stats
            exploration_metric = {
                "question_type": "exploration",
                "numerator": stats.mentioned,
                "denominator": stats.valid,
                "rate": stats.mentioned / stats.valid if stats.valid else None,
                "status": "ready" if stats.valid else "insufficient_data",
                "exclusions": stats.exclusions,
                "by_question": stats.by_question,
                "by_platform": stats.by_platform,
            }
        exploration_payload = {
            "status": exploration_status,
            "data_quality": {
                "comparable": len(exploration_cohorts) == 1
                and exploration_valid_cohort_count == 1,
                "reason_codes": sorted(exploration_reasons),
                "cohort_count": len(exploration_cohorts),
                "valid_cohort_count": exploration_valid_cohort_count,
            },
            "published_queues": [
                {"queue_id": queue.queue_id, "queue_version": queue.version}
                for queue in inputs.exploration_queues
            ],
            "metric": exploration_metric,
            "cohorts": exploration_cohort_payloads,
            "unassigned_exclusions": [
                {"reason": reason, "count": count}
                for stats in aggregation.unassigned_by_type
                if stats.question_type == "exploration"
                for reason, count in stats.exclusions
            ],
        }
        published_scope = {
            "geo_core_version": (
                inputs.fixed_question_set.version if inputs.fixed_question_set else None
            ),
                "geo_core_versions": sorted(
                    question_set.version for question_set in inputs.fixed_question_sets
                ),
            "alias_versions": sorted({version for _, version in inputs.aliases}),
            "member_questions": [
                {
                    "question_id": member.question_id,
                    "question_version": member.question_version,
                    "question_type": member.question_type,
                    "geo_core_version": question_set.version,
                }
                for question_set in inputs.fixed_question_sets
                for member in question_set.members
            ],
            "exploration_queues": [
                {"queue_id": queue.queue_id, "queue_version": queue.version}
                for queue in inputs.exploration_queues
            ],
        }
        response = discovery_response(
            brand_id=brand_id,
            status=status,
            data_quality=data_quality,
            query={
                "start_at": start.isoformat() if start else None,
                "end_at": end.isoformat() if end else None,
                "platforms": list(query.platforms) if query.platforms else None,
                "window_semantics": "[start_at, end_at)",
            },
            metrics=metrics,
            published_scope=published_scope,
            cohorts=cohort_payloads,
            unassigned_exclusions=aggregation.unassigned_exclusions,
            unassigned_by_type=aggregation.unassigned_by_type,
            adapter_diagnostics=adapter_diagnostics,
            source_identity_diagnostics=[
                {"issue": issue, "count": count}
                for issue, count in sorted(source_identity_counts.items())
            ],
            out_of_scope_count=len(result.out_of_scope_observations),
            unattributed_count=len(result.unattributed_observations),
            identity_conflicts=identity_conflicts,
            exploration=exploration_payload,
        )
        return response, (inputs, result, query, registry)

    @app.get("/api/discovery/metrics")
    def discovery_metrics(
        brand_id: str,
        start_at: str | None = None,
        end_at: str | None = None,
        platforms: Annotated[list[str] | None, Query()] = None,
    ):
        response, _context = _build_discovery_metrics(
            brand_id, start_at, end_at, platforms
        )
        return response

    @app.get("/api/discovery/opportunities")
    def discovery_opportunities(
        brand_id: str,
        start_at: str | None = None,
        end_at: str | None = None,
        platforms: Annotated[list[str] | None, Query()] = None,
    ):
        if platforms and len(set(platforms)) > 1:
            raise HTTPException(
                status_code=422,
                detail="opportunities requires one platform per comparable cohort",
            )
        response, context = _build_discovery_metrics(
            brand_id, start_at, end_at, platforms
        )
        inputs, result, query, metrics_registry = (
            context if context is not None else (None, None, None, None)
        )
        opportunity_response = build_brand_absence_opportunities(
            brand_id=brand_id,
            metrics_response=response,
            inputs=inputs,
            service_result=result,
            query=query,
        )
        try:
            with store.read_connection() as conn:
                conn.execute("BEGIN")
                observations = [
                    store.decode(row)
                    for row in conn.execute(
                        "SELECT * FROM observations WHERE brand_id=? AND is_mock=? ORDER BY created_at DESC, id DESC",
                        (brand_id, int(demo)),
                    )
                ]
                diagnoses = [
                    store.decode(row)
                    for row in conn.execute(
                        "SELECT * FROM diagnoses WHERE brand_id=? AND is_mock=? ORDER BY created_at DESC, id DESC",
                        (brand_id, int(demo)),
                    )
                ]
                facts = []
                evidence_records = []
                if not demo:
                    facts = [
                        store.decode(row)
                        for row in conn.execute(
                            "SELECT * FROM facts WHERE brand_id=? ORDER BY created_at DESC, id DESC",
                            (brand_id,),
                        )
                    ]
                    evidence_records = [
                        store.decode(row)
                        for row in conn.execute(
                            "SELECT * FROM evidence WHERE brand_id=? ORDER BY id",
                            (brand_id,),
                        )
                    ]
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail="discovery opportunity evidence is unavailable"
            ) from exc
        opportunity_response["opportunities"].extend(
            build_brand_accuracy_opportunities(
                brand_id=brand_id,
                observations=observations,
                diagnoses=diagnoses,
                facts=facts,
                evidence_records=evidence_records,
            )
        )
        competitor_registry = None
        competitor_error = None
        try:
            competitor_registry = load_discovery_competitor_registry()
        except DiscoveryCompetitorRegistryError as exc:
            competitor_error = exc.code
            opportunity_response["competitor_analysis"] = {
                "status": "unavailable",
                "reason_codes": [exc.code],
                "competitor_set_version": None,
                "competitors": [],
                "opportunities": [],
                "comparisons": [],
            }
        else:
            if metrics_registry is None:
                raise RuntimeError("shared discovery registry context is unavailable")
            opportunity_response["competitor_analysis"] = (
                build_brand_competitor_opportunities(
                    brand_id=brand_id,
                    metrics_response=response,
                    inputs=inputs,
                    service_result=result,
                    query=query,
                    competitor_registry=competitor_registry,
                    metrics_registry=metrics_registry,
                )
            )
            _add_competitor_opportunity_ids(
                brand_id, opportunity_response["competitor_analysis"]
            )
        registry_identity = (
            _registry_signature(
                brand_id, metrics_registry, competitor_registry, competitor_error
            )
            if metrics_registry is not None
            else None
        )
        for opportunity in opportunity_response.get('opportunities', []):
            opportunity['allowed_action_types'] = list(
                DISCOVERY_OPPORTUNITY_ACTIONS.get(opportunity.get('type'), ())
            )
            opportunity['projection_digest'] = _opportunity_projection_digest(
                opportunity,
                response.get('query'),
                response.get('published_scope'),
                registry_identity,
            )
        for opportunity in opportunity_response.get('competitor_analysis', {}).get(
            'opportunities', []
        ):
            opportunity['allowed_action_types'] = list(
                DISCOVERY_OPPORTUNITY_ACTIONS.get(opportunity.get('type'), ())
            )
            opportunity['projection_digest'] = _opportunity_projection_digest(
                opportunity,
                response.get('query'),
                response.get('published_scope'),
                registry_identity,
            )
        return opportunity_response

    @app.post('/api/discovery/opportunities/{opportunity_id}/task')
    def create_discovery_opportunity_task(
        opportunity_id: str,
        payload: DiscoveryOpportunityTaskRequest,
        brand_id: str,
        start_at: str | None = None,
        end_at: str | None = None,
        platforms: Annotated[list[str] | None, Query()] = None,
    ):
        if not payload.action_type:
            raise HTTPException(422, '必须选择允许的行动类型')
        if platforms and len(set(platforms)) > 1:
            raise HTTPException(
                422, 'opportunities requires one platform per comparable cohort'
            )
        metrics_registry, competitor_registry, competitor_error, initial_signature = (
            _load_discovery_registry_bundle(brand_id)
        )
        task = None
        action_titles = {
            'continue_observing': '继续观察并按原范围复测',
            'update_article': '复核并更新现有文章',
            'optimize_faq': '复核并完善现有常见问题',
            'verify_credentials': '人工核验冲突事实与凭证',
            'supplement_sources': '补充并复核来源证据',
        }
        try:
            with store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                observations = [
                    store.decode(row)
                    for row in conn.execute(
                        'SELECT * FROM observations WHERE brand_id=? AND is_mock=? ORDER BY created_at DESC,id DESC',
                        (brand_id, int(demo)),
                    )
                ]
                diagnoses = [
                    store.decode(row)
                    for row in conn.execute(
                        'SELECT * FROM diagnoses WHERE brand_id=? AND is_mock=? ORDER BY created_at DESC,id DESC',
                        (brand_id, int(demo)),
                    )
                ]
                facts = [
                    store.decode(row)
                    for row in conn.execute(
                        'SELECT * FROM facts WHERE brand_id=? ORDER BY created_at DESC,id DESC',
                        (brand_id,),
                    )
                ]
                evidence_records = [
                    store.decode(row)
                    for row in conn.execute(
                        'SELECT * FROM evidence WHERE brand_id=? ORDER BY id', (brand_id,)
                    )
                ]
                metrics_response, context = _build_discovery_metrics(
                    brand_id,
                    start_at,
                    end_at,
                    platforms,
                    observation_rows=observations,
                    metrics_registry=metrics_registry,
                )
                current = _discovery_opportunity_payload(
                    brand_id,
                    metrics_response,
                    context,
                    observations,
                    diagnoses,
                    facts,
                    evidence_records,
                    competitor_registry=competitor_registry,
                    competitor_error=competitor_error,
                )
                candidates = [
                    item for item in current.get('opportunities', [])
                    if item.get('id') == opportunity_id
                    and item.get('brand_id') == brand_id
                ]
                if len(candidates) != 1:
                    raise HTTPException(404, '机会不存在或当前证据已变化')
                opportunity = candidates[0]
                opportunity['allowed_action_types'] = list(
                    DISCOVERY_OPPORTUNITY_ACTIONS.get(opportunity.get('type'), ())
                )
                projection_digest = _opportunity_projection_digest(
                    opportunity,
                    metrics_response.get('query'),
                    metrics_response.get('published_scope'),
                    initial_signature,
                )
                if payload.expected_projection_digest != projection_digest:
                    raise HTTPException(409, '机会投影已过期，请刷新后重新采纳')
                opportunity_type = opportunity.get('type')
                evidence = opportunity.get('evidence') or {}
                scope = opportunity.get('scope') or {}
                if payload.action_type not in DISCOVERY_OPPORTUNITY_ACTIONS.get(opportunity_type, ()):
                    raise HTTPException(422, '该机会不允许选择此行动类型')

                if opportunity_type == 'brand_absence':
                    denominator = evidence.get('denominator')
                    if (
                        evidence.get('complete') is not True
                        or evidence.get('mapping_status') != 'complete'
                        or isinstance(denominator, bool)
                        or not isinstance(denominator, int)
                        or denominator <= 0
                        or opportunity.get('evidence_level') in {'needs_review', 'insufficient'}
                    ):
                        raise HTTPException(409, '缺席机会证据不完整，不能创建任务')
                    acceptance = (opportunity.get('acceptance') or {}).get('method')
                    priority = opportunity.get('priority', 'medium')
                elif opportunity_type == 'fact_conflict':
                    if (
                        opportunity.get('status') != 'verified_conflict'
                        or evidence.get('fact_fingerprint_match') is not True
                        or evidence.get('missing_evidence') != []
                    ):
                        raise HTTPException(409, '事实冲突尚未完成当前人工核验')
                    acceptance = '人工核验事实凭证，并记录对原回答冲突的处理结论。'
                    priority = 'medium'
                elif opportunity_type == 'source_verification_issue':
                    if (
                        opportunity.get('status') != 'confirmed_source_issue'
                        or evidence.get('claim_in_original_answer') is not True
                        or evidence.get('missing_evidence') != []
                    ):
                        raise HTTPException(409, '来源问题尚未完成关联原回答主张的人工确认')
                    acceptance = '补充或修正该主张的来源信息，并完成人工来源核验。'
                    priority = 'medium'
                elif opportunity_type == 'competitor_mention':
                    competitor_id = opportunity.get('competitor_brand_id')
                    competitor = next(
                        (
                            item for item in current.get('competitor_analysis', {}).get('competitors', [])
                            if item.get('brand_id') == competitor_id
                        ),
                        None,
                    )
                    comparable_scope = next(
                        (
                            item for item in (competitor or {}).get('scopes', [])
                            if item.get('queue_id') == scope.get('queue_id')
                            and item.get('question_id') == scope.get('question_id')
                            and item.get('platform') == scope.get('platform')
                            and item.get('channel') == scope.get('channel')
                            and item.get('effective_config_fingerprint') == scope.get('effective_config_fingerprint')
                        ),
                        None,
                    )
                    if (
                        competitor_registry is None
                        or not scope.get('competitor_set_version')
                        or not scope.get('competitor_alias_version')
                        or evidence.get('missing_evidence') != []
                        or isinstance(evidence.get('denominator'), bool)
                        or not isinstance(evidence.get('denominator'), int)
                        or evidence.get('denominator', 0) <= 0
                        or not comparable_scope
                        or comparable_scope.get('status') != 'comparable'
                    ):
                        raise HTTPException(409, '竞品提及的来源身份或比较范围未能完整核验')
                    acceptance = '在相同题集版本、问题、平台、通道和配置下继续观察。'
                    priority = 'low'
                else:
                    raise HTTPException(422, '不支持从此类机会创建任务')

                observation_ids = evidence.get('observation_ids') or []
                if scope.get('observation_id'):
                    observation_ids = [scope['observation_id']]
                if not isinstance(observation_ids, list):
                    raise HTTPException(409, '机会来源观测格式无效')
                if opportunity_type == 'competitor_mention' and len(observation_ids) != len(set(observation_ids)):
                    raise HTTPException(409, '竞品来源观测身份存在重复')
                observation_ids = sorted(
                    {value for value in observation_ids if isinstance(value, str) and value}
                )
                if not observation_ids:
                    raise HTTPException(409, '机会缺少可追溯的来源观测')
                observation_by_id = {item.get('id'): item for item in observations}
                observation_scope = [
                    {
                        key: observation_by_id[observation_id].get(key)
                        for key in (
                            'id', 'question_id', 'question_version', 'question_type',
                            'platform', 'channel', 'collected_at', 'batch_id',
                            'geo_core_version', 'exploration_queue_id',
                            'exploration_queue_version', 'alias_version',
                            'effective_config_fingerprint',
                        )
                    }
                    for observation_id in observation_ids
                    if observation_id in observation_by_id
                ]
                if len(observation_scope) != len(observation_ids):
                    raise HTTPException(409, '机会引用的观测已不可用')
                evidence_snapshot = {
                    key: evidence.get(key)
                    for key in (
                        'numerator', 'denominator', 'missed', 'mapping_status',
                        'mapping_issues', 'fact_id', 'fact_fingerprint_match',
                        'evidence_id', 'verification_status', 'claim_in_original_answer',
                        'missing_evidence', 'mention_count', 'observation_ids',
                    )
                    if key in evidence
                }
                if isinstance(evidence.get('mentions'), list):
                    evidence_snapshot['mentions'] = [
                        {
                            key: mention.get(key)
                            for key in ('observation_id', 'matched_aliases', 'collected_at')
                            if key in mention
                        }
                        for mention in evidence['mentions']
                        if isinstance(mention, dict)
                    ]
                for text_key in ('claim', 'fact_claim', 'answer_claim', 'source_quote'):
                    value = evidence_snapshot.get(text_key)
                    if isinstance(value, str) and len(value) > 280:
                        evidence_snapshot[text_key] = value[:280]
                        evidence_snapshot[f'{text_key}_truncated'] = True

                snapshot = {
                    'schema_version': 1,
                    'brand_id': brand_id,
                    'opportunity_id': opportunity_id,
                    'opportunity_type': opportunity_type,
                    'action_type': payload.action_type,
                    'projection_digest': projection_digest,
                    'projection_query': metrics_response.get('query'),
                    'optimization_unit_id': payload.optimization_unit_id,
                    'scope': scope,
                    'observation_scope': observation_scope,
                    'published_scope': metrics_response.get('published_scope', {}),
                    'registry_identity': initial_signature,
                    'competitor_set_version': (scope.get('competitor_set_version') if opportunity_type == 'competitor_mention' else None),
                    'evidence_type': opportunity_type,
                    'evidence': evidence_snapshot,
                    'observation_ids': observation_ids,
                    'acceptance': acceptance,
                }
                snapshot_digest = _canonical_sha256(snapshot)
                source_key = f'{brand_id}:{opportunity_id}:{payload.action_type}'
                existing = conn.execute(
                    "SELECT * FROM tasks WHERE json_extract(extra,'$.discovery_opportunity.source_key')=? ORDER BY created_at,id LIMIT 1",
                    (source_key,),
                ).fetchone()
                if existing:
                    existing_task = store.decode(existing)
                    existing_snapshot = existing_task.get('discovery_opportunity', {})
                    if existing_snapshot.get('snapshot_sha256') != snapshot_digest:
                        raise HTTPException(409, '机会证据已变化，请刷新后重新审核')
                    task = existing_task
                else:
                    (
                        latest_metrics,
                        latest_competitors,
                        latest_competitor_error,
                        _latest_loaded_signature,
                    ) = (
                        _load_discovery_registry_bundle(brand_id)
                    )
                    latest_signature = _registry_signature(
                        brand_id, latest_metrics, latest_competitors, latest_competitor_error
                    )
                    if latest_signature != initial_signature:
                        raise HTTPException(409, '发现配置在重算期间发生变化，请刷新后重试')
                    action_title = action_titles[payload.action_type]
                    task = store.insert(
                        'tasks',
                        {
                            'brand_id': brand_id,
                            'diagnosis_id': None,
                            'title': f'{action_title}：{opportunity.get("title", opportunity_type)}',
                            'action_type': payload.action_type,
                            'status': 'pending_review',
                            'priority': priority,
                            'acceptance': acceptance or '人工复核机会证据并记录验收结果。',
                            'required_fact_ids': [],
                            'source_observation_ids': observation_ids,
                            'fact_gate': (
                                'blocked'
                                if payload.action_type in CONTENT_ACTIONS
                                else 'clear'
                            ),
                            'is_mock': int(demo),
                            'created_at': now(),
                            'updated_at': now(),
                            'extra': {
                                'discovery_opportunity': {
                                    'source_key': source_key,
                                    **snapshot,
                                    'snapshot_sha256': snapshot_digest,
                                },
                            },
                        },
                        conn,
                    )
                    if payload.optimization_unit_id:
                        stage_d.link_task_in_transaction(
                            conn,
                            payload.optimization_unit_id,
                            task['id'],
                            'primary',
                            'discovery-opportunity-adoption',
                        )
        except UnitNotFound as exc:
            raise HTTPException(404, '优化单元不存在') from exc
        except OptimizationError as exc:
            return JSONResponse(
                {'detail': str(exc), 'reason_code': exc.reason_code}, status_code=422
            )
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except sqlite3.Error as exc:
            raise HTTPException(
                status_code=503, detail='discovery opportunity task is unavailable'
            ) from exc
        return task_result(task)

    @app.get("/api/capabilities")
    def capabilities():
        return runtime.capabilities()

    @app.post("/api/catalog/refresh")
    def refresh_catalog():
        return runtime.refresh_catalog()

    @app.get("/api/questions")
    def questions(brand_id: str | None = None, scene: str | None = None):
        return listing("questions", brand_id, scene=scene)

    @app.get("/api/overview")
    def overview(brand_id: str | None = None):
        result = store.overview(brand_id, include_mock=demo)
        # Demo observations never become formal business metrics.
        result['demo'] = demo
        return result

    @app.post('/api/monitor/preflight')
    def preflight(payload: MonitorRequest):
        return runtime.preflight(payload.model_dump())

    @app.post('/api/batches')
    def create_batch(payload: BatchRequest):
        try:
            return runtime.create_batch(payload.model_dump())
        except (RuntimeError, sqlite3.IntegrityError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get('/api/batches')
    def batches(brand_id: str | None = None):
        rows = listing('batches')
        if brand_id:
            store.validate_brand(brand_id)
            rows = [r for r in rows if brand_id in r['brand_ids']]
        return rows

    @app.get('/api/batches/{batch_id}')
    def batch(batch_id: str):
        result = require('batches', batch_id)
        result['jobs'] = listing('jobs', batch_id=batch_id)
        return result

    @app.post('/api/batches/{batch_id}/interrupt')
    def interrupt(batch_id: str):
        require('batches', batch_id)
        return runtime.interrupt(batch_id)

    @app.post('/api/batches/{batch_id}/retry')
    def retry_batch(batch_id: str, payload: RetryRequest):
        require('batches', batch_id)
        try:
            return runtime.retry_batch(batch_id, payload.idempotency_key)
        except (RuntimeError, sqlite3.IntegrityError) as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get('/api/observations')
    def observations(brand_id: str | None = None, platform: str | None = None, batch_id: str | None = None):
        return listing('observations', brand_id, platform=platform, batch_id=batch_id)

    @app.get('/api/observations/{observation_id}')
    def observation(observation_id: str):
        obj = require('observations', observation_id)
        return {**obj, 'evidence': listing('evidence', obj['brand_id'], observation_id=observation_id),
                'diagnoses': listing('diagnoses', obj['brand_id'], observation_id=observation_id)}

    @app.post('/api/observations/{observation_id}/sync')
    def retry_observation_sync(observation_id: str):
        require('observations', observation_id)
        return runtime.retry_sync(observation_id)

    @app.get('/api/diagnoses')
    def diagnoses(brand_id: str | None = None):
        rows = listing('diagnoses', brand_id)
        observations = {item['id']: item for item in listing('observations', brand_id)}
        return [{**item,
                 'platform': (observations.get(item.get('observation_id')) or {}).get('platform'),
                 'question': (observations.get(item.get('observation_id')) or {}).get('question')}
                for item in rows]

    @app.post('/api/diagnoses/run')
    def diagnose(payload: DiagnosisRequest):
        return run_diagnostics(store, payload.brand_id, include_mock=demo)

    @app.get('/api/content-strategy')
    def content_strategies(brand_id: str | None = None):
        return listing('strategy_ideas', brand_id)

    @app.post('/api/content-strategy/generate')
    def generate_content_strategy(payload: ContentStrategyRequest):
        return generate_strategy(store, payload.brand_id, payload.objective, payload.channels,
                                 payload.max_tasks, include_mock=demo, analyzer=strategy_analyzer)

    @app.post('/api/content-strategy/{idea_id}/update')
    def update_content_strategy(idea_id: str, payload: StrategyIdeaUpdateRequest):
        idea = require('strategy_ideas', idea_id)
        if idea.get('task_id'):
            raise ValueError('该选题已生成任务，请在任务管理中编辑 Brief')
        if payload.review_state == 'approved' and not valid_content_brief(payload.content_brief):
            raise ValueError('批准前必须补齐标题、角度、提纲、信息增量、资料、渠道、验收和复测条件')
        content_brief = dict(payload.content_brief)
        prior_guidance = (idea.get('content_brief') or {}).get('writer_guidance')
        if prior_guidance and not content_brief.get('writer_guidance'):
            content_brief['writer_guidance'] = prior_guidance
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = store.decode(conn.execute('SELECT * FROM strategy_ideas WHERE id=?', (idea_id,)).fetchone())
            obj = payload.model_dump()
            obj['content_brief'] = content_brief
            conn.execute('UPDATE strategy_ideas SET title=?,action_type=?,priority=?,rationale=?,content_brief=?,review_state=? WHERE id=?',
                         (obj['title'], obj['action_type'], obj['priority'], obj['rationale'],
                          dumps(obj['content_brief']), obj['review_state'], idea_id))
            return store.decode(conn.execute('SELECT * FROM strategy_ideas WHERE id=?', (current['id'],)).fetchone())

    @app.post('/api/content-strategy/{idea_id}/task')
    def create_strategy_task(idea_id: str):
        idea = require('strategy_ideas', idea_id)
        if idea.get('review_state') != 'approved':
            raise ValueError('请先人工批准并保存该内容方案')
        if not valid_content_brief(idea.get('content_brief')):
            raise ValueError('内容方案 Brief 不完整，不能创建 Writer 任务')
        if idea.get('task_id'):
            return task_result(require('tasks', idea['task_id']))
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = {'brand_id': idea['brand_id'], 'diagnosis_id': None, 'title': idea['title'],
                   'action_type': idea['action_type'], 'priority': idea['priority'],
                   'acceptance': '；'.join(idea['content_brief'].get('acceptance') or ['完成已审核内容 Brief']),
                   'required_fact_ids': idea.get('fact_ids') or [],
                   'content_brief': idea['content_brief'], 'strategy_id': idea['id'],
                   'source_observation_ids': idea.get('source_observation_ids') or [],
                   'related_asset_ids': idea.get('related_asset_ids') or [],
                   'fact_gate': 'clear', 'is_mock': demo, 'created_at': now(), 'updated_at': now()}
            obj['fact_gate'] = fact_gate(store, obj)
            task = store.insert('tasks', obj, conn)
            conn.execute('UPDATE strategy_ideas SET task_id=? WHERE id=?', (task['id'], idea_id))
            return task_result(task)

    @app.post('/api/diagnoses/{diagnosis_id}/task')
    def create_task(diagnosis_id: str, payload: TaskRequest):
        issue = require('diagnoses', diagnosis_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            existing = conn.execute('SELECT * FROM tasks WHERE diagnosis_id=?', (diagnosis_id,)).fetchone()
            if existing:
                return task_result(store.decode(existing))
            obj = {'brand_id': issue['brand_id'], 'diagnosis_id': diagnosis_id, 'title': issue['title'],
                   'action_type': payload.action_type or issue['suggested_action'], 'priority': issue['priority'],
                   'acceptance': issue['acceptance'], 'is_mock': issue['is_mock'], 'created_at': now(), 'updated_at': now()}
            obj['fact_gate'] = fact_gate(store, obj)
            return store.insert('tasks', obj, conn)

    @app.get('/api/tasks')
    def tasks(brand_id: str | None = None):
        return [task_result(t) for t in listing('tasks', brand_id)]

    @app.get('/api/tasks/{task_id}')
    def task(task_id: str):
        obj = task_result(require('tasks', task_id))
        retests = listing('retests', task_id=task_id)
        response = {
            **obj,
            'events': listing('task_events', task_id=task_id),
            'executions': listing('executions', task_id=task_id),
            'retests': retests,
        }
        feedback = task_opportunity_feedback(obj, retests)
        if feedback is not None:
            response['opportunity_feedback'] = feedback
        return response

    @app.post('/api/tasks/{task_id}/transition')
    def transition(task_id: str, payload: TransitionRequest):
        require('tasks', task_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            if payload.version != current['version']:
                raise ConflictError('任务版本已变化，请刷新后重新审核')
            if payload.status not in TRANSITIONS[current['status']]:
                raise ValueError('不允许的任务状态转换')
            gate = fact_gate(store, current)
            if payload.status in ('approved', 'in_progress', 'awaiting_acceptance', 'awaiting_retest', 'closed') and gate != 'clear':
                raise ValueError('事实闸门阻塞：请先录入本品牌有效、带凭证的核验事实')
            execution_row = conn.execute('SELECT * FROM executions WHERE task_id=? AND task_version>=? ORDER BY created_at DESC LIMIT 1',
                (task_id, current.get('execution_started_version', current['version']))).fetchone()
            if payload.status == 'awaiting_retest' and not execution_row:
                raise ValueError('请先记录本轮执行结果再进入复测')
            if payload.status == 'closed':
                retests = [store.decode(r) for r in conn.execute('SELECT * FROM retests WHERE task_id=?', (task_id,))]
                if not execution_row or not any(r['result'].get('execution_id') == execution_row['id'] for r in retests):
                    raise ValueError('请先关联本轮执行的可比复测再关闭任务')
            version = current['version'] + 1
            approved = version if payload.status == 'approved' else current['approved_version']
            if payload.status in ('pending_review', 'deferred', 'blocked', 'rejected'):
                approved = None
            extra = dict(conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone())
            import json
            extra = json.loads(extra['extra'])
            if payload.status == 'in_progress':
                extra['execution_started_version'] = version
            if payload.status == 'approved':
                issue = store.get('diagnoses', current['diagnosis_id']) if current['diagnosis_id'] else None
                observation_id = issue.get('observation_id') if issue else None
                strategy = store.get('strategy_ideas', current.get('strategy_id')) if current.get('strategy_id') else None
                extra['approval_snapshot'] = {'version': version, 'facts': selected_facts(store, current),
                    'assets': listing('assets', current['brand_id']), 'diagnosis': issue,
                    'observation': store.get('observations', observation_id) if observation_id else None,
                    'evidence': listing('evidence', current['brand_id'], observation_id=observation_id) if observation_id else [],
                    'content_brief': current.get('content_brief'), 'strategy': strategy,
                    'source_observation_ids': current.get('source_observation_ids', []),
                    'related_asset_ids': current.get('related_asset_ids', [])}
            if approved is None:
                extra.pop('approval_snapshot', None)
            conn.execute('UPDATE tasks SET status=?,version=?,approved_version=?,fact_gate=?,updated_at=?,extra=? WHERE id=?',
                         (payload.status, version, approved, gate, now(), dumps(extra), task_id))
            store.insert('task_events', {'task_id': task_id, 'from_status': current['status'], 'to_status': payload.status,
                         'reason': payload.reason, 'version': version, 'created_at': now()}, conn)
            if current['diagnosis_id']:
                conn.execute('UPDATE diagnoses SET status=? WHERE id=?', ('resolved' if payload.status == 'closed' else 'in_progress', current['diagnosis_id']))
            return store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())

    @app.get('/api/tasks/{task_id}/handoff')
    def handoff(task_id: str):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = require('tasks', task_id)
            if obj['status'] not in ('approved', 'in_progress', 'awaiting_acceptance', 'awaiting_retest') or not obj['approved_version'] or not obj.get('approval_snapshot'):
                raise ValueError('任务尚未获得当前版本的人工批准')
            if fact_gate(store, obj) != 'clear':
                raise ValueError('事实闸门阻塞，不能交接 Writer')
            issue = obj['approval_snapshot']['diagnosis']
            if issue and issue.get('observation_id') and 'observation' not in obj['approval_snapshot']:
                raise ValueError('审批快照不完整，请重新审核任务')
            obs = obj['approval_snapshot'].get('observation')
            brief = obj['approval_snapshot'].get('content_brief') or {}
            return {'schema_version': 'geo-writer-handoff/2' if brief else 'geo-writer-handoff/1', 'generated_at': now(),
                    'task': task_result(obj), 'approved_version': obj['approved_version'],
                    'brand': next(b for b in BRANDS if b['id'] == obj['brand_id']),
                    'diagnosis': issue, 'observation': obs,
                    'facts': obj['approval_snapshot']['facts'], 'assets': obj['approval_snapshot']['assets'],
                    'evidence': obj['approval_snapshot']['evidence'],
                    'content_brief': brief or None,
                    'writer_guidance': brief.get('writer_guidance'),
                    'source_observation_ids': obj['approval_snapshot'].get('source_observation_ids', []),
                    'related_asset_ids': obj['approval_snapshot'].get('related_asset_ids', []),
                    'topic_id': 'geo-' + obj['id'], 'raw_query': (brief.get('user_question') if brief else None) or (obs.get('question') if obs else 'none'),
                    'query_source': 'ai_monitor' if obs else 'manual_diagnosis',
                    'source_type': 'ai_gap' if obs else 'entity_fact_gap', 'demand_confidence': 'low',
                    'priority': {'high': 'P0', 'medium': 'P1', 'low': 'P2'}.get(obj['priority'], 'P2'),
                    'status': '已批准', 'platforms': [c.get('name') for c in brief.get('channels', []) if c.get('name')],
                    'audience': brief.get('audience'), 'situation': brief.get('situation'),
                    'decision_need': brief.get('decision_need'), 'intent': brief.get('intent'),
                    'publish_query': obj.get('publish_query'), 'primary_entity': obj['brand_id'],
                    'publisher_mode': obj.get('publisher_mode'), 'content_job': obj.get('content_job'),
                    'conversion_owner': obj.get('conversion_owner'),
                    'fact_anchor': [{'fact_id': f['id'], 'claim': f['claim'], 'source_url': f['source_url'], 'source_note': f['source_note']} for f in obj['approval_snapshot']['facts']],
                    'fact_gate': 'verify_at_write' if obj['approval_snapshot']['facts'] else 'blocked',
                    'verification_status': 'pending',
                    'verification_evidence': [{'fact_id': f['id'], 'source_url': f['source_url'], 'source_note': f['source_note']} for f in obj['approval_snapshot']['facts']],
                    'information_gain': brief.get('information_gain') or obj.get('information_gain'),
                    'missing_info': [key for key in ('publish_query', 'publisher_mode', 'content_job', 'conversion_owner', 'information_gain') if not obj.get(key)],
                    'constraints': ['仅使用已核验且有效的事实', '不得编造功效、资质、评价或引用', '人工审核后由用户决定发布'],
                    'acceptance': obj['acceptance']}

    @app.post('/api/tasks/{task_id}/execution')
    def execution(task_id: str, payload: ExecutionRequest):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = require('tasks', task_id)
            if obj['status'] not in ('in_progress', 'awaiting_acceptance') or not obj['approved_version']:
                raise ValueError('仅已批准且执行中的任务可记录执行结果')
            if fact_gate(store, obj) != 'clear':
                raise ValueError('事实闸门阻塞，需重新核验事实')
            return store.insert('executions', {**payload.model_dump(), 'task_id': task_id, 'brand_id': obj['brand_id'],
                                'task_version': obj['version'], 'created_at': now()}, conn)

    @app.post('/api/tasks/{task_id}/retest')
    def retest(task_id: str, payload: RetestRequest):
        obj = require('tasks', task_id)
        if obj['status'] != 'awaiting_retest':
            raise ValueError('任务须先完成人工验收并进入待复测状态')
        if not obj['approved_version'] or not obj.get('approval_snapshot') or fact_gate(store, obj) != 'clear':
            raise ValueError('审批或事实闸门已失效，请重新核验后审核')
        baseline = require('observations', payload.baseline_observation_id)
        issue = require('diagnoses', obj['diagnosis_id']) if obj['diagnosis_id'] else None
        if issue and issue.get('observation_id') and baseline['id'] != issue['observation_id']:
            raise ValueError('复测必须使用该问题的原始诊断基线')
        followup = require('observations', payload.followup_observation_id)
        if baseline['id'] == followup['id']:
            raise ValueError('基线和复测不能是同一条记录')
        for key in ('brand_id', 'question', 'platform', 'channel'):
            if not baseline.get(key) or baseline[key] != followup.get(key):
                raise ValueError(f'复测条件不一致或未知：{key}')
        if baseline['brand_id'] != obj['brand_id'] or baseline['is_mock'] != followup['is_mock'] or baseline['is_mock'] != obj['is_mock']:
            raise ValueError('复测品牌或模拟标记不一致')
        if baseline['status'] not in ('completed', 'success') or followup['status'] not in ('completed', 'success'):
            raise ValueError('仅成功的有效观测可参与复测')
        if not baseline.get('answer') or not followup.get('answer'):
            raise ValueError('复测缺少原始回答')
        if not baseline.get('question_version') or baseline.get('question_version') != followup.get('question_version'):
            raise ValueError('问题版本不一致，不能直接比较')
        settings_before, settings_after = baseline.get('capture_settings'), followup.get('capture_settings')
        if not settings_before or not settings_after or settings_before != settings_after:
            raise ValueError('采集参数未知或不一致，不能直接比较')
        unknown_conditions = [key for key in ('effective_deep_mode', 'effective_web_search')
                             if settings_before.get(key) is None or settings_after.get(key) is None]
        def comparable_time(value):
            if not value:
                raise ValueError('复测时间未知')
            try:
                parsed = datetime.fromisoformat(value)
            except (ValueError, TypeError) as exc:
                raise ValueError('复测时间格式无法核验') from exc
            if parsed.tzinfo is None:
                raise ValueError('复测时间缺少时区，不能确定先后关系')
            return parsed
        baseline_time = comparable_time(baseline.get('collected_at'))
        followup_time = comparable_time(followup.get('collected_at'))
        if followup_time <= baseline_time:
            raise ValueError('复测时间须明确且晚于基线')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            current = conn.execute('SELECT status,version FROM tasks WHERE id=?', (task_id,)).fetchone()
            if current['status'] != 'awaiting_retest' or current['version'] != obj['version']:
                raise ConflictError('任务状态已变化，请刷新后重新关联复测')
            execution_row = conn.execute('SELECT * FROM executions WHERE task_id=? AND task_version>=? ORDER BY created_at DESC LIMIT 1', (task_id, obj.get('execution_started_version', obj['version']))).fetchone()
            if not execution_row or followup_time <= comparable_time(execution_row['created_at']):
                raise ValueError('复测须发生在本次执行之后')
            if baseline_time >= comparable_time(execution_row['created_at']):
                raise ValueError('诊断基线须发生在本次执行之前')
            prior = conn.execute('SELECT * FROM retests WHERE task_id=? AND baseline_observation_id=? AND followup_observation_id=?',
                                 (task_id, baseline['id'], followup['id'])).fetchone()
            if prior:
                return store.decode(prior)
            result = {
                'execution_id': execution_row['id'],
                'approved_version': obj['approved_version'],
                'baseline_exposure': baseline['exposure'],
                'followup_exposure': followup['exposure'],
                'baseline_score': baseline['score'],
                'followup_score': followup['score'],
                'comparability_scope': 'requested_conditions_only',
                'unknown_conditions': unknown_conditions,
                'attribution': '同条件单次对照，不能证明行动导致变化',
            }
            feedback = opportunity_feedback(
                obj, baseline, followup, execution_row['id']
            )
            if feedback is not None:
                result['opportunity_feedback'] = feedback
            # V9 Stage D (P1-2): additive two-side evidence freeze. The 14
            # existing guards are unchanged; late import avoids any cycle.
            from workbench.optimization_service import evidence_freeze_payload
            result['evidence_freeze'] = evidence_freeze_payload(baseline, followup)
            return store.insert('retests', {**payload.model_dump(), 'task_id': task_id, 'brand_id': obj['brand_id'],
                                'result': result, 'created_at': now()}, conn)

    @app.get('/api/facts')
    def facts(brand_id: str | None = None):
        return listing('facts', brand_id)

    @app.get('/api/fact-candidates')
    def fact_candidates(brand_id: str | None = None, status: str = 'pending'):
        if status not in ('pending', 'accepted', 'rejected', 'all'):
            raise ValueError('事实候选状态无效')
        rows = listing('fact_candidates', brand_id)
        return rows if status == 'all' else [row for row in rows if row['status'] == status]

    @app.post('/api/fact-candidates/scan')
    def scan_fact_candidates(payload: FactCandidateScanRequest):
        if demo:
            raise ValueError('演示模式不允许扫描真实知识库或 Skill 资料')
        result = scan_fact_source_candidates(payload.brand_id)
        created = 0
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            for candidate in result['candidates']:
                saved = conn.execute(
                    'INSERT OR IGNORE INTO fact_candidates '
                    '(id,brand_id,subject,claim,source_path,source_excerpt,source_hash,line_start,line_end,source_kind,status,created_at,extra) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (candidate['id'], candidate['brand_id'], candidate.get('subject'), candidate['claim'],
                     candidate['source_path'], candidate['source_excerpt'], candidate['source_hash'],
                     candidate['line_start'], candidate['line_end'], candidate['source_kind'], 'pending', now(), '{}'),
                )
                created += saved.rowcount
        return {'created': created, 'candidates': len(result['candidates']), 'errors': result['errors']}

    @app.post('/api/fact-candidates/{candidate_id}/accept')
    def accept_fact_candidate(candidate_id: str, payload: FactCandidateAcceptRequest | None = None):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            if not row:
                raise HTTPException(404, '未找到事实候选')
            if row['status'] == 'accepted' and row.get('result_fact_id'):
                return {'candidate': row, 'fact': store.decode(conn.execute('SELECT * FROM facts WHERE id=?', (row['result_fact_id'],)).fetchone())}
            if row['status'] != 'pending':
                raise ValueError('仅待审核的事实候选可以接受')
            values = payload.model_dump(exclude_none=True) if payload else {}
            claim = (values.get('claim') or row['claim']).strip()
            if not claim:
                raise ValueError('事实陈述不能为空')
            source_note = f"本地资料：{row['source_path']}（第 {row['line_start']}-{row['line_end']} 行）；请对照原文核验。"
            fact = store.insert('facts', {
                'brand_id': row['brand_id'], 'subject': values.get('subject', row.get('subject')),
                'claim': claim, 'source_note': source_note, 'status': 'draft', 'created_at': now(),
                'extra': {'source_candidate_id': row['id'], 'source_path': row['source_path'],
                          'source_excerpt': row['source_excerpt'], 'source_hash': row['source_hash'],
                          'line_start': row['line_start'], 'line_end': row['line_end'],
                          'source_kind': row['source_kind']},
            }, conn)
            conn.execute("UPDATE fact_candidates SET status='accepted',reviewed_at=?,result_fact_id=? WHERE id=? AND status='pending'",
                         (now(), fact['id'], candidate_id))
            candidate = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            return {'candidate': candidate, 'fact': fact}

    @app.post('/api/fact-candidates/{candidate_id}/reject')
    def reject_fact_candidate(candidate_id: str):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row = store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())
            if not row:
                raise HTTPException(404, '未找到事实候选')
            if row['status'] == 'rejected':
                return row
            if row['status'] != 'pending':
                raise ValueError('仅待审核的事实候选可以拒绝')
            conn.execute("UPDATE fact_candidates SET status='rejected',reviewed_at=? WHERE id=? AND status='pending'",
                         (now(), candidate_id))
            return store.decode(conn.execute('SELECT * FROM fact_candidates WHERE id=?', (candidate_id,)).fetchone())

    @app.post('/api/facts')
    def create_fact(payload: FactRequest):
        if payload.status == 'verified' and not (payload.source_url or payload.source_note):
            raise ValueError('已核验事实必须带来源链接或核验凭证说明')
        return store.insert('facts', {**payload.model_dump(), 'created_at': now()})

    @app.get('/api/assets')
    def assets(brand_id: str | None = None):
        return listing('assets', brand_id)

    @app.post('/api/assets')
    def create_asset(payload: AssetRequest):
        obj = payload.model_dump()
        obj['updated_at'] = obj['updated_at'] or now()
        return store.insert('assets', obj)

    @app.post('/api/import')
    def import_history(payload: ImportRequest):
        """History import is a maintenance write and cannot run inside the service.

        The API process holds ``server.lock`` and a worker may be running, so the
        import cannot take the maintenance exclusion it needs. Refusing here keeps
        a partial import from interleaving with API or worker writes; use the CLI
        (``scripts/workbench.py import``) with the service stopped.
        """
        if demo:
            raise ValueError('演示模式不允许导入正式历史；请在正式工作台导入真实导出文件')
        raise HTTPException(
            409,
            '导入属于维护写入，服务运行期间不允许执行；'
            '请先停止工作台，再用 python scripts/workbench.py import 导入',
        )

    @app.get('/api/import/quarantine')
    def quarantine():
        return listing('import_quarantine')

    @app.get('/api/sync')
    def sync(brand_id: str | None = None):
        rows = listing('observations', brand_id)
        return [{'id': r['id'], 'brand_id': r['brand_id'], 'sync_status': r['sync_status'], 'sync_error': r['sync_error'],
                 'attempts': listing('sync_attempts', observation_id=r['id'])} for r in rows]

    def update_record(conn, table, record_id, fields, extra=None):
        values = dict(fields)
        if extra is not None:
            values['extra'] = dumps(extra)
        conn.execute(f'UPDATE {table} SET ' + ','.join(f'{key}=?' for key in values) + ' WHERE id=?', [*values.values(), record_id])
        return store.decode(conn.execute(f'SELECT * FROM {table} WHERE id=?', (record_id,)).fetchone())

    def invalidate(conn, predicate, reason):
        store.invalidate_tasks(conn, predicate, reason)

    @app.post('/api/tasks/{task_id}/plan')
    def plan_task(task_id: str, payload: TaskPlanRequest):
        require('tasks', task_id)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            obj = store.decode(conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
            if obj['version'] != payload.version:
                raise ConflictError('任务版本已变化，请刷新后重新编辑')
            if obj['status'] not in ('pending_review', 'blocked', 'deferred'):
                raise ValueError('仅待审核或已阻塞任务可修改任务包')
            for fid in payload.required_fact_ids:
                fact = require('facts', fid)
                if fact['brand_id'] != obj['brand_id']:
                    raise ValueError('任务事实必须属于同一品牌')
            import json
            extra = json.loads(conn.execute('SELECT extra FROM tasks WHERE id=?', (task_id,)).fetchone()['extra'])
            # Partial plan edits must retain the content Brief created from an approved strategy.
            extra.update(payload.model_dump(exclude={'version'}, exclude_none=True))
            extra.pop('approval_snapshot', None)
            merged = {**obj, **extra}
            version = obj['version'] + 1
            result = update_record(conn, 'tasks', task_id, {'status': 'pending_review', 'approved_version': None,
                        'version': version, 'updated_at': now(), 'fact_gate': fact_gate(store, merged)}, extra)
            store.insert('task_events', {'task_id': task_id, 'from_status': obj['status'], 'to_status': 'pending_review',
                         'reason': '更新任务事实锚点与 Writer 计划，需按新版本审核', 'version': version, 'created_at': now()}, conn)
            return result

    @app.post('/api/facts/{fact_id}/update')
    def update_fact(fact_id: str, payload: FactRequest):
        old = require('facts', fact_id)
        if old['brand_id'] != payload.brand_id:
            raise ValueError('事实不能更换所属品牌')
        if payload.status == 'verified' and not (payload.source_url or payload.source_note):
            raise ValueError('已核验事实必须带凭证')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            result = update_record(conn, 'facts', fact_id, payload.model_dump())
            invalidate(conn, lambda t: fact_id in t.get('required_fact_ids', []), '任务引用的事实已修改，须重新核验并审核')
            return result

    @app.post('/api/assets/{asset_id}/update')
    def update_asset(asset_id: str, payload: AssetRequest):
        old = require('assets', asset_id)
        if old['brand_id'] != payload.brand_id:
            raise ValueError('内容资产不能更换所属品牌')
        obj = payload.model_dump()
        obj['updated_at'] = obj['updated_at'] or now()
        review_due = obj.pop('review_due')
        metadata = {key: value for key, value in payload.model_dump(exclude_unset=True).items()
                    if key in {'topic', 'user_questions', 'key_information', 'content_version', 'source_ownership',
                               'version_group', 'reviewed_fact_ids', 'geo_citable', 'publications'}}
        for key in ('topic', 'user_questions', 'key_information', 'content_version', 'source_ownership',
                    'version_group', 'reviewed_fact_ids', 'geo_citable', 'publications'):
            obj.pop(key, None)
        with store.connect() as conn:
            import json
            extra = json.loads(conn.execute('SELECT extra FROM assets WHERE id=?', (asset_id,)).fetchone()['extra'])
            extra['review_due'] = review_due
            extra.update(metadata)
            return update_record(conn, 'assets', asset_id, obj, extra)

    @app.post('/api/observations/{observation_id}/review')
    def review_observation(observation_id: str, payload: ObservationReview):
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            import json
            observation_row = conn.execute(
                'SELECT * FROM observations WHERE id=?', (observation_id,)
            ).fetchone()
            if observation_row is None:
                raise HTTPException(404, '未找到观测')
            obs = store.decode(observation_row)
            fact_conflicts = []
            fact_fingerprints_by_id = {}
            for conflict in payload.fact_conflicts:
                fact_id = conflict.get('fact_id')
                claim = conflict.get('claim')
                if not fact_id or not claim:
                    raise ValueError('事实冲突必须包含 fact_id 和回答中的冲突 claim')
                fact_row = conn.execute(
                    'SELECT * FROM facts WHERE id=?', (fact_id,)
                ).fetchone()
                if fact_row is None:
                    raise HTTPException(404, '未找到冲突关联事实')
                fact = store.decode(fact_row)
                if fact['brand_id'] != obs['brand_id'] or not fact_is_current(fact):
                    raise ValueError('冲突依据必须是同品牌已核验事实')
                if claim not in (obs.get('answer') or ''):
                    raise ValueError('冲突句必须来自该观测原始回答')
                fact_conflicts.append({'fact_id': fact_id, 'claim': claim})
                fact_fingerprints_by_id[fact_id] = fact_review_fingerprint(fact)
            fact_fingerprints = [
                fact_fingerprints_by_id[fact_id]
                for fact_id in sorted(fact_fingerprints_by_id)
            ]
            review_data = payload.model_dump(exclude={'reason'})
            review_data['fact_conflicts'] = fact_conflicts
            extra = json.loads(observation_row['extra'])
            extra.update(review_data)
            extra.setdefault('review_history', []).append({
                **payload.model_dump(),
                'fact_conflicts': fact_conflicts,
                'fact_fingerprints': fact_fingerprints,
                'reviewed_at': now(),
            })
            update_record(conn, 'observations', observation_id, {}, extra)
            ids = {row['id'] for row in conn.execute('SELECT id FROM diagnoses WHERE observation_id=?', (observation_id,))}
            invalidate(conn, lambda t: t['diagnosis_id'] in ids, '原始观测的人工核验标记已更新，需重新审核')
        run_diagnostics(store, obs['brand_id'], include_mock=demo)
        return observation(observation_id)

    @app.post('/api/evidence/{evidence_id}/review')
    def review_evidence(evidence_id: str, payload: EvidenceReview):
        item = require('evidence', evidence_id)
        obs = require('observations', item['observation_id'])
        quote = payload.quote if payload.quote is not None else item.get('quote')
        if payload.answer_quote and payload.answer_quote not in (obs.get('answer') or ''):
            raise ValueError('回答引用片段必须逐字出现在原始回答中')
        if payload.kind == 'citation' and (not payload.answer_quote or not quote or not item.get('url')):
            raise ValueError('确认真实引用须同时记录原始URL、来源片段和回答中的引用片段')
        if payload.verification_status == 'verified' and (not quote or not item.get('url')):
            raise ValueError('已核验来源须提供原始链接及支持主张的引用片段')
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            import json
            extra = json.loads(conn.execute('SELECT extra FROM evidence WHERE id=?', (evidence_id,)).fetchone()['extra'])
            extra.setdefault('review_history', []).append({**payload.model_dump(), 'reviewed_at': now(), 'confirmation_method': 'manual'})
            if payload.source_ownership is not None:
                extra['source_ownership'] = payload.source_ownership
            if payload.answer_quote:
                extra['answer_quote'] = payload.answer_quote
            extra['confirmation_method'] = 'manual'
            result = update_record(conn, 'evidence', evidence_id, {'verification_status': payload.verification_status, 'quote': quote, 'kind': payload.kind or item['kind']}, extra)
            ids = {row['id'] for row in conn.execute('SELECT id FROM diagnoses WHERE observation_id=?', (item['observation_id'],))}
            invalidate(conn, lambda t: t['diagnosis_id'] in ids, '来源核验结果已更新，需重新审核')
        run_diagnostics(store, obs['brand_id'], include_mock=demo)
        return result

    # ------------------------------------------------------- Stage C domain API
    # TargetAudience / UserIntent and versioned Intent-Question mapping. Field
    # translation lives in AudienceIntentService; no existing route changes.
    stage_c = AudienceIntentService(store)

    @app.exception_handler(RecordNotFound)
    async def stage_c_not_found_handler(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=404)

    @app.get('/api/audiences')
    def list_audiences(
        brand_id: Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)] = None,
        limit: Annotated[int, WithJsonSchema(LIMIT_JSON_SCHEMA)] = 50,
        cursor: Annotated[str | None, WithJsonSchema(CURSOR_JSON_SCHEMA)] = None,
    ):
        return stage_c.list_audiences(brand_id=brand_id, limit=limit, cursor=cursor)

    @app.post('/api/audiences', status_code=201)
    def create_audience(payload: AudienceCreate):
        return stage_c.create_audience(payload.model_dump())

    @app.get('/api/audiences/{audience_id}')
    def get_audience(audience_id: str):
        return stage_c.get_audience(audience_id)

    @app.patch('/api/audiences/{audience_id}')
    def update_audience(audience_id: str, payload: AudienceUpdate):
        # exclude_unset keeps PATCH partial: Create-DTO defaults must never be
        # written back over stored values.
        return stage_c.update_audience(audience_id, payload.model_dump(exclude_unset=True))

    @app.get('/api/intents')
    def list_intents(
        brand_id: Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)] = None,
        limit: Annotated[int, WithJsonSchema(LIMIT_JSON_SCHEMA)] = 50,
        cursor: Annotated[str | None, WithJsonSchema(CURSOR_JSON_SCHEMA)] = None,
    ):
        return stage_c.list_intents(brand_id=brand_id, limit=limit, cursor=cursor)

    @app.post('/api/intents', status_code=201)
    def create_intent(payload: IntentCreate):
        return stage_c.create_intent(payload.model_dump())

    @app.get('/api/intents/{intent_id}')
    def get_intent(intent_id: str):
        return stage_c.get_intent(intent_id)

    @app.patch('/api/intents/{intent_id}')
    def update_intent(intent_id: str, payload: IntentUpdate):
        return stage_c.update_intent(intent_id, payload.model_dump(exclude_unset=True))

    @app.post('/api/intents/{intent_id}/questions', status_code=201)
    def link_question_to_intent(intent_id: str, payload: IntentQuestionLinkCreate):
        return stage_c.link_question(intent_id, payload.model_dump())

    @app.delete('/api/intents/{intent_id}/questions/{question_id}', status_code=204)
    def unlink_question_from_intent(intent_id: str, question_id: str):
        stage_c.unlink_question(intent_id, question_id)

    # ------------------------------------------------  Stage D: OptimizationUnit

    stage_d = OptimizationService(store, 'demo' if demo else 'real')

    def stage_d_get(unit_id: str, brand_id: str | None = None):
        with store.read_connection() as conn:
            return stage_d.detail(conn, unit_id, brand_id)

    def stage_d_guard(call):
        try:
            return call()
        except UnitNotFound as exc:
            raise HTTPException(404, '未找到记录') from exc
        except OptimizationError as exc:
            return JSONResponse({'detail': str(exc), 'reason_code': exc.reason_code}, status_code=422)

    @app.get('/api/optimization-units')
    def list_units(
        brand_id: Annotated[BrandId | None, WithJsonSchema(BRAND_ID_JSON_SCHEMA)] = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ):
        return stage_d_guard(lambda: stage_d.list_units(brand_id, status, min(limit, 200), max(offset, 0)))

    @app.post('/api/optimization-units', status_code=201)
    def create_unit(payload: OptimizationUnitCreate):
        return stage_d_guard(lambda: stage_d.create_unit(payload))

    @app.get('/api/optimization-units/{unit_id}')
    def get_unit(unit_id: str):
        return stage_d_guard(lambda: stage_d_get(unit_id))

    @app.patch('/api/optimization-units/{unit_id}')
    def patch_unit(unit_id: str, payload: OptimizationUnitUpdate):
        return stage_d_guard(lambda: stage_d.patch_unit(unit_id, payload))

    @app.post('/api/optimization-units/{unit_id}/transition')
    def transition_unit(unit_id: str, payload: UnitTransition):
        return stage_d_guard(lambda: stage_d.transition(unit_id, payload))

    @app.get('/api/optimization-units/{unit_id}/timeline')
    def unit_timeline(unit_id: str, limit: int = 100, before_seq: int | None = None):
        return stage_d_guard(lambda: stage_d.timeline(unit_id, None, min(limit, 200), before_seq))

    @app.post('/api/optimization-units/{unit_id}/questions/{question_id}/review')
    def review_unit_question(unit_id: str, question_id: str, payload: QuestionScopeReviewRequest):
        return stage_d_guard(lambda: stage_d.review_question(unit_id, question_id, payload))

    @app.post('/api/optimization-units/{unit_id}/intents')
    def link_unit_intent(unit_id: str, payload: IntentLinkRequest):
        return stage_d_guard(lambda: stage_d.link_intent(unit_id, payload))

    @app.delete('/api/optimization-units/{unit_id}/intents/{intent_id}', status_code=204)
    def unlink_unit_intent(unit_id: str, intent_id: str, expected_version: int,
                           actor_label: str):
        return stage_d_guard(lambda: stage_d.unlink_intent(unit_id, intent_id,
                                                           expected_version, actor_label))

    @app.post('/api/optimization-units/{unit_id}/tasks')
    def link_unit_task(unit_id: str, payload: TaskAssociationRequest):
        return stage_d_guard(lambda: stage_d.link_task(unit_id, payload))

    @app.delete('/api/optimization-units/{unit_id}/tasks/{task_id}', status_code=204)
    def unlink_unit_task(unit_id: str, task_id: str, expected_version: int,
                         actor_label: str):
        return stage_d_guard(lambda: stage_d.unlink_task(unit_id, task_id,
                                                         expected_version, actor_label))

    return app
