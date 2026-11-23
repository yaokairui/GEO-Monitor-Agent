"""Durable monitoring execution. No browser, network or collection on construction."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from rich.console import Console

from collectors import SUPPORTED_PLATFORMS
from collectors.base import CollectResult
from config.settings import PROJECT_ROOT
from core.discovery_config_fingerprint import (
    UNKNOWN_CONFIG_FINGERPRINT,
    fingerprint_effective_config,
)
from core.evaluator import answer_body
from core.discovery_metrics_registry import (
    DiscoveryMetricsRegistryError,
    load_discovery_metrics_registry,
)
from core.execution_lock import ExecutionBusy, ExecutionLock
from core.pipeline import GeoMonitorPipeline, PromptRecord
from workbench.store import Store, dumps, new_id, now

API_PLATFORMS = ('DeepSeek', '豆包', 'Kimi')
BRAND_NAMES = {'hongdetang': '弘德堂', 'hepu': '赫璞HEPU', 'mediste': '美华康辰'}
DEFAULT_DATABASE = PROJECT_ROOT / 'data' / 'workbench' / 'geo.db'
DISCOVERY_SAMPLING_RULE_VERSION = 'c3c0-v1'


def _utc_datetime(value, context):
    if isinstance(value, str):
        try:
            timestamp = value[:-1] + '+00:00' if value.endswith('Z') else value
            value = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise ValueError(f'{context} 须为带时区的 ISO 8601 时间') from exc
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError(f'{context} 须明确包含时区')
    return value.astimezone(UTC)


def _timestamp_in_window(value, start_at, end_at):
    try:
        captured = _utc_datetime(value, 'collected_at')
    except ValueError:
        return False
    return start_at <= captured < end_at


def _release_snapshot_digest(brand_id, release_type, version, payload):
    envelope = {
        'schema_version': 1,
        'brand_id': brand_id,
        'release_type': release_type,
        'version': version,
        'snapshot': payload,
    }
    canonical = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    return hashlib.sha256(canonical).hexdigest()


def _frozen_release_identity_valid(window, plan):
    geo_snapshot = plan.get('geo_core_snapshot')
    alias_snapshot = plan.get('alias_snapshot')
    alias_digest = plan.get('alias_digest')
    return bool(
        plan.get('schema_version') == 1
        and plan.get('geo_core_version') == window['geo_core_version']
        and plan.get('member_set_digest') == window['member_set_digest']
        and plan.get('alias_version') == window['alias_version']
        and isinstance(geo_snapshot, dict)
        and plan.get('members') == geo_snapshot.get('members')
        and _release_snapshot_digest(
            window['brand_id'], 'geo_core', window['geo_core_version'], geo_snapshot
        ) == window['member_set_digest']
        and isinstance(alias_snapshot, dict)
        and isinstance(alias_snapshot.get('aliases'), list)
        and alias_digest
        and _release_snapshot_digest(
            window['brand_id'], 'alias', window['alias_version'], alias_snapshot
        ) == alias_digest
    )


def _frozen_position_identity_valid(window, plan, slots):
    """Prove that frozen assignments and persisted slots describe the same release positions."""
    if not isinstance(plan, dict) or not isinstance(slots, (list, tuple)):
        return False
    geo_snapshot = plan.get('geo_core_snapshot')
    members = geo_snapshot.get('members') if isinstance(geo_snapshot, dict) else None
    assignments = plan.get('platform_channel_assignments')
    if not isinstance(members, list) or not isinstance(assignments, list):
        return False

    expected = {}
    for member in members:
        if not isinstance(member, dict):
            return False
        question_id = member.get('question_id')
        question_version = member.get('question_version')
        question_type = member.get('question_type')
        platforms = member.get('applicable_platforms')
        if (not isinstance(question_id, str) or not question_id
                or question_version is None or not str(question_version)
                or not isinstance(question_type, str) or not question_type
                or not isinstance(platforms, list)):
            return False
        for platform in platforms:
            if not isinstance(platform, str) or not platform:
                return False
            key = (question_id, str(question_version), platform)
            if key in expected:
                return False
            expected[key] = question_type

    fingerprint_pattern = re.compile(r'^sha256:v1:[0-9a-f]{64}$')
    assignment_by_position = {}
    for assignment in assignments:
        if not isinstance(assignment, dict):
            return False
        question_id = assignment.get('question_id')
        question_version = assignment.get('question_version')
        question_type = assignment.get('question_type')
        platform = assignment.get('platform')
        channel = assignment.get('channel')
        fingerprint = assignment.get('expected_config_fingerprint')
        if (not isinstance(question_id, str) or not question_id
                or question_version is None or not str(question_version)
                or not isinstance(question_type, str) or not question_type
                or not isinstance(platform, str) or not platform
                or channel not in (None, 'api', 'web')
                or not isinstance(fingerprint, str)
                or (fingerprint != UNKNOWN_CONFIG_FINGERPRINT
                    and not fingerprint_pattern.fullmatch(fingerprint))):
            return False
        key = (question_id, str(question_version), platform)
        if key in assignment_by_position or expected.get(key) != question_type:
            return False
        assignment_by_position[key] = assignment
    if assignment_by_position.keys() != expected.keys():
        return False

    slots_by_position = {}
    for slot in slots:
        question_id = slot['question_id']
        question_version = str(slot['question_version'])
        question_type = slot['question_type']
        platform = slot['platform']
        key = (question_id, question_version, platform)
        assignment = assignment_by_position.get(key)
        if (key in slots_by_position or assignment is None
                or slot['sample_ordinal'] != 0
                or question_type != assignment['question_type']
                or slot['expected_channel'] != assignment['channel']
                or slot['expected_config_fingerprint'] != assignment['expected_config_fingerprint']
                or slot['alias_version'] != window['alias_version']):
            return False
        slots_by_position[key] = slot
    return slots_by_position.keys() == expected.keys()


def _discovery_execution_identity(store, job):
    """Prove which frozen release context the worker used for this job."""
    snapshot = job.get('discovery_snapshot') or {}
    with store.read_connection() as conn:
        row = conn.execute(
            """SELECT s.question_id,s.question_version,s.question_type,s.platform,
                      s.window_id,w.brand_id,w.geo_core_version,w.member_set_digest,w.alias_version,
                      w.plan_snapshot
               FROM discovery_slot_attempts a
               JOIN discovery_slots s ON s.id=a.slot_id
               JOIN discovery_windows w ON w.id=s.window_id
               WHERE a.job_id=?""",
            (job['id'],),
        ).fetchone()
        if row is not None:
            window_row = conn.execute(
                'SELECT * FROM discovery_windows WHERE id=?', (row['window_id'],)
            ).fetchone()
            frozen_slots = conn.execute(
                'SELECT * FROM discovery_slots WHERE window_id=?', (row['window_id'],)
            ).fetchall()
    if row is None:
        return None
    plan = row['plan_snapshot'] if isinstance(row['plan_snapshot'], dict) else json.loads(row['plan_snapshot'])
    members = plan.get('members') or []
    alias_digest = plan.get('alias_digest')
    frozen_window = {
        'brand_id': row['brand_id'], 'geo_core_version': row['geo_core_version'],
        'member_set_digest': row['member_set_digest'], 'alias_version': row['alias_version'],
    }
    member_matches = any(
        isinstance(member, dict)
        and member.get('question_id') == row['question_id']
        and str(member.get('question_version')) == str(row['question_version'])
        and member.get('question_type') == row['question_type']
        and row['platform'] in (member.get('applicable_platforms') or [])
        for member in members
    )
    if (
        snapshot.get('discovery_binding_status') != 'bound'
        or not _frozen_release_identity_valid(frozen_window, plan)
        or not _frozen_position_identity_valid(window_row, plan, frozen_slots)
        or snapshot.get('question_type') != row['question_type']
        or snapshot.get('geo_core_version') != row['geo_core_version']
        or snapshot.get('alias_version') != row['alias_version']
        or not alias_digest
        or not member_matches
        or job.get('brand_id') != row['brand_id']
        or job.get('question_id') != row['question_id']
        or str(job.get('question_version')) != row['question_version']
        or job.get('platform') != row['platform']
    ):
        return None
    return {
        'alias_version': f"{row['alias_version']}:{alias_digest}",
        'release_version': f"{row['geo_core_version']}:{row['member_set_digest']}",
    }


def _job_lineage(conn, job_id):
    """Read one job's lineage columns; unusable JSON is treated as unknown.

    ``json_extract`` raises ``OperationalError`` on malformed JSON, which would
    abort the whole window-closing or comparison flow. ``json_valid`` keeps the
    read safe and an invalid payload resolves to "cannot verify" instead of an
    empty object that would look legitimate.
    """
    row = conn.execute(
        """SELECT id,batch_id,brand_id,question_id,question_version,platform,channel,
                  json_valid(extra) AS extra_valid,
                  CASE WHEN json_valid(extra)
                       THEN json_extract(extra,'$.retry_of_job_id') END AS retry_of_job_id
           FROM jobs WHERE id=?""",
        (job_id,),
    ).fetchone()
    if row is None or not row['extra_valid']:
        return None
    retry_of = row['retry_of_job_id']
    if retry_of is not None and not isinstance(retry_of, str):
        return None
    return row


def _retry_batch_lineage(conn, batch_id):
    """Read a batch's retry parent; unusable JSON is treated as unknown."""
    row = conn.execute(
        """SELECT id,json_valid(extra) AS extra_valid,
                  CASE WHEN json_valid(extra)
                       THEN json_extract(extra,'$.parent_batch_id') END AS parent_batch_id
           FROM batches WHERE id=?""",
        (batch_id,),
    ).fetchone()
    if row is None or not row['extra_valid']:
        return None
    parent = row['parent_batch_id']
    if parent is not None and not isinstance(parent, str):
        return None
    return row


def _attempt_slot_for_job(conn, job_id):
    """Return the single slot a job is linked to, or None when ambiguous/absent."""
    rows = conn.execute(
        'SELECT slot_id FROM discovery_slot_attempts WHERE job_id=?', (job_id,)
    ).fetchall()
    slot_ids = {row['slot_id'] for row in rows if row['slot_id']}
    if len(slot_ids) != 1:
        return None
    return slot_ids.pop()


def _slot_belongs_to_window(conn, slot_id, window_id):
    return conn.execute(
        'SELECT 1 FROM discovery_slots WHERE id=? AND window_id=?', (slot_id, window_id)
    ).fetchone() is not None


def _discovery_job_in_window_batch(conn, job_id, window_batch_id, slot_id, window_id):
    """Accept a job from the frozen batch, or exactly one fully linked retry hop.

    A retry is accepted only when every layer agrees:

    1. the job's own batch is a retry batch whose ``parent_batch_id`` is the
       frozen batch (a missing or unreadable batch rejects);
    2. ``retry_of_job_id`` points at a job that belongs to the frozen batch;
    3. that parent job is itself not a retry;
    4. both jobs resolve to the same ``discovery_slot_attempts.slot_id``, and that
       slot is the one under evaluation and belongs to this window;
    5. brand, question, question version, platform and channel match between the
       two jobs.

    A job that already belongs to the frozen batch must not carry a retry pointer.
    Any unreadable ``extra`` payload, missing attempt or ambiguous slot link is
    rejected so coverage and compare fail closed.
    """
    if not job_id:
        return False
    job = _job_lineage(conn, job_id)
    if job is None:
        return False
    if job['batch_id'] == window_batch_id:
        return not job['retry_of_job_id']

    parent_job_id = job['retry_of_job_id']
    if not parent_job_id:
        return False
    retry_batch = _retry_batch_lineage(conn, job['batch_id'])
    if retry_batch is None or retry_batch['parent_batch_id'] != window_batch_id:
        return False
    parent_job = _job_lineage(conn, parent_job_id)
    if parent_job is None or parent_job['batch_id'] != window_batch_id:
        return False
    if parent_job['retry_of_job_id']:
        return False

    job_slot_id = _attempt_slot_for_job(conn, job_id)
    parent_slot_id = _attempt_slot_for_job(conn, parent_job_id)
    if job_slot_id is None or parent_slot_id is None:
        return False
    if job_slot_id != parent_slot_id or job_slot_id != slot_id:
        return False
    if not _slot_belongs_to_window(conn, job_slot_id, window_id):
        return False

    return not (
        job['brand_id'] != parent_job['brand_id']
        or job['question_id'] != parent_job['question_id']
        or str(job['question_version']) != str(parent_job['question_version'])
        or job['platform'] != parent_job['platform']
        or job['channel'] != parent_job['channel']
    )


def _discovery_slot_result(conn, window, slot, slots=None):
    batch = conn.execute(
        'SELECT is_mock FROM batches WHERE id=?', (window['batch_id'],)
    ).fetchone()
    if batch is None:
        return 'unknown', 'window_batch_missing', 0
    expected_mock = bool(batch['is_mock'])
    attempts = conn.execute(
        """SELECT a.id AS attempt_id,a.job_id,a.observation_id,a.status AS attempt_status,
                  a.actual_question_id,a.actual_question_version,a.actual_platform,a.actual_channel,
                  a.actual_config_fingerprint,a.actual_alias_version,a.actual_release_version,
                  j.status AS job_status,
                  j.id AS linked_job_id,j.batch_id AS linked_batch_id,
                  j.brand_id AS linked_brand_id,j.question_id AS linked_question_id,
                  j.question_version AS linked_question_version,
                  j.platform AS linked_platform,j.channel AS linked_channel,
                  j.observation_id AS linked_observation_id,
                  COALESCE(a.observation_id,j.observation_id) AS resolved_observation_id
           FROM discovery_slot_attempts a LEFT JOIN jobs j ON j.id=a.job_id
           WHERE a.slot_id=? ORDER BY a.attempt_ordinal""",
        (slot['id'],),
    ).fetchall()
    observations = []
    seen_ids = set()
    lineage_conflict = False
    for attempt in attempts:
        if (
            attempt['observation_id']
            and attempt['linked_observation_id']
            and attempt['observation_id'] != attempt['linked_observation_id']
        ):
            lineage_conflict = True
        observation_id = attempt['resolved_observation_id']
        if not observation_id or observation_id in seen_ids:
            continue
        seen_ids.add(observation_id)
        row = conn.execute('SELECT * FROM observations WHERE id=?', (observation_id,)).fetchone()
        if row is not None:
            observations.append((attempt, Store.decode(row)))

    if slot['status'] == 'unscheduled':
        return 'unscheduled', slot['reason_code'] or 'not_scheduled', len(observations)
    plan = window['plan_snapshot'] if isinstance(window['plan_snapshot'], dict) else json.loads(window['plan_snapshot'])
    if not _frozen_release_identity_valid(window, plan):
        return 'unknown', 'frozen_release_snapshot_mismatch', len(observations)
    if slots is None:
        slots = conn.execute(
            'SELECT * FROM discovery_slots WHERE window_id=?', (window['id'],)
        ).fetchall()
    if not _frozen_position_identity_valid(window, plan, slots):
        return 'unknown', 'frozen_position_identity_mismatch', len(observations)
    if lineage_conflict:
        return 'unknown', 'observation_lineage_conflict', len(observations)
    successful_looking = [
        (attempt, obs) for attempt, obs in observations
        if obs.get('status') in ('completed', 'success')
        and isinstance(obs.get('answer'), str)
        and bool(answer_body(obs['answer']))
    ]
    if len(successful_looking) > 1:
        return 'duplicate', 'multiple_success_observations', len(observations)
    if not observations:
        if any(row['job_status'] in ('queued', 'running') for row in attempts if row['job_id']):
            return 'incomplete', 'job_not_finished', 0
        return 'missing', 'no_observation', 0
    if not successful_looking:
        return 'failed', 'no_successful_observation', len(observations)

    attempt, observation = successful_looking[0]
    if (
        not attempt['job_id']
        or attempt['linked_job_id'] != attempt['job_id']
        or attempt['attempt_status'] not in ('successful', 'completed', 'success')
        or attempt['job_status'] not in ('completed', 'success')
    ):
        return 'unknown', 'job_lineage_missing', len(observations)
    if not _discovery_job_in_window_batch(
        conn, attempt['job_id'], window['batch_id'], slot['id'], window['id']
    ):
        return 'unknown', 'job_scope_mismatch', len(observations)
    if (
        attempt['linked_brand_id'] != window['brand_id']
        or attempt['linked_question_id'] != slot['question_id']
        or str(attempt['linked_question_version']) != str(slot['question_version'])
        or attempt['linked_platform'] != slot['platform']
        or attempt['actual_question_id'] != slot['question_id']
        or str(attempt['actual_question_version']) != str(slot['question_version'])
        or attempt['actual_platform'] != slot['platform']
        or attempt['actual_channel'] != slot['expected_channel']
        or not slot['expected_channel']
        or attempt['linked_channel'] != slot['expected_channel']
    ):
        return 'unknown', 'job_scope_mismatch', len(observations)
    if observation.get('brand_id') != window['brand_id']:
        return 'unknown', 'brand_mismatch', len(observations)
    if (
        observation.get('batch_id') != attempt['linked_batch_id']
        or observation.get('job_id') != attempt['job_id']
    ):
        return 'unknown', 'observation_lineage_mismatch', len(observations)
    if observation.get('is_mock') is not expected_mock:
        return 'unknown', 'observation_environment_mismatch', len(observations)
    if (observation.get('question_id') != slot['question_id']
            or str(observation.get('question_version')) != str(slot['question_version'])
            or observation.get('question_type') != slot['question_type']):
        return 'unknown', 'question_identity_mismatch', len(observations)
    if observation.get('platform') != slot['platform']:
        return 'unknown', 'platform_mismatch', len(observations)
    if not slot['expected_channel'] or observation.get('channel') != slot['expected_channel']:
        return 'unknown', 'channel_mismatch_or_unknown', len(observations)
    actual_fingerprint = attempt['actual_config_fingerprint']
    if (not slot['expected_config_fingerprint'] or slot['expected_config_fingerprint'] == UNKNOWN_CONFIG_FINGERPRINT
            or not actual_fingerprint or actual_fingerprint == UNKNOWN_CONFIG_FINGERPRINT):
        return 'unknown', 'effective_config_unknown', len(observations)
    if actual_fingerprint != slot['expected_config_fingerprint']:
        return 'unknown', 'effective_config_mismatch', len(observations)
    if observation.get('effective_config_fingerprint') != actual_fingerprint:
        return 'unknown', 'observation_config_mismatch', len(observations)
    if (
        observation.get('geo_core_version') != window['geo_core_version']
        or observation.get('alias_version') != slot['alias_version']
        or observation.get('discovery_binding_status') != 'bound'
    ):
        return 'unknown', 'observation_release_identity_mismatch', len(observations)
    expected_alias = f"{slot['alias_version']}:{plan.get('alias_digest')}"
    expected_release = f"{window['geo_core_version']}:{window['member_set_digest']}"
    if not attempt['actual_alias_version'] or attempt['actual_alias_version'] != expected_alias:
        return 'unknown', 'actual_alias_version_missing_or_mismatched', len(observations)
    if not attempt['actual_release_version'] or attempt['actual_release_version'] != expected_release:
        return 'unknown', 'actual_release_version_missing_or_mismatched', len(observations)
    execution_identity = observation.get('discovery_execution_identity')
    if (
        not isinstance(execution_identity, dict)
        or execution_identity.get('alias_version') != attempt['actual_alias_version']
        or execution_identity.get('release_version') != attempt['actual_release_version']
    ):
        return 'unknown', 'observation_execution_identity_mismatch', len(observations)
    try:
        plan = window['plan_snapshot'] if isinstance(window['plan_snapshot'], dict) else json.loads(window['plan_snapshot'])
        aliases = plan['alias_snapshot']['aliases']
        from core.discovery_brand_matching import BrandAliasSet, matches_brand_mention
        alias_set = BrandAliasSet(
            brand_id=window['brand_id'], version=slot['alias_version'],
            aliases=tuple(item['value'] for item in aliases),
        )
        # Run the matcher against the frozen, validated alias release; do not
        # treat the version copied into observation.extra as observed evidence.
        matches_brand_mention(
            observation.get('answer'), alias_set,
            brand_id=window['brand_id'], alias_version=slot['alias_version'],
        )
    except (KeyError, TypeError, ValueError):
        return 'unknown', 'alias_release_unavailable', len(observations)
    start_at = _utc_datetime(window['start_at'], 'start_at')
    end_at = _utc_datetime(window['end_at'], 'end_at')
    if not _timestamp_in_window(observation.get('collected_at'), start_at, end_at):
        return 'unknown', 'observation_outside_window', len(observations)
    return 'successful', None, len(observations)


def _discovery_coverage(conn, window, at=None):
    if window['status'] == 'closed' and window['coverage_snapshot']:
        snapshot = window['coverage_snapshot']
        result = snapshot if isinstance(snapshot, dict) else json.loads(snapshot)
        return {**result, 'close_due': False, 'coverage_digest': window['coverage_digest'],
                'coverage_snapshot': result}
    slots = conn.execute(
        'SELECT * FROM discovery_slots WHERE window_id=? ORDER BY slot_key', (window['id'],)
    ).fetchall()
    counts = {key: 0 for key in ('scheduled', 'successful', 'failed', 'missing', 'duplicate', 'unknown', 'unscheduled', 'incomplete')}
    details = []
    for slot in slots:
        status, reason, attempt_count = _discovery_slot_result(conn, window, slot, slots)
        frozen_observation_id = None
        frozen_lineage = None
        answer_sha256 = None
        if status == 'successful':
            successful_lineage = conn.execute(
                """SELECT a.id AS attempt_id,a.job_id,
                          COALESCE(a.observation_id,j.observation_id) AS observation_id,
                          a.observation_id AS attempt_observation_id,
                          j.observation_id AS linked_observation_id,a.status AS status,
                          a.actual_question_id,a.actual_question_version,a.actual_platform,
                          a.actual_channel,a.actual_config_fingerprint,a.actual_alias_version,
                          a.actual_release_version,j.status AS linked_job_status,
                          j.id AS linked_job_id,j.batch_id AS linked_batch_id,
                          j.brand_id AS linked_brand_id,j.question_id AS linked_question_id,
                          j.question_version AS linked_question_version,
                          j.platform AS linked_platform,j.channel AS linked_channel
                   FROM discovery_slot_attempts a LEFT JOIN jobs j ON j.id=a.job_id
                   WHERE a.slot_id=? AND COALESCE(a.observation_id,j.observation_id) IS NOT NULL
                     AND a.status IN ('successful','completed','success')
                   ORDER BY a.attempt_ordinal""",
                (slot['id'],),
            ).fetchall()
            if len(successful_lineage) == 1:
                frozen_lineage = dict(successful_lineage[0])
                frozen_observation_id = frozen_lineage['observation_id']
                answer_row = conn.execute(
                    'SELECT answer FROM observations WHERE id=?', (frozen_observation_id,)
                ).fetchone()
                if answer_row is None or not isinstance(answer_row['answer'], str):
                    status, reason = 'unknown', 'successful_answer_unavailable'
                    frozen_lineage = None
                    frozen_observation_id = None
                else:
                    answer_sha256 = hashlib.sha256(
                        answer_row['answer'].encode('utf-8')
                    ).hexdigest()
            else:
                status, reason = 'unknown', 'successful_lineage_unavailable'
        if slot['status'] == 'scheduled':
            counts['scheduled'] += 1
        counts[status] += 1
        details.append({
            'slot_id': slot['id'], 'question_id': slot['question_id'],
            'question_version': slot['question_version'], 'question_type': slot['question_type'],
            'platform': slot['platform'], 'sample_ordinal': slot['sample_ordinal'],
            'status': status, 'reason_code': reason, 'attempt_count': attempt_count,
            'observation_id': frozen_observation_id,
            'lineage': frozen_lineage,
            'answer_sha256': answer_sha256,
        })
    expected = len(slots)
    now_value = _utc_datetime(at or now(), 'current_time')
    end_at = _utc_datetime(window['end_at'], 'end_at')
    return {
        'window_id': window['id'], 'brand_id': window['brand_id'],
        'batch_id': window['batch_id'], 'geo_core_version': window['geo_core_version'],
        'member_set_digest': window['member_set_digest'], 'alias_version': window['alias_version'],
        'sampling_rule_version': window['sampling_rule_version'],
        'start_at': window['start_at'], 'end_at': window['end_at'],
        'status': window['status'], 'plan_status': window['plan_status'],
        'reason_code': window['reason_code'], 'expected_slots': expected,
        'scheduled_slots': counts['scheduled'], 'successful_slots': counts['successful'],
        'failed_slots': counts['failed'], 'missing_slots': counts['missing'],
        'duplicate_slots': counts['duplicate'], 'unknown_slots': counts['unknown'],
        'unscheduled_slots': counts['unscheduled'], 'incomplete_slots': counts['incomplete'],
        'coverage_ratio': counts['successful'] / expected if expected else None,
        'coverage_complete': bool(window['status'] == 'closed' and expected > 0 and counts['successful'] == expected),
        'close_due': window['status'] != 'closed' and now_value >= end_at,
        'slots': details,
        'coverage_snapshot': window['coverage_snapshot'] if isinstance(window['coverage_snapshot'], dict)
            else json.loads(window['coverage_snapshot']) if window['coverage_snapshot'] else None,
        'coverage_digest': window['coverage_digest'],
    }


def _discovery_snapshot(registry, brand_id, question_id, question_version, platform):
    """Bind a job to the exact same-brand published metric release, if any."""
    empty = {
        "question_type": None,
        "geo_core_version": None,
        "exploration_queue_id": None,
        "exploration_queue_version": None,
        "pair_id": None,
        "alias_version": None,
        "discovery_binding_status": "not_published",
        "discovery_binding_issues": [],
    }
    if registry is None:
        empty.update(
            discovery_binding_status="registry_unavailable",
            discovery_binding_issues=["registry_unavailable"],
        )
        return empty
    brand = next((item for item in registry.brands if item.brand_id == brand_id), None)
    if brand is None:
        return empty
    issues = []
    if brand.active_alias_version:
        try:
            alias_payload = registry.release_snapshot(brand_id, "alias")
        except DiscoveryMetricsRegistryError:
            alias_payload = None
            issues.append("alias_release_invalid")
        if alias_payload is not None:
            empty["alias_version"] = brand.active_alias_version.version

    matches, version_mismatches, platform_mismatches = [], False, False
    invalid_membership_release = False
    published = False
    for release_type, pointer in (
        ("geo_core", brand.active_geo_core_version),
        ("exploration_queue", brand.active_exploration_queue_version),
    ):
        if pointer is None:
            continue
        published = True
        try:
            payload = registry.release_snapshot(brand_id, release_type)
        except DiscoveryMetricsRegistryError:
            invalid_membership_release = True
            issues.append(f"{release_type}_release_invalid")
            continue
        if payload is None:
            continue
        for member in payload["members"]:
            if member["question_id"] != question_id:
                continue
            if member["question_version"] != str(question_version):
                version_mismatches = True
                continue
            if platform not in member["applicable_platforms"]:
                platform_mismatches = True
                continue
            matches.append((release_type, pointer.version, payload, member))

    if invalid_membership_release:
        empty.update(
            discovery_binding_status="registry_unavailable",
            discovery_binding_issues=sorted(set(issues)),
        )
        return empty
    if len(matches) > 1:
        empty.update(
            discovery_binding_status="ambiguous_membership",
            discovery_binding_issues=sorted({*issues, "ambiguous_membership"}),
        )
        return empty
    if not matches:
        status = (
            "platform_not_applicable"
            if platform_mismatches
            else "question_version_mismatch"
            if version_mismatches
            else "question_not_in_published_release"
            if published
            else "not_published"
        )
        empty.update(
            discovery_binding_status=status,
            discovery_binding_issues=sorted(
                {*issues, *([status] if status != "not_published" else [])}
            ),
        )
        return empty

    release_type, version, payload, member = matches[0]
    empty.update(
        question_type=member["question_type"],
        pair_id=member["pair_id"],
        discovery_binding_status="bound",
        discovery_binding_issues=sorted(set(issues)),
    )
    if release_type == "geo_core":
        empty["geo_core_version"] = version
    else:
        empty["exploration_queue_id"] = payload["queue_id"]
        empty["exploration_queue_version"] = version
    return empty


def _source_url_key(url):
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            return None
        host = parsed.hostname.lower()
        if parsed.port:
            host = f'{host}:{parsed.port}'
        path = parsed.path.rstrip('/') or '/'
        return urlunsplit((parsed.scheme.lower(), host, path, '', ''))
    except ValueError:
        return None


def source_ownership_for_url(url, assets):
    """Match a returned URL to a registered content URL without claiming its whole host."""
    key = _source_url_key(url)
    if not key:
        return 'unknown'
    matches = set()
    for asset in assets:
        ownership = asset.get('source_ownership', 'unknown')
        if ownership not in ('owned', 'third_party'):
            continue
        candidates = [asset.get('url')]
        candidates.extend((item or {}).get('url') for item in (asset.get('publications') or []) if isinstance(item, dict))
        if any(_source_url_key(candidate) == key for candidate in candidates):
            matches.add(ownership)
    return matches.pop() if len(matches) == 1 else 'unknown'


def _login_button_visible(page) -> bool:
    """Detect common login buttons without embedding text in a selector string."""
    for label in ('登录', '立即登录', '登录/注册'):
        buttons = page.get_by_role('button', name=label, exact=True)
        if buttons.count() and buttons.first.is_visible():
            return True
    return False


def safe_error(exc: Exception | str) -> str:
    """Errors are user visible; strip URL credentials and configuration values."""
    if hasattr(exc, 'errors'):
        return '本地配置未完成：' + '、'.join('.'.join(map(str, e['loc'])) for e in exc.errors())
    message = str(exc)
    message = re.sub(r'(https?://[^\s?]+)\?[^\s]+', r'\1?[已隐藏参数]', message)
    message = re.sub(r'(?i)(bearer\s+|(?:token|secret|api_key|access_token|key)[=:]\s*)[^\s,;]+', r'\1[已隐藏]', message)
    return message[:1200] or type(exc).__name__


class Runtime:
    def __init__(self, store: Store, demo: bool = False, lock_path: Path | None = None):
        self.store, self.demo = store, demo
        self.lock_path = lock_path or (store.path.parent / 'execution.lock' if demo else PROJECT_ROOT / 'logs' / 'monitor-execution.lock')
        self._catalog_lock = threading.Lock()
        self._preflight_cache = {}
        # runtime_state is part of the managed schema (migration 0004); Runtime
        # must never create tables. A database without it is rejected by the
        # caller's preflight, not repaired here.

    def set_state(self, key, value):
        with self.store.connect() as conn:
            conn.execute('INSERT INTO runtime_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, dumps(value)))

    def get_state(self, key, default=None):
        with self.store.connect() as conn:
            row = conn.execute('SELECT value FROM runtime_state WHERE key=?', (key,)).fetchone()
        return json.loads(row['value']) if row else default

    def health(self):
        heartbeat = self.get_state('heartbeat', 0)
        return {'status': 'ok', 'demo': self.demo, 'worker_alive': time.time() - heartbeat < 12}

    def capabilities(self):
        questions = self.store.list('questions', include_mock=self.demo)
        state = self.get_state('catalog', {})
        targets = []
        sync_target = None
        if not self.demo:
            from config.settings import get_settings
            from core.wecom_client import load_field_map
            settings = get_settings()
            try:
                cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
                sync_target = {'system': '企业微信', 'document': cfg.get('doc_name') or '已配置文档',
                               'record_table': cfg.get('record_sheet') or 'AI GEO监测库',
                               'source_table': cfg.get('source_sheet') or 'AI GEO监测信源明细',
                               'configured': bool(cfg.get('docid') and (cfg.get('sheet_by_role') or {}).get('RECORD')
                                                  and (cfg.get('sheet_by_role') or {}).get('SOURCE'))}
                targets = ['企微']
            except (OSError, ValueError, TypeError):
                sync_target = {'system': '企业微信', 'configured': False}
        return {
            'platforms': [{'name': p, 'modes': ['web', 'api'] if p in API_PLATFORMS else ['web']} for p in SUPPORTED_PLATFORMS],
            'scenes': sorted({q['scene'] for q in questions if q.get('scene') and q['enabled']}),
            'questions_count': sum(q['enabled'] for q in questions),
            'source_status': state.get('status', 'not_loaded'), 'source_error': state.get('error'),
            'demo': self.demo, 'sync_targets': targets, 'sync_default': not self.demo,
            'sync_target': sync_target,
        }

    def _sync_requested(self, payload):
        if self.demo:
            return False
        requested = payload.get('sync_remote')
        return bool(requested) if requested is not None else True

    def _backend(self):
        """Reuse current adapters without the legacy mutating preflight."""
        from config.settings import get_settings
        from core.feishu_client import FeishuBitableClient
        from core.schema import TableSchema
        from core.wecom_client import build_wecom_reader, load_field_map
        from run import build_backend, run_v2_preflight, run_v2_preflight_wecom

        settings = get_settings()
        client = FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret, settings.feishu_app_token, settings.feishu_max_retry)
        reader = None
        if settings.parse_read_source() == 'wecom':
            cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
            reader = build_wecom_reader(corpid=settings.wecom_corpid, corpsecret=settings.wecom_corpsecret,
                                        fields_file=PROJECT_ROOT / settings.wecom_fields_file)
            if reader is None or not reader.is_configured():
                raise ValueError('企微问题库读取未配置完整，请检查本地凭据与字段映射')
            schema, _ = run_v2_preflight_wecom(reader, cfg)
        else:
            names = {t['name'] for t in client.list_tables()}
            if '用户问题库' in names:
                schema, _ = run_v2_preflight(client)
            else:
                schema = TableSchema(table_prompt=settings.feishu_prompt_table_id,
                                     table_record=settings.feishu_record_table_id, table_source=settings.feishu_source_table_id)
        backend = build_backend(settings, client, Console(file=StringIO()), schema=schema, reader=reader)
        # Configured output must never silently become a different target.
        wanted = settings.parse_backends()
        active = ({'feishu'} if backend.use_feishu else set()) | ({'wecom'} if backend.use_wecom else set())
        if active != wanted:
            raise ValueError('配置的表格输出后端不可用，请检查字段契约与凭据；没有自动改用其他后端')
        return settings, backend, schema

    def _sync_backend(self):
        """Worktable output is always the configured WeCom V2 document."""
        from config.settings import get_settings
        from core.feishu_client import FeishuBitableClient
        from core.schema import PromptFields, RecordFields, SourceFields, TableSchema
        from core.wecom_client import load_field_map
        from run import build_backend

        settings = get_settings()
        cfg = load_field_map(PROJECT_ROOT / settings.wecom_fields_file)
        roles = cfg.get('sheet_by_role') or {}
        if not all(roles.get(role) for role in ('PROMPT', 'RECORD', 'SOURCE')):
            raise ValueError('企微 V2 目标表未配置完整')
        schema = TableSchema(prompt=PromptFields(code='问题编号', prompt='用户问题'),
                             record=RecordFields(time='监测时间', platform='AI平台', link_prompt='用户问题'),
                             source=SourceFields(link_eval='AI GEO监测'), table_prompt=roles['PROMPT'],
                             table_record=roles['RECORD'], table_source=roles['SOURCE'])
        client = FeishuBitableClient(settings.feishu_app_id, settings.feishu_app_secret,
                                     settings.feishu_app_token, settings.feishu_max_retry)
        backend = build_backend(settings, client, Console(file=StringIO()), backend_override='wecom',
                                schema=schema, read_source_override='feishu')
        if not backend.use_wecom or backend.use_feishu:
            raise ValueError('工作台配置的企微表格不可用；没有自动改写到飞书')
        if not getattr(backend.wecom, 'supports_update', False):
            raise ValueError('工作台补同步要求企微官方 API 写入端；当前 Webhook 写入端无法保证幂等')
        return settings, backend, schema

    def refresh_catalog(self):
        with self._catalog_lock:
            try:
                if self.demo:
                    # These are explicitly sandbox examples, never business observations.
                    for bid, name in BRAND_NAMES.items():
                        for i, scene in enumerate(('品牌认知', '产品信息', '活动促销')):
                            self.store.upsert_question({'id': f'demo_{bid}_{i}', 'brand_id': bid,
                                'prompt': f'请介绍{name}' if not i else f'{name}的{scene}有哪些待核实信息？',
                                'scene': scene, 'platforms': list(SUPPORTED_PLATFORMS), 'enabled': True,
                                'deep_mode': False, 'web_search': True, 'source': 'demo', 'is_mock': True})
                    self.set_state('catalog', {'status': 'demo', 'updated_at': now()})
                else:
                    settings, backend, schema = self._backend()
                    pipeline = GeoMonitorPipeline(settings, backend, {}, Console(file=StringIO()), schema=schema)
                    prompts = pipeline.fetch_prompts()
                    source = settings.parse_read_source()
                    scope = source + ':' + str(schema.table_prompt)
                    saved_ids, unknown = [], 0
                    for p in prompts:
                        bid = next((bid for bid, name in BRAND_NAMES.items() if p.brand == name), None)
                        if bid is None:
                            unknown += 1
                            continue
                        qid = 'q_' + hashlib.sha256((scope + ':' + p.record_id).encode()).hexdigest()[:24]
                        self.store.upsert_question({'id': qid, 'brand_id': bid, 'prompt': p.prompt,
                            'scene': p.scene, 'platforms': p.platforms, 'enabled': p.enabled,
                            'deep_mode': p.deep_mode, 'web_search': p.web_search,
                            'source': scope, 'external_id': p.record_id, 'entity_ids': p.entity_ids, 'code': p.code})
                        saved_ids.append(qid)
                    with self.store.connect() as conn:
                        old = conn.execute('SELECT id FROM questions WHERE source=?', (scope,)).fetchall()
                        for row in old:
                            if row['id'] not in saved_ids:
                                conn.execute('UPDATE questions SET enabled=0 WHERE id=?', (row['id'],))
                    self.set_state('catalog', {'status': 'ready', 'updated_at': now(), 'unmapped_questions': unknown})
            except Exception as exc:
                message = safe_error(exc)
                self.set_state('catalog', {'status': 'error', 'error': message, 'updated_at': now()})
                raise ValueError(message) from exc
        return self.capabilities()

    def _select(self, payload):
        brands = payload.get('brand_ids') or list(BRAND_NAMES)
        if any(b not in BRAND_NAMES for b in brands):
            raise ValueError('未知品牌范围')
        platforms = payload.get('platforms') or []
        if not platforms or len(platforms) != len(set(platforms)) or any(p not in SUPPORTED_PLATFORMS for p in platforms):
            raise ValueError('请选择真实支持且不重复的平台')
        if payload.get('mode', 'web') not in ('web', 'api', 'mixed'):
            raise ValueError('未知采集模式')
        scene = payload.get('scene')
        questions = [q for q in self.store.list('questions', include_mock=self.demo) if q['enabled'] and q['brand_id'] in brands
                     and (not scene or q.get('scene') == scene)]
        return [(q, p) for q in questions for p in platforms if p in q['platforms']]

    def _api_available(self, settings, platform):
        key = {'DeepSeek': settings.deepseek_api_key, '豆包': settings.doubao_api_key, 'Kimi': settings.kimi_api_key}.get(platform, '')
        return settings.is_key_configured(key)

    def _web_available(self, platforms):
        import requests
        from playwright.sync_api import sync_playwright

        from scripts.browser import CDP_URL, attach_playwright
        classes = self._web_classes()
        output = {}
        try:
            response = requests.get(CDP_URL + '/json/version', timeout=2, proxies={'http': None, 'https': None})
            response.raise_for_status()
            with ExecutionLock(self.lock_path):  # noqa: SIM117 - browser and execution lifetimes are explicit
                with sync_playwright() as pw:
                    browser = attach_playwright(pw, timeout=5000)
                    if not browser.contexts:
                        raise ValueError('Chrome 没有可用的自动化上下文')
                    for platform in platforms:
                        page = browser.contexts[0].new_page()
                        available = False
                        try:
                            collector = classes[platform]()
                            page.goto(collector.home_url, wait_until='domcontentloaded', timeout=15000)
                            page.locator(collector.COMPOSER).first.wait_for(state='visible', timeout=8000)
                            if _login_button_visible(page):
                                raise ValueError('需要在专用 Chrome 登录后重试')
                            output[platform] = {'available': True, 'reason': ''}
                            available = True
                        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                            output[platform] = {'available': False, 'reason': '请在专用 Chrome 中完成登录，然后重新检查。详情：' + safe_error(exc)}
                            page.bring_to_front()
                        finally:
                            if available:
                                page.close()
        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
            for p in platforms:
                output[p] = {'available': False, 'reason': '专用 Chrome 不可用：' + safe_error(exc)}
        return output

    @staticmethod
    def _web_classes():
        from collectors.deepseek_web import DeepSeekWebCollector
        from collectors.doubao_web import DoubaoWebCollector
        from collectors.ernie_web import ErnieWebCollector
        from collectors.kimi_web import KimiWebCollector
        from collectors.qianwen_web import QianwenWebCollector
        from collectors.yuanbao_web import YuanbaoWebCollector
        return dict(zip(SUPPORTED_PLATFORMS, (DeepSeekWebCollector, DoubaoWebCollector, KimiWebCollector,
                                             YuanbaoWebCollector, QianwenWebCollector, ErnieWebCollector)))

    def preflight(self, payload, _settings_context=None):
        return self._preflight(payload, settings_context=_settings_context)

    def _preflight_settings(self, payload):
        """Resolve one immutable settings view shared by preflight and window planning."""
        if self.demo:
            return None, [], None
        try:
            if self._sync_requested(payload):
                settings, backend, _ = self._sync_backend()
                targets = [name for key, name in (('feishu', '飞书'), ('wecom', '企微'))
                           if getattr(backend, 'use_' + key, False)]
                return settings, targets, None
            from config.settings import get_settings
            return get_settings(), [], None
        except Exception as exc:  # noqa: BLE001 - surface sanitized preflight errors
            return None, [], exc

    def _preflight(self, payload, settings_context=None):
        errors, warnings, selected, sync_targets = [], [], [], []
        try:
            jobs = self._select(payload)
        except ValueError as exc:
            return {'ok': False, 'question_count': 0, 'planned': 0, 'errors': [str(exc)], 'warnings': [], 'platforms': []}
        if not jobs:
            errors.append('问题库没有匹配的启用问题；请先刷新问题库，再核对品牌、场景及问题的目标平台')
        mode = payload.get('mode', 'web')
        platforms = list(dict.fromkeys(p for _, p in jobs))
        planned_by_platform = {p: sum(job_platform == p for _, job_platform in jobs) for p in platforms}
        for p in payload.get('platforms', []):
            if p not in platforms:
                warnings.append(f'{p} 没有匹配问题，不会创建作业')
        if self.demo:
            for p in platforms:
                available = mode != 'api' or p in API_PLATFORMS
                selected.append({'name': p, 'available': available, 'channel': 'api' if mode == 'api' else 'web', 'planned': planned_by_platform[p], 'reason': '' if available else '该平台没有API采集器'})
                if not available:
                    errors.append(f'{p} 不支持 API 采集')
            warnings.append('当前为隔离演示模式：只调用模拟采集器，不连接真实账号或表格')
        else:
            try:
                settings, sync_targets, settings_error = settings_context or self._preflight_settings(payload)
                if settings_error:
                    raise settings_error
                web = self._web_available(platforms) if mode != 'api' else {}
                for p in platforms:
                    api = p in API_PLATFORMS and self._api_available(settings, p)
                    web_ok = web.get(p, {}).get('available', False)
                    channel = 'api' if mode == 'api' or (mode == 'mixed' and not web_ok and api) else 'web'
                    available = api if channel == 'api' else web_ok
                    reason = '' if available else (f'{p} 未配置可用API密钥或不支持API' if channel == 'api' else web.get(p, {}).get('reason', '网页不可用'))
                    selected.append({'name': p, 'available': available, 'channel': channel, 'planned': planned_by_platform[p], 'reason': reason})
                    if not available:
                        errors.append(reason)
                    if mode == 'mixed' and channel == 'api':
                        warnings.append(f'{p} 本次将使用 API，结果与网页口径分开记录')
            except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                errors.append(safe_error(exc))
        return {'ok': not errors, 'question_count': len({question['id'] for question, _ in jobs}),
                'planned': len(jobs), 'planned_by_platform': planned_by_platform,
                'errors': errors, 'warnings': warnings, 'platforms': selected, 'sync_targets': sync_targets}

    def _expected_discovery_config_fingerprint(self, question, platform, channel, settings):
        """Resolve a planned fingerprint only when every dimension is explicitly configured.

        This is a target for validating the later capture, not evidence that capture
        used it. The actual response fingerprint remains independently observed.
        """
        if self.demo or channel != 'api' or platform != '豆包' or settings is None:
            return UNKNOWN_CONFIG_FINGERPRINT
        if question.get('deep_mode') is not True or question.get('web_search') is not True:
            return UNKNOWN_CONFIG_FINGERPRINT
        model = getattr(settings, 'doubao_model', None)
        if not isinstance(model, str) or not model.strip():
            return UNKNOWN_CONFIG_FINGERPRINT
        from collectors.doubao import DoubaoCollector
        return fingerprint_effective_config({
            'effective_model': model,
            'collector_implementation_id': DoubaoCollector.implementation_id,
            'effective_deep_mode': True,
            'effective_web_search': True,
        })

    def _freeze_discovery_window(self, conn, batch_id, brand_id, platforms, check, registry, start_at, end_at,
                                 settings=None):
        brand = next((item for item in registry.brands if item.brand_id == brand_id), None) if registry else None
        pointer = brand.active_geo_core_version if brand else None
        alias_pointer = brand.active_alias_version if brand else None
        release = alias_release = None
        reason = None
        if not pointer:
            reason = 'geo_core_release_unavailable'
        else:
            try:
                release = registry.release_snapshot(brand_id, 'geo_core', pointer.version)
            except DiscoveryMetricsRegistryError:
                reason = 'geo_core_release_invalid'
        if alias_pointer:
            try:
                alias_release = registry.release_snapshot(brand_id, 'alias', alias_pointer.version)
            except DiscoveryMetricsRegistryError:
                alias_release = None
        if release is None and reason is None:
            reason = 'geo_core_release_unavailable'
        if not registry:
            reason = 'registry_unavailable'

        members = release.get('members', []) if release else []
        alias_version = alias_pointer.version if alias_release is not None and alias_pointer else None
        plan_snapshot = {
            'schema_version': 1,
            'geo_core_version': pointer.version if release and pointer else None,
            'member_set_digest': pointer.snapshot_sha256 if release and pointer else None,
            'geo_core_snapshot': release,
            'members': members,
            'alias_version': alias_version,
            'alias_snapshot': alias_release,
            'alias_digest': alias_pointer.snapshot_sha256 if alias_release is not None else None,
            'platform_channel_assignments': [],
        }
        created = now()
        window_id = new_id('window_')
        questions = {
            item['id']: item for item in (
                self.store.decode(row) for row in conn.execute(
                    'SELECT * FROM questions WHERE brand_id=? AND is_mock=?',
                    (brand_id, int(self.demo)),
                )
            )
        }
        platform_assignments = {
            item['name']: item for item in check.get('platforms', [])
        }
        slot_by_job = {}
        planned_slots = []
        for member in members:
            question_id = member['question_id']
            question_version = str(member['question_version'])
            question = questions.get(question_id)
            for platform in member['applicable_platforms']:
                assignment = platform_assignments.get(platform)
                reason_code = None
                if platform not in platforms:
                    reason_code = 'platform_not_requested'
                elif not alias_version:
                    reason_code = 'alias_release_unavailable'
                elif not question:
                    reason_code = 'local_question_missing'
                elif question['brand_id'] != brand_id:
                    reason_code = 'local_question_brand_mismatch'
                elif str(question['version']) != question_version:
                    reason_code = 'local_question_version_mismatch'
                elif not question.get('enabled'):
                    reason_code = 'local_question_disabled'
                elif platform not in (question.get('platforms') or []):
                    reason_code = 'local_question_platform_mismatch'
                elif check.get('requested_scene') and question.get('scene') != check['requested_scene']:
                    reason_code = 'scene_not_selected'
                elif not assignment:
                    reason_code = 'channel_assignment_unknown'
                elif not assignment.get('available'):
                    reason_code = 'channel_unavailable'

                slot_id = new_id('slot_')
                slot_key = f'{question_id}:{question_version}:{platform}:0'
                # "scheduled" records that this expected position maps to a batch job.
                # A later comparability reason (for example, an unresolved effective
                # configuration fingerprint) must not erase that job/attempt lineage.
                slot_status = 'unscheduled' if reason_code else 'scheduled'
                expected_fingerprint = self._expected_discovery_config_fingerprint(
                    question or {}, platform, assignment.get('channel') if assignment else None, settings,
                )
                plan_snapshot['platform_channel_assignments'].append({
                    'question_id': question_id,
                    'question_version': question_version,
                    'question_type': member['question_type'],
                    'platform': platform,
                    'channel': assignment.get('channel') if assignment else None,
                    'expected_config_fingerprint': expected_fingerprint,
                })
                if not reason_code and expected_fingerprint == UNKNOWN_CONFIG_FINGERPRINT:
                    reason_code = 'effective_config_not_resolved'
                planned_slots.append({
                    'id': slot_id,
                    'slot_key': slot_key,
                    'question_id': question_id,
                    'question_version': question_version,
                    'question_type': member['question_type'],
                    'platform': platform,
                    'expected_channel': assignment.get('channel') if assignment else None,
                    'expected_config_fingerprint': expected_fingerprint,
                    'status': slot_status,
                    'reason_code': reason_code,
                    'question': question,
                })

        conn.execute(
            """INSERT INTO discovery_windows
            (id,batch_id,brand_id,geo_core_version,member_set_digest,alias_version,
             sampling_rule_version,start_at,end_at,status,plan_status,reason_code,
             plan_snapshot,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,'planned',?,?,?,?)""",
            (window_id, batch_id, brand_id, plan_snapshot['geo_core_version'],
             plan_snapshot['member_set_digest'], alias_version, DISCOVERY_SAMPLING_RULE_VERSION,
             start_at.isoformat(), end_at.isoformat(), 'available' if release else 'unavailable',
             reason, dumps(plan_snapshot), created),
        )
        for slot in planned_slots:
            conn.execute(
                """INSERT INTO discovery_slots
                (id,window_id,slot_key,question_id,question_version,question_type,
                 platform,sample_ordinal,expected_channel,expected_config_fingerprint,
                 alias_version,status,reason_code,created_at)
                VALUES(?,?,?,?,?,?,?,0,?,?,?,?,?,?)""",
                (slot['id'], window_id, slot['slot_key'], slot['question_id'],
                 slot['question_version'], slot['question_type'], slot['platform'],
                 slot['expected_channel'], slot['expected_config_fingerprint'], alias_version,
                 slot['status'], slot['reason_code'], created),
            )
            question = slot['question']
            if (slot['status'] == 'scheduled' and question
                    and str(question.get('version')) == slot['question_version']):
                slot_by_job[(brand_id, slot['question_id'], slot['question_version'], slot['platform'])] = slot['id']
        return window_id, slot_by_job

    def create_batch(self, payload):
        key = payload.get('idempotency_key')
        end_value = payload.get('window_end_at')
        end_at = _utc_datetime(end_value, 'window_end_at') if end_value is not None else None
        settings_context = self._preflight_settings(payload)
        check = self.preflight(payload, _settings_context=settings_context)
        if not check['ok'] and end_at is None:
            raise ValueError('；'.join(check['errors']))
        check['requested_scene'] = payload.get('scene')
        channels = {p['name']: p['channel'] for p in check.get('platforms', []) if p.get('available')}
        try:
            jobs = self._select(payload)
        except ValueError:
            jobs = []
        jobs = [(question, platform) for question, platform in jobs if platform in channels]
        try:
            discovery_registry = None if self.demo else load_discovery_metrics_registry()
        except DiscoveryMetricsRegistryError:
            # Keep the required positions visible even when the registry cannot be read.
            discovery_registry = None
        start_at = _utc_datetime(now(), 'start_at')
        if end_at is not None and end_at <= start_at:
            raise ValueError('window_end_at 必须晚于计划创建时间')
        try:
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                if key:
                    old = conn.execute('SELECT * FROM batches WHERE idempotency_key=?', (key,)).fetchone()
                    if old:
                        return self.store.decode(old)
                if conn.execute("SELECT 1 FROM batches WHERE status IN ('queued','running')").fetchone():
                    raise ValueError('已有批次等待执行或运行中，请勿重复启动')
                brand_ids = sorted(set(payload.get('brand_ids') or [q['brand_id'] for q, _ in jobs]))
                batch = self.store.insert('batches', {'id': new_id('batch_'), 'status': 'queued' if jobs else 'failed', 'planned': len(jobs),
                    'created_at': start_at.isoformat(), 'finished_at': None if jobs else start_at.isoformat(),
                    'brand_ids': brand_ids,
                    'platforms': payload['platforms'], 'scene': payload.get('scene'), 'mode': payload.get('mode', 'web'),
                    'is_mock': self.demo, 'idempotency_key': key,
                    'sync_remote': self._sync_requested(payload) and not self.demo,
                    'sync_targets': check.get('sync_targets', []),
                    'sync_status': 'not_applicable' if self.demo else 'pending' if self._sync_requested(payload) else 'not_requested',
                    'error': '；'.join(check.get('errors', [])) if not jobs else None}, conn)
                slot_by_job = {}
                if end_at is not None:
                    for brand_id in brand_ids:
                        _, brand_slots = self._freeze_discovery_window(
                            conn, batch['id'], brand_id, payload['platforms'], check,
                            discovery_registry, start_at, end_at,
                            settings=settings_context[0] if settings_context else None,
                        )
                        slot_by_job.update(brand_slots)
                for q, p in jobs:
                    discovery_snapshot = _discovery_snapshot(
                        discovery_registry, q['brand_id'], q['id'], q['version'], p
                    )
                    job = self.store.insert('jobs', {'id': new_id('job_'), 'batch_id': batch['id'], 'brand_id': q['brand_id'],
                        'question_id': q['id'], 'question_version': q['version'], 'question': q['prompt'], 'platform': p,
                        'channel': channels[p], 'created_at': now(), 'prompt_snapshot': q,
                        'discovery_snapshot': discovery_snapshot}, conn)
                    slot_id = slot_by_job.get((q['brand_id'], q['id'], str(q['version']), p))
                    if slot_id:
                        ordinal = conn.execute(
                            'SELECT COALESCE(MAX(attempt_ordinal),0)+1 FROM discovery_slot_attempts WHERE slot_id=?',
                            (slot_id,),
                        ).fetchone()[0]
                        conn.execute(
                            """INSERT INTO discovery_slot_attempts
                            (id,slot_id,job_id,attempt_ordinal,actual_question_id,
                             actual_question_version,actual_platform,actual_channel,status,created_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (new_id('attempt_'), slot_id, job['id'], ordinal, q['id'], str(q['version']), p,
                             channels[p], 'pending', now()),
                        )
                return batch
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有活动批次或重复请求，请刷新批次列表') from exc

    def interrupt(self, batch_id):
        batch = self.store.get('batches', batch_id)
        if not batch:
            raise ValueError('批次不存在')
        if batch['status'] in ('queued', 'running'):
            with self.store.connect() as conn:
                conn.execute('UPDATE batches SET interrupt_requested=1 WHERE id=?', (batch_id,))
                if batch['status'] == 'queued':
                    conn.execute("UPDATE batches SET status='interrupted',finished_at=? WHERE id=?", (now(), batch_id))
                    conn.execute("UPDATE jobs SET status='interrupted',error='用户中断',finished_at=? WHERE batch_id=? AND status='queued'", (now(), batch_id))
        return self.store.get('batches', batch_id)

    def retry_batch(self, batch_id, idempotency_key):
        """Explicitly retry failed captures, never an ambiguous remote write."""
        if not idempotency_key:
            raise ValueError('重试请求缺少幂等标识')
        with self.store.connect() as conn:
            previous = conn.execute('SELECT * FROM batches WHERE idempotency_key=?', (idempotency_key,)).fetchone()
            if previous:
                return self.store.decode(previous)
        original = self.store.get('batches', batch_id)
        if not original or bool(original['is_mock']) != self.demo:
            raise ValueError('没有可重试的本工作空间批次')
        if original['status'] not in ('failed', 'partial', 'interrupted'):
            raise ValueError('仅失败、部分完成或中断批次可重试')
        jobs = [j for j in self.store.list('jobs', batch_id=batch_id) if j['status'] in ('failed', 'partial', 'interrupted')]
        eligible, ambiguous = [], []
        for job in jobs:
            observation = self.store.get('observations', job['observation_id']) if job.get('observation_id') else None
            if observation and observation['status'] == 'completed' and observation['sync_status'] in ('failed', 'partial'):
                ambiguous.append(job['id'])
                continue
            question = self.store.get('questions', job['question_id'])
            if not question or question['version'] != job['question_version']:
                raise ValueError('问题已修改，请按新问题版本重新发起监测，不能复用旧重试')
            eligible.append(job)
        if not eligible:
            raise ValueError('仅有远端同步状态不明确的作业；请先核对远端记录，避免重复写入' if ambiguous else '没有可安全重试的采集作业')
        if not self.demo:
            settings, _, _ = self._sync_backend()
            web_platforms = sorted({j['platform'] for j in eligible if j['channel'] == 'web'})
            availability = self._web_available(web_platforms) if web_platforms else {}
            for job in eligible:
                if job['channel'] == 'api' and not self._api_available(settings, job['platform']):
                    raise ValueError(job['platform'] + ' API配置不可用，请先修复后重试')
                if job['channel'] == 'web' and not availability.get(job['platform'], {}).get('available'):
                    raise ValueError(job['platform'] + ' ' + availability.get(job['platform'], {}).get('reason', '网页不可用'))
        try:
            with self.store.connect() as conn:
                batch = self.store.insert('batches', {'id': new_id('batch_'), 'planned': len(eligible),
                    'created_at': now(), 'brand_ids': sorted({j['brand_id'] for j in eligible}),
                    'platforms': sorted({j['platform'] for j in eligible}), 'scene': original['scene'], 'mode': original['mode'],
                    'is_mock': self.demo, 'idempotency_key': idempotency_key, 'parent_batch_id': batch_id,
                    'skipped_ambiguous_sync_jobs': ambiguous, 'sync_remote': bool(original.get('sync_remote', False)) and not self.demo,
                    'sync_targets': original.get('sync_targets', []),
                    'sync_status': 'not_applicable' if self.demo else 'pending' if original.get('sync_remote', False) else 'not_requested'}, conn)
                for job in eligible:
                    retry_job = self.store.insert('jobs', {'id': new_id('job_'), 'batch_id': batch['id'], 'brand_id': job['brand_id'],
                        'question_id': job['question_id'], 'question_version': job['question_version'], 'question': job['question'],
                        'platform': job['platform'], 'channel': job['channel'], 'created_at': now(), 'attempts': job['attempts'],
                        'prompt_snapshot': job.get('prompt_snapshot'), 'retry_of_job_id': job['id'],
                        **({'discovery_snapshot': job['discovery_snapshot']}
                           if 'discovery_snapshot' in job else {})}, conn)
                    old_attempt = conn.execute(
                        'SELECT slot_id FROM discovery_slot_attempts WHERE job_id=?', (job['id'],)
                    ).fetchone()
                    if old_attempt:
                        ordinal = conn.execute(
                            'SELECT COALESCE(MAX(attempt_ordinal),0)+1 FROM discovery_slot_attempts WHERE slot_id=?',
                            (old_attempt['slot_id'],),
                        ).fetchone()[0]
                        conn.execute(
                            """INSERT INTO discovery_slot_attempts
                            (id,slot_id,job_id,attempt_ordinal,actual_question_id,actual_question_version,
                             actual_platform,actual_channel,status,created_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (new_id('attempt_'), old_attempt['slot_id'], retry_job['id'], ordinal,
                             job['question_id'], str(job['question_version']), job['platform'],
                             job['channel'], 'pending', now()),
                        )
                return batch
        except sqlite3.IntegrityError as exc:
            raise ValueError('已有活动批次或重复重试请求，请刷新状态') from exc

    def retry_sync(self, observation_id):
        """Idempotently re-send a saved observation without invoking a collector."""
        if self.demo:
            raise ValueError('演示样本不支持远端补同步')
        with ExecutionLock(self.lock_path):
            observation = self.store.get('observations', observation_id)
            if not observation or observation.get('is_mock'):
                raise ValueError('未找到正式监测记录')
            if observation.get('sync_status') not in ('failed', 'partial'):
                raise ValueError('仅同步失败或部分成功的正式记录可补同步')
            job = self.store.get('jobs', observation.get('job_id')) if observation.get('job_id') else None
            if not job:
                raise ValueError('监测记录缺少原始采集任务，无法安全补同步')
            snapshot = job.get('prompt_snapshot') or self.store.get('questions', job['question_id']) or {}
            prompt = PromptRecord(record_id=snapshot.get('external_id') or snapshot.get('id') or job['question_id'],
                prompt=job['question'], brand=BRAND_NAMES[observation['brand_id']], scene=snapshot.get('scene', ''),
                platforms=[observation['platform']], enabled=True, deep_mode=observation.get('deep_mode', False),
                web_search=observation.get('web_search', True), code=snapshot.get('code', ''),
                entity_ids=snapshot.get('entity_ids', []))
            settings, backend, schema = self._sync_backend()
            if hasattr(backend, 'register_prompt'):
                backend.register_prompt(prompt.record_id, prompt.code, prompt.brand, prompt.entity_ids)
            raw_answer = observation.get('raw_capture') or observation.get('answer') or ''
            result = CollectResult(observation['platform'], observation.get('model') or '', raw_answer,
                                   bool(observation.get('deep_mode')), bool(observation.get('web_search')),
                                   body_answer=observation.get('answer') or raw_answer)
            record_code = observation.get('sync_record_code') or 'GEO-' + hashlib.sha256(('workbench:' + observation_id).encode()).hexdigest()[:24]
            from core.evaluator import extract_sources
            sources = extract_sources(raw_answer)
            source_codes = observation.get('sync_source_codes') or [
                'SRC-' + hashlib.sha256(f'{observation_id}:{index}:{source.url}'.encode()).hexdigest()[:24]
                for index, source in enumerate(sources)]
            result.sync_record_code, result.sync_source_codes, result.sync_retry_existing = record_code, source_codes, True
            with self.store.connect() as conn:
                conn.execute('UPDATE observations SET sync_status=? WHERE id=?', ('pending', observation_id))
                self.store.insert('sync_attempts', {'observation_id': observation_id, 'target': 'wecom',
                    'status': 'pending', 'error': None, 'created_at': now()}, conn)
                conn.execute('UPDATE observations SET extra=json_set(extra,\'$.sync_record_code\',?,\'$.sync_source_codes\',?) WHERE id=?',
                             (record_code, dumps(source_codes), observation_id))
            try:
                class SavedCollector:
                    def collect(self, *_args, **_kwargs):
                        return result
                pipeline = GeoMonitorPipeline(settings, backend, {observation['platform']: SavedCollector()},
                    Console(file=StringIO()), dry_run=False, schema=schema)
                outcome = pipeline.process_job(prompt, observation['platform'])
                report = backend.sync_report()
                sync_status = 'synced' if outcome.status == 'success' and report.get('status') == 'synced' else report.get('status', 'failed')
                error = '' if sync_status == 'synced' else '；'.join(safe_error(item.get('error', '同步失败')) for item in report.get('errors', [])) or outcome.message
            except Exception as exc:  # noqa: BLE001 - preserve the observation and make retry failure visible
                report = backend.sync_report() if hasattr(backend, 'sync_report') else {}
                sync_status = report.get('status') if report.get('status') in ('partial', 'failed') else 'failed'
                error = safe_error(exc)
            with self.store.connect() as conn:
                conn.execute('UPDATE observations SET sync_status=?,sync_error=? WHERE id=?', (sync_status, error or None, observation_id))
                conn.execute('UPDATE sync_attempts SET status=?,error=? WHERE observation_id=? AND target=? AND status=?',
                             (sync_status, error or None, observation_id, 'wecom', 'pending'))
                if observation.get('batch_id'):
                    statuses = [r[0] for r in conn.execute('SELECT sync_status FROM observations WHERE batch_id=?', (observation['batch_id'],))]
                    batch_status = 'synced' if statuses and all(value == 'synced' for value in statuses) else (
                        'partial' if 'synced' in statuses or 'partial' in statuses else 'failed')
                    conn.execute('UPDATE batches SET sync_status=? WHERE id=?', (batch_status, observation['batch_id']))
            return self.store.get('observations', observation_id)

    def recover(self):
        with self.store.connect() as conn:
            ids = [r['id'] for r in conn.execute("SELECT id FROM batches WHERE status='running'")]
            for bid in ids:
                conn.execute("UPDATE batches SET status='interrupted',error='执行进程中断；未自动重放真实采集',finished_at=? WHERE id=?", (now(), bid))
                conn.execute("UPDATE jobs SET status='interrupted',error='执行进程中断',finished_at=? WHERE batch_id=? AND status IN ('running','queued')", (now(), bid))
            conn.execute("UPDATE observations SET sync_status='failed',sync_error='执行进程中断；远端状态待幂等核验' WHERE sync_status='pending' AND is_mock=0")
            conn.execute("UPDATE sync_attempts SET status='failed',error='执行进程中断；远端状态待幂等核验' WHERE status='pending'")

    def close_overdue_discovery_windows(self, at=None):
        """Freeze due windows under the same SQLite writer lock used by captures."""
        cutoff = _utc_datetime(at or now(), 'current_time')
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute(
                "SELECT * FROM discovery_windows WHERE status!='closed' AND end_at<=? ORDER BY end_at,id",
                (cutoff.isoformat(),),
            ).fetchall()
            closed = []
            for row in rows:
                window = self.store.decode(row)
                coverage = _discovery_coverage(conn, window, cutoff)
                for slot in coverage['slots']:
                    conn.execute(
                        'UPDATE discovery_slots SET status=?,reason_code=? WHERE id=?',
                        ('successful' if slot['status'] == 'successful' else slot['status'],
                         slot['reason_code'], slot['slot_id']),
                    )
                coverage['status'] = 'closed'
                coverage['close_due'] = False
                coverage['coverage_complete'] = bool(
                    coverage['expected_slots'] > 0
                    and coverage['successful_slots'] == coverage['expected_slots']
                )
                coverage['coverage_snapshot'] = None
                coverage['coverage_digest'] = None
                snapshot_text = json.dumps(
                    coverage, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str
                )
                digest = hashlib.sha256(snapshot_text.encode('utf-8')).hexdigest()
                conn.execute(
                    """UPDATE discovery_windows
                       SET status='closed',closed_at=?,coverage_snapshot=?,coverage_digest=?
                       WHERE id=? AND status!='closed'""",
                    (cutoff.isoformat(), snapshot_text, digest, window['id']),
                )
                closed.append(window['id'])
            return closed

    def _collector(self, platform, channel, settings):
        if self.demo:
            from collectors.mock import MockCollector
            return MockCollector('', 'mock-v1')
        if channel == 'web':
            return self._web_classes()[platform]()
        if platform == 'DeepSeek':
            from collectors.deepseek import DeepSeekCollector
            return DeepSeekCollector(settings.deepseek_api_key, settings.deepseek_model, settings.llm_timeout_seconds)
        if platform == '豆包':
            from collectors.doubao import DoubaoCollector
            return DoubaoCollector(settings.doubao_api_key, settings.doubao_model, settings.doubao_base_url, settings.llm_timeout_seconds)
        from collectors.kimi import KimiCollector
        return KimiCollector(settings.kimi_api_key, settings.kimi_model, settings.kimi_base_url, settings.llm_timeout_seconds)

    def _run_job(self, batch, job, settings, backend, schema):
        from core.evaluator import (
            answer_body,
            evaluate_brand_exposure,
            evaluate_entity_qc,
            evaluate_score,
            extract_sources,
        )
        q = job.get('prompt_snapshot') or self.store.get('questions', job['question_id'])
        prompt = PromptRecord(record_id=q.get('external_id') or q['id'], prompt=job['question'],
            brand=BRAND_NAMES[job['brand_id']], scene=q.get('scene', ''), platforms=[job['platform']], enabled=True,
            deep_mode=q.get('deep_mode', False), web_search=q.get('web_search', True),
            code=q.get('code', ''), entity_ids=q.get('entity_ids', []))
        source_assets = self.store.list('assets', job['brand_id'])
        if backend and hasattr(backend, 'register_prompt'):
            backend.register_prompt(prompt.record_id, prompt.code, prompt.brand, prompt.entity_ids)
        execution_identity = _discovery_execution_identity(self.store, job)
        saved = []
        def capture(_prompt, platform, result: CollectResult):
            body = result.body_answer if getattr(result, 'body_answer', None) is not None else answer_body(result.answer)
            status = getattr(result, 'capture_status', 'completed') if body.strip() else 'failed'
            capture_complete = status == 'completed' and bool(body.strip())
            effective_deep_mode = getattr(result, 'effective_deep_mode', None) if capture_complete else None
            effective_web_search = getattr(result, 'effective_web_search', None) if capture_complete else None
            effective_config = {
                'effective_model': getattr(result, 'effective_model', None),
                'collector_implementation_id': getattr(result, 'collector_implementation_id', None),
                'effective_deep_mode': effective_deep_mode,
                'effective_web_search': effective_web_search,
            }
            config_fingerprint = (
                fingerprint_effective_config(effective_config)
                if capture_complete else UNKNOWN_CONFIG_FINGERPRINT
            )
            exposure = evaluate_brand_exposure(body, prompt.brand).value
            qc = evaluate_entity_qc(body, prompt.brand).value
            structured = getattr(result, 'sources', [])
            evidence = [{'url': s.url, 'title': s.title, 'kind': s.kind, 'verification_status': 'unverified',
                         'source_ownership': source_ownership_for_url(s.url, source_assets)} for s in structured]
            if not evidence:
                evidence = [{'url': s.url, 'title': s.title, 'quote': s.quote, 'kind': getattr(s, 'kind', 'unknown'),
                             'verification_status': 'unverified', 'source_ownership': source_ownership_for_url(s.url, source_assets),
                             'domain_heuristic': s.quality} for s in extract_sources(result.answer)]
            observation_id = new_id('obs_')
            parsed_sources = extract_sources(result.answer)
            record_code = 'GEO-' + hashlib.sha256(('workbench:' + observation_id).encode()).hexdigest()[:24]
            source_codes = ['SRC-' + hashlib.sha256(f'{observation_id}:{index}:{source.url}'.encode()).hexdigest()[:24]
                            for index, source in enumerate(parsed_sources)]
            result.sync_record_code = record_code
            result.sync_source_codes = source_codes
            record = self.store.save_observation({'id': observation_id, 'brand_id': job['brand_id'], 'batch_id': batch['id'],
                'job_id': job['id'], 'question_id': job['question_id'], 'question_version': job['question_version'],
                'question': job['question'], 'platform': platform, 'answer': body, 'status': status,
                'channel': job['channel'], 'score': evaluate_score(exposure, qc, len(evidence)), 'exposure': exposure,
                'entity_qc': qc, 'collected_at': now(), 'is_mock': self.demo, 'sync_status': 'not_applicable' if self.demo else 'pending',
                'error': getattr(result, 'capture_error', ''), 'raw_capture': result.answer, 'model': result.model,
                'deep_mode': q.get('deep_mode'), 'web_search': q.get('web_search'),
                'requested_deep_mode': getattr(result, 'requested_deep_mode', q.get('deep_mode')),
                'requested_web_search': getattr(result, 'requested_web_search', q.get('web_search')),
                'effective_deep_mode': effective_deep_mode,
                'effective_web_search': effective_web_search,
                'effective_model': effective_config['effective_model'],
                'collector_implementation_id': effective_config['collector_implementation_id'],
                'effective_config_fingerprint': config_fingerprint,
                'capture_settings': {'channel': job['channel'], 'model': result.model,
                    'requested_deep_mode': q.get('deep_mode'), 'requested_web_search': q.get('web_search'),
                    'effective_deep_mode': getattr(result, 'effective_deep_mode', None),
                    'effective_web_search': getattr(result, 'effective_web_search', None)},
                'conversation_url': result.conversation_url,
                'sync_record_code': record_code, 'sync_source_codes': source_codes,
                'raw_hash': hashlib.sha256(result.answer.encode()).hexdigest(),
                'discovery_execution_identity': execution_identity,
                **(job.get('discovery_snapshot') or {})}, evidence)
            saved.append(record['id'])
            with self.store.connect() as conn:
                conn.execute('UPDATE jobs SET observation_id=? WHERE id=?', (record['id'], job['id']))
        try:
            collector = self._collector(job['platform'], job['channel'], settings)
            sync_requested = bool(batch.get('sync_remote')) and not self.demo
            pipeline = GeoMonitorPipeline(settings, backend, {job['platform']: collector}, Console(file=StringIO()),
                dry_run=not sync_requested, schema=schema, capture_observer=capture)
            result = pipeline.process_job(prompt, job['platform'])
            status = 'completed' if result.status in ('success', 'dry-run') else result.status
            report = backend.sync_report() if sync_requested and backend and hasattr(backend, 'sync_report') else None
            sync_status = 'not_applicable' if self.demo else 'not_requested' if not sync_requested else ('synced' if not report else report['status'])
            if report and report['status'] == 'not_requested' and getattr(backend, 'use_feishu', False):
                sync_status = 'synced'
            if not self.demo and result.status in ('partial', 'failed'):
                sync_status = 'not_attempted'
            # A partial remote output means the overall job is partial too.
            if sync_status in ('partial', 'failed') and status == 'completed':
                status = 'partial'
            sync_error = '；'.join(safe_error(e.get('error', '同步失败')) for e in report.get('errors', [])) if report else ''
            error = result.message or sync_error
            self._finish_job(job, saved, status, error, sync_status, report, backend)
        except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
            message = safe_error(exc)
            if not saved:
                record = self.store.save_observation({'id': new_id('obs_'), 'brand_id': job['brand_id'], 'batch_id': batch['id'],
                    'job_id': job['id'], 'question_id': job['question_id'], 'question_version': job['question_version'],
                    'question': job['question'], 'platform': job['platform'], 'answer': '', 'status': 'failed',
                    'channel': job['channel'], 'error': message, 'is_mock': self.demo,
                    'effective_deep_mode': None, 'effective_web_search': None,
                    'effective_model': None, 'collector_implementation_id': None,
                    'effective_config_fingerprint': UNKNOWN_CONFIG_FINGERPRINT,
                    'sync_status': 'not_applicable' if self.demo else 'not_attempted', 'collected_at': now(),
                    **(job.get('discovery_snapshot') or {})})
                saved.append(record['id'])
            report = backend.sync_report() if backend and hasattr(backend, 'sync_report') else None
            attempted = bool(saved and self.store.get('observations', saved[0])['status'] == 'completed')
            reported_status = report.get('status') if report else None
            sync_status = 'not_applicable' if self.demo else 'not_requested' if not batch.get('sync_remote') else (
                reported_status if reported_status in ('partial', 'failed') else 'failed' if attempted else 'not_attempted')
            self._finish_job(job, saved, 'failed', message, sync_status, report, backend)

    def _finish_job(self, job, saved, status, error, sync_status, report, backend=None):
        if status not in ('completed', 'partial', 'failed', 'interrupted'):
            status = 'failed'
        with self.store.connect() as conn:
            conn.execute('UPDATE jobs SET status=?,error=?,finished_at=?,observation_id=? WHERE id=?',
                         (status, error or None, now(), saved[0] if saved else None, job['id']))
            for oid in saved:
                sync_error = dumps(report) if report else (error if sync_status in ('failed', 'partial') else None)
                conn.execute('UPDATE observations SET sync_status=?,sync_error=? WHERE id=?',
                             (sync_status, sync_error, oid))
                if not self.demo and sync_status not in ('not_attempted', 'not_requested'):
                    targets = report.get('stats', {}) if report else {}
                    for target in ('feishu', 'wecom'):
                        if not getattr(backend, 'use_' + target, False):
                            continue
                        relevant = {k: v for k, v in targets.items() if target in k}
                        target_status = sync_status
                        if target == 'wecom' and report:
                            target_status = report.get('status') if report.get('status') in ('synced', 'partial', 'failed') else (
                                'synced' if any(relevant.values()) else 'not_attempted')
                        if target == 'feishu' and sync_status == 'partial':
                            target_status = 'synced'
                        # Keep the complete per-job report, never imply atomic dual writes.
                        self.store.insert('sync_attempts', {'observation_id': oid, 'target': target,
                            'status': target_status, 'error': dumps({'stats': relevant, 'report': report}), 'created_at': now()}, conn)

    def run_next(self):
        with ExecutionLock(self.lock_path):
            with self.store.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                row = conn.execute("SELECT * FROM batches WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
                if row is None:
                    return False
                batch = self.store.decode(row)
                conn.execute("UPDATE batches SET status='running',started_at=? WHERE id=?", (now(), batch['id']))
                conn.execute(
                    "UPDATE discovery_windows SET status='open' WHERE batch_id=? AND status='planned'",
                    (batch['id'],),
                )
            try:
                if self.demo:
                    settings = type('DemoSettings', (), {'feishu_record_table_id': '', 'feishu_source_table_id': ''})()
                    backend, schema = None, None
                elif batch.get('sync_remote'):
                    settings, backend, schema = self._sync_backend()
                else:
                    from config.settings import get_settings
                    from core.schema import TableSchema
                    settings, backend, schema = get_settings(), None, TableSchema()
                jobs = self.store.list('jobs', include_mock=True, batch_id=batch['id'])
                for job in jobs:
                    if self.store.get('batches', batch['id'])['interrupt_requested']:
                        break
                    with self.store.connect() as conn:
                        conn.execute("UPDATE jobs SET status='running',started_at=?,attempts=attempts+1 WHERE id=?", (now(), job['id']))
                        conn.execute('UPDATE batches SET current_platform=? WHERE id=?', (job['platform'], batch['id']))
                    # A separate backend per job keeps sync outcomes local to that observation.
                    if not self.demo and batch.get('sync_remote'):
                        settings, backend, schema = self._sync_backend()
                    self._run_job(batch, job, settings, backend, schema)
                    self._update_progress(batch['id'])
                self._update_progress(batch['id'], finish=True)
                try:
                    from workbench.diagnostics import run_diagnostics
                    run_diagnostics(self.store, include_mock=self.demo)
                except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                    self.set_state('diagnostic_error', safe_error(exc))
            except Exception as exc:  # noqa: BLE001 - isolate external adapters; persist a sanitized error
                with self.store.connect() as conn:
                    conn.execute("UPDATE jobs SET status='failed',error=?,finished_at=? WHERE batch_id=? AND status IN ('queued','running')", (safe_error(exc), now(), batch['id']))
                    conn.execute('UPDATE batches SET error=? WHERE id=?', (safe_error(exc), batch['id']))
                self._update_progress(batch['id'], finish=True)
            return True

    def _update_progress(self, batch_id, finish=False):
        with self.store.connect() as conn:
            rows = conn.execute('SELECT status,error FROM jobs WHERE batch_id=?', (batch_id,)).fetchall()
            completed = sum(r['status'] == 'completed' for r in rows)
            partial = sum(r['status'] == 'partial' for r in rows)
            failed = sum(r['status'] in ('failed', 'partial') for r in rows)
            conn.execute('UPDATE batches SET completed=?,failed=? WHERE id=?', (completed, failed, batch_id))
            if finish:
                interrupted = conn.execute('SELECT interrupt_requested FROM batches WHERE id=?', (batch_id,)).fetchone()[0]
                status = 'interrupted' if interrupted else ('completed' if completed == len(rows) else 'partial' if completed or partial else 'failed')
                errors = list(dict.fromkeys(r['error'] for r in rows if r['error']))
                conn.execute('UPDATE batches SET status=?,error=?,finished_at=?,current_platform=NULL WHERE id=?', (status, '；'.join(errors) or None, now(), batch_id))
                if interrupted:
                    conn.execute("UPDATE jobs SET status='interrupted',error='用户中断，未执行',finished_at=? WHERE batch_id=? AND status='queued'", (now(), batch_id))
                syncs = [r[0] for r in conn.execute('SELECT sync_status FROM observations WHERE batch_id=?', (batch_id,))]
                batch = conn.execute('SELECT extra FROM batches WHERE id=?', (batch_id,)).fetchone()
                requested = bool(json.loads(batch['extra']).get('sync_remote')) if batch else False
                if self.demo:
                    sync = 'not_applicable'
                elif not requested:
                    sync = 'not_requested'
                elif syncs and all(s == 'synced' for s in syncs):
                    sync = 'synced'
                elif 'synced' in syncs or 'partial' in syncs:
                    sync = 'partial'
                elif 'failed' in syncs:
                    sync = 'failed'
                else:
                    sync = 'not_attempted'
                conn.execute('UPDATE batches SET sync_status=? WHERE id=?', (sync, batch_id))

    def worker_loop(self, stop_event, *, lock_held=False):
        """Run the worker loop.

        ``lock_held`` is set by the launcher when it already acquired
        ``worker.lock`` inside the startup gate; acquiring it twice in the same
        process would deadlock. Direct callers keep the original behaviour.
        """
        if lock_held:
            self._worker_loop(stop_event)
            return
        # Only the process holding worker.lock is allowed to recover stale runs.
        with ExecutionLock(self.store.path.parent / 'worker.lock'):
            self._worker_loop(stop_event)

    def _worker_loop(self, stop_event):
        heartbeat_stop = threading.Event()
        def heartbeat():
            while not heartbeat_stop.is_set():
                self.set_state('heartbeat', time.time())
                heartbeat_stop.wait(2)
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            recovered = False
            while not stop_event.is_set():
                try:
                    if not recovered:
                        with ExecutionLock(self.lock_path):
                            self.recover()
                        recovered = True
                    self.close_overdue_discovery_windows()
                    worked = self.run_next()
                except ExecutionBusy:
                    worked = False
                except (OSError, sqlite3.Error) as exc:
                    self.set_state('worker_error', safe_error(exc))
                    worked = False
                if not worked:
                    stop_event.wait(1)
        finally:
            heartbeat_stop.set()
            thread.join(timeout=3)
            self.set_state('heartbeat', 0)
