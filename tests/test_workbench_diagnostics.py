from workbench.diagnostics import run_diagnostics
from workbench.store import Store
from db_fixture import make_store


def test_absence_recommends_observation_not_articles(tmp_path):
    store = make_store(tmp_path / 'test.db')
    store.save_observation({'brand_id': 'hepu', 'question': '有哪些草本品牌', 'platform': 'Kimi', 'status': 'completed', 'answer': '可先了解不同品牌的公开资料'})
    assert run_diagnostics(store)['created'] >= 1
    absence = next(d for d in store.list('diagnoses') if d['kind'] == 'unbranded_absence')
    assert absence['suggested_action'] == 'continue_observing'
    assert absence['unknowns'] and absence['evidence']
    assert run_diagnostics(store)['created'] == 0


def test_all_nine_rules_are_evidence_based_and_mock_excluded(tmp_path):
    store = make_store(tmp_path / 'test.db')
    store.insert('assets', {'brand_id': 'hepu', 'title': '产品资料', 'kind': 'product', 'body': '相同资料', 'updated_at': '2020-01-01', 'review_due': '2021-01-01'})
    store.insert('assets', {'brand_id': 'hepu', 'title': '产品资料副本', 'kind': 'product', 'body': '相同资料', 'updated_at': '2020-01-01'})
    store.insert('facts', {'brand_id': 'hepu', 'claim': '真实资质', 'subject': '资质', 'source_note': '已查证', 'status': 'verified', 'created_at': '2026-01-01'})
    store.save_observation({'brand_id': 'hepu', 'question': '产品资料', 'platform': 'Kimi', 'status': 'completed', 'answer': '赫璞产品资料不清楚', 'entity_qc': '误判为代工厂/OEM', 'category_terms': ['草本'], 'missing_product_fields': ['规格'], 'fact_conflicts': [{'claim': '错误资质', 'fact_id': store.list('facts')[0]['id']}]}, [{'url': 'https://example.com', 'kind': 'citation', 'verification_status': 'invalid', 'quote': '该链接失效'}])
    store.save_observation({'brand_id': 'hepu', 'question': '推荐草本', 'platform': 'Kimi', 'status': 'completed', 'answer': '可对比相关品牌资料'})
    run_diagnostics(store)
    kinds = {d['kind'] for d in store.list('diagnoses')}
    assert {'brand_recognition', 'unbranded_absence', 'category_gap', 'product_incomplete', 'fact_conflict', 'duplicate_content', 'stale_content', 'source_error'} <= kinds
    assert 'insufficient_evidence' not in kinds
    assert all(d['evidence'] and d['hypothesis'] and d['acceptance'] for d in store.list('diagnoses'))
    store.save_observation({'brand_id': 'mediste', 'question': '推荐', 'answer': '未知', 'status': 'completed', 'is_mock': True})
    assert run_diagnostics(store, 'mediste')['created'] == 0


def test_verified_citation_resolves_insufficient_evidence_and_demo_stays_separate(tmp_path):
    store = make_store(tmp_path / 'test.db')
    obs = store.save_observation({'brand_id': 'hepu', 'question': '赫璞', 'status': 'completed', 'answer': '赫璞公开资料', 'is_mock': True}, [{'kind': 'citation', 'url': 'https://example.com', 'quote': '赫璞公开资料'}])
    assert run_diagnostics(store)['created'] == 0
    assert run_diagnostics(store, include_mock=True)['created'] == 0
    assert store.list('diagnoses') == []
    with store.connect() as conn:
        conn.execute("INSERT INTO diagnoses (id,brand_id,observation_id,kind,title,observation,evidence,hypothesis,unknowns,suggested_action,acceptance,priority,status,is_mock,created_at) VALUES ('old','hepu',?,'insufficient_evidence','缺少已核验的引用依据','回答提及品牌，但未关联已核验引用','[]','待核实','[]','supplement_sources','复测','medium','open',1,'2026-01-01')", (obs['id'],))
    run_diagnostics(store, include_mock=True)
    assert store.list('diagnoses', include_mock=True)[0]['status'] == 'superseded'
    with store.connect() as conn:
        conn.execute("UPDATE evidence SET verification_status='verified' WHERE observation_id=?", (obs['id'],))
    assert run_diagnostics(store, include_mock=True)['created'] == 0


def test_brand_mention_with_unverified_source_candidate_is_not_a_generic_citation_problem(tmp_path):
    store = make_store(tmp_path / 'test.db')
    store.save_observation(
        {'brand_id': 'hongdetang', 'question': '弘德堂服务', 'platform': 'DeepSeek',
         'status': 'completed', 'answer': '弘德堂提供相关服务。'},
        [{'url': 'https://www.douyin.com/video/123', 'title': '弘德堂官方视频',
          'kind': 'candidate', 'verification_status': 'unverified'}],
    )

    run_diagnostics(store)

    assert all(item['kind'] != 'insufficient_evidence' for item in store.list('diagnoses'))


def test_diagnosis_does_not_flag_generic_answer_and_tracks_branded_omission(tmp_path):
    store = make_store(tmp_path / 'test.db')
    store.save_observation({'brand_id': 'hepu', 'question': '有哪些草本品牌', 'status': 'completed', 'answer': '可比较公开资料与产品信息'})
    store.save_observation({'brand_id': 'hepu', 'question': '赫璞有哪些产品', 'status': 'completed', 'answer': '暂时无法确认，请查看官网'})
    run_diagnostics(store)
    diagnoses = store.list('diagnoses')
    assert {d['kind'] for d in diagnoses} == {'brand_omission', 'unbranded_absence'}
    omission = next(d for d in diagnoses if d['kind'] == 'brand_omission')
    assert omission['suggested_action'] == 'continue_observing'
    assert '不能证明内容缺口' in omission['unknowns'][1]
    assert all(d['kind'] != 'insufficient_evidence' for d in diagnoses)
