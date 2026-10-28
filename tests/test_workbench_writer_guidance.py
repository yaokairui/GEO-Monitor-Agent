from workbench.writer_guidance import get_writer_guidance


def test_writer_guidance_reads_brand_specific_skill_rules(tmp_path):
    skill = tmp_path / 'skill'
    (skill / 'references' / 'entities').mkdir(parents=True)
    (skill / 'briefs').mkdir()
    (skill / 'SKILL.md').write_text(
        '# Skill\n## 三层内容资产\n问题、周计划和文章分开管理。\n\n'
        '## 选题与写作流程\n必须记录信息增量。\n\n## 文件地图\n忽略本节。', encoding='utf-8')
    (skill / 'references' / '选题库工作流.md').write_text(
        '# 工作流\n真实用户问题和策略假设要区分。', encoding='utf-8')
    (skill / 'references' / 'entities' / '赫璞-hepu.md').write_text(
        '# HEPU\n动态产品状态须在写作时核验。', encoding='utf-8')
    (skill / 'briefs' / '赫璞.brief.md').write_text(
        '# HEPU brief\n不应把历史提案写成当前事实。', encoding='utf-8')

    guidance = get_writer_guidance('hepu', skill_root=skill)

    assert guidance['available'] is True
    assert '问题、周计划和文章分开管理' in guidance['references_text']
    assert '忽略本节' not in guidance['references_text']
    assert '动态产品状态须在写作时核验' in guidance['references_text']
    assert any(path.endswith('references/entities/赫璞-hepu.md') for path in guidance['sources'])
    assert guidance['handoff']['version'] == guidance['version']


def test_writer_guidance_reports_missing_skill_without_crashing(tmp_path):
    guidance = get_writer_guidance('mediste', skill_root=tmp_path / 'missing')
    assert guidance['available'] is False
    assert guidance['references_text'] == ''
    assert guidance['sources'] == []
