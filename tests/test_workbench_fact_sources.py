from workbench.fact_sources import scan_fact_source_candidates


def test_fact_source_scan_is_brand_scoped_and_uses_stable_excerpt_id(tmp_path):
    root = tmp_path / 'sources'
    root.mkdir()
    source = root / 'hepu.md'
    source.write_text(
        '# 品牌事实\n\n- 【已确认】赫璞 HEPU 是美华康辰出品的子品牌。\n'
        '- 【当前策略】产品动态写作前必须核验。\n\n产品名称：赫璞舒络油\n', encoding='utf-8')

    first = scan_fact_source_candidates('hepu', [root])['candidates']
    second = scan_fact_source_candidates('hepu', [root])['candidates']

    assert len(first) == 2
    assert all(item['brand_id'] == 'hepu' for item in first)
    assert [item['id'] for item in first] == [item['id'] for item in second]
    assert all(item['source_path'] == str(source.resolve()) for item in first)
    assert all(item['line_start'] >= 1 and item['source_excerpt'] for item in first)
    assert all('当前策略' not in item['claim'] for item in first)


def test_fact_source_scan_skips_private_and_non_markdown_files(tmp_path):
    root = tmp_path / 'sources'
    root.mkdir()
    (root / '.env').write_text('API_KEY=not-a-fact', encoding='utf-8')
    (root / 'keys.md').write_text('API_KEY=not-a-fact', encoding='utf-8')
    (root / 'notes.txt').write_text('一条普通资料。', encoding='utf-8')

    assert scan_fact_source_candidates('mediste', [root])['candidates'] == []


def test_fact_source_scan_preserves_structured_canonical_evidence(tmp_path):
    canonical = tmp_path / '_canonical' / 'instructions'
    canonical.mkdir(parents=True)
    source = canonical / 'FACT-V1-test.yaml'
    source.write_text(
        '{"entity_key":"company:弘德堂","field":"registered_name","value":"郑州弘德堂健康产业有限公司",'
        '"sources":["营业执照.pdf"],"human_decision":"approve_as_scoped_instruction_evidence"}',
        encoding='utf-8',
    )

    result = scan_fact_source_candidates('hongdetang', [canonical.parent])['candidates']

    assert len(result) == 1
    assert 'registered_name：郑州弘德堂健康产业有限公司' in result[0]['claim']
    assert '营业执照.pdf' in result[0]['source_excerpt']
    assert result[0]['source_kind'] == 'canonical_fact_record'
