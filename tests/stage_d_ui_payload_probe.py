"""Feed a front-end generated PATCH body to the real Stage D API.

The Stage D web form and the Stage D DTO live in two languages, so a mocked
``fetch`` can never prove that the payload the form produces is acceptable to
the server. This probe closes that gap: it builds a migrated temporary
database, creates a Draft through the real API, then PATCHes the *exact* body
the browser sent.

Usage::

    .venv/bin/python tests/stage_d_ui_payload_probe.py <payload.json>

``payload.json`` is ``{"patch": {...}}``. The probe rewrites
``expected_version`` with the freshly created Unit's version (the form reads it
from the loaded detail), prints ``{"status": ..., "body": ...}`` on stdout and
always exits 0 — the caller asserts on ``status``.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from db_fixture import make_store  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from workbench.api import create_app  # noqa: E402

BRAND = 'hepu'


class RuntimeStub:
    demo = False

    def health(self):
        return {'status': 'ok', 'demo': False, 'worker_alive': False}


BASE_UNIT = {
    'brand_id': BRAND,
    'code': 'UI-CONTRACT-1',
    'title': 'UI 契约草案',
    'objective': '验证前端 PATCH 载荷可被真实 DTO 接受',
    'business_context': '季度 GEO 目标',
    'scope': {'platforms': ['知乎'], 'coverage': ['搜索'],
              'sample_types': ['标准样本'], 'window_days': 14},
    'success_criteria': [
        {'criterion_id': 'c1', 'kind': 'qualitative', 'description': '回答提到品牌',
         'required': True}],
    'metric_targets': [{'metric': 'score', 'comparison': 'gte', 'target_value': 60}],
    'acceptance_policy': {'required_retests': 1, 'max_waivers': 0,
                          'baseline_window_days': 30, 'manual_review_required': False,
                          'require_quality_statement': False, 'allowed_alternatives': []},
    'intent_ids': [],
    'question_scope': [],
    'actor_label': 'ui-test',
}


def main() -> int:
    payload_path = Path(sys.argv[1])
    patch = json.loads(payload_path.read_text())['patch']
    with tempfile.TemporaryDirectory() as tmp:
        store = make_store(Path(tmp) / 'ui_contract.db')
        client = TestClient(create_app(store, RuntimeStub()), base_url='http://localhost')
        created = client.post('/api/optimization-units', json=BASE_UNIT)
        if created.status_code != 201:
            print(json.dumps({'status': created.status_code, 'body': created.json(),
                              'stage': 'create'}, ensure_ascii=False))
            return 0
        unit = created.json()
        patch['expected_version'] = unit['row_version']
        response = client.patch(f"/api/optimization-units/{unit['id']}", json=patch)
        body = response.json() if 'json' in response.headers.get('content-type', '') \
            else {'text': response.text}
        print(json.dumps({'status': response.status_code, 'body': body,
                          'stage': 'patch'}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
