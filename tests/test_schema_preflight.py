"""core/schema.py 与 core/preflight.py 的契约与预检逻辑测试（不访问网络）。"""

import pytest

from core.schema import (
    PromptFields,
    RecordFields,
    SourceFields,
    TableSchema,
    apply_config_overrides,
)
from core.preflight import _build_requirements, _resolve_table_id, PreflightError


class TestDefaults:
    def test_default_field_names_match_base(self):
        """默认契约与当前 Base 实测字段名一致（2026-09 核实）。"""
        p, r, s = PromptFields(), RecordFields(), SourceFields()
        assert p.prompt == "评测Prompt"
        assert p.platforms == "目标测试平台"
        assert r.exposure == "品牌露出状态"
        assert r.write_status == "写入状态"
        assert r.brand_source_urls == "命中品牌信源网址"
        assert s.link_eval == "来源评估"
        assert s.url == "信源链接"

    def test_frozen_fields(self):
        with pytest.raises(Exception):
            RecordFields().score = "x"


class TestApplyConfigOverrides:
    def test_table_override(self):
        schema = TableSchema()
        applied = apply_config_overrides(schema, {"TABLE_RECORD": "tblNew"})
        assert schema.table_record == "tblNew"
        assert applied == ["TABLE_RECORD"]

    def test_field_override_by_default_name(self):
        """「角色.默认中文字段名=新名」覆盖生效。"""
        schema = TableSchema()
        apply_config_overrides(schema, {"RECORD.测试平台": "平台"})
        assert schema.record.platform == "平台"
        # 其他字段不受影响
        assert schema.record.score == "评估得分"

    def test_field_override_by_attr_name(self):
        schema = TableSchema()
        apply_config_overrides(schema, {"SOURCE.url": "链接地址"})
        assert schema.source.url == "链接地址"

    def test_unknown_key_ignored(self):
        schema = TableSchema()
        applied = apply_config_overrides(schema, {"FOO": "bar", "BAD.KEY": "v"})
        assert applied == []
        assert schema.record.platform == "测试平台"

    def test_unknown_field_ignored(self):
        schema = TableSchema()
        applied = apply_config_overrides(schema, {"PROMPT.不存在的字段": "x"})
        assert applied == []


class TestResolveTableId:
    def _schema(self, **kwargs):
        return TableSchema(**kwargs)

    def test_config_table_wins(self):
        schema = self._schema(table_record="tblFromConfig")
        tid, origin = _resolve_table_id(schema, "RECORD", "tblFromEnv")
        assert tid == "tblFromConfig"
        assert origin == "系统配置表"

    def test_env_fallback(self):
        schema = self._schema()
        tid, origin = _resolve_table_id(schema, "SOURCE", "tblFromEnv")
        assert tid == "tblFromEnv"
        assert origin == ".env"

    def test_missing_raises(self):
        with pytest.raises(PreflightError):
            _resolve_table_id(self._schema(), "PROMPT", None)


class TestRequirements:
    def test_requirements_cover_all_write_fields(self):
        """预检规则必须覆盖三张表的全部契约字段，防止加字段忘加校验。"""
        schema = TableSchema()
        _build_requirements(schema)
        from core.preflight import _REQUIREMENTS

        for role, expected in (
            ("PROMPT", schema.prompt),
            ("RECORD", schema.record),
            ("SOURCE", schema.source),
        ):
            _, fields_obj, type_map = _REQUIREMENTS[role]
            assert fields_obj == expected
            contract_names = set(vars(expected).values())
            # type_map 的键应为契约字段名的子集（排除纯关联字段）
            assert set(type_map) <= contract_names

    def test_brand_source_urls_in_record_requirements(self):
        """「命中品牌信源网址」必须纳入预检校验且期望超链接类型（15）。"""
        schema = TableSchema()
        _build_requirements(schema)
        from core.preflight import _REQUIREMENTS

        _, _, type_map = _REQUIREMENTS["RECORD"]
        assert type_map[schema.record.brand_source_urls] == {15}

    def test_optional_fields_can_degrade(self):
        """可降级字段缺失时不报错，只记入报告（write_status 历史表从未用过）。"""
        from core.preflight import _OPTIONAL_FIELDS

        schema = TableSchema()
        _build_requirements(schema)
        assert schema.record.write_status in _OPTIONAL_FIELDS
        assert schema.record.brand_source_urls in _OPTIONAL_FIELDS
        # 必填字段不得进入可降级清单
        assert schema.record.exposure not in _OPTIONAL_FIELDS


class TestBrandHitCondition:
    """「命中品牌信源网址」写入条件的契约：露出 != 未提及 或 质检 != 其他。"""

    def test_hit_sets_consistent_with_options(self):
        from core.schema import (
            BRAND_EXPOSURE_OPTIONS,
            BRAND_HIT_ENTITY_QC,
            BRAND_HIT_EXPOSURE,
            ENTITY_QC_OPTIONS,
        )

        assert BRAND_HIT_EXPOSURE == {"首位推荐", "包含推荐", "仅背景提及"}
        assert BRAND_HIT_ENTITY_QC == {"准确识别为出品/子品牌", "误判为代工厂/OEM", "英文拼写错误HERBS"}
        assert "未提及" not in BRAND_HIT_EXPOSURE
        assert "其他" not in BRAND_HIT_ENTITY_QC
        # 与选项契约保持同步（改名时这里先炸）
        assert BRAND_HIT_EXPOSURE | {"未提及"} == set(BRAND_EXPOSURE_OPTIONS)
        assert BRAND_HIT_ENTITY_QC | {"其他"} == set(ENTITY_QC_OPTIONS)
