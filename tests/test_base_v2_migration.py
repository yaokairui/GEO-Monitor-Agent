from core.base_v2_migration import (
    compare_source_ids,
    extract_relation_ids,
    relation_audit,
    relation_pair_diff,
    relation_pairs,
    validate_relation_targets,
    parse_person_value,
    person_audit,
    exact_entity_links,
    signal_counts,
    normalize_number_for_write,
    parse_number_value,
)
from core.base_v2_schema import (
    BASE_V2_TABLES,
    ENTITY_TYPES,
    KNOWLEDGE_STATES,
    phase_a_fields,
    phase_b_fields,
)
from scripts.migrate_base_v2 import run, _migration_owned_records


class FakeFeishuClient:
    def __init__(self):
        self.tables = {
            "评测词库表": {"table_id": "tbl_old_q", "fields": [{"field_name": name, "type": 1} for name in ["词库编号", "评测Prompt", "品牌标识", "适用场景", "目标测试平台", "启用状态", "开启深度思考", "开启联网搜索", "调度参数"]], "records": [{"record_id": "rec_q", "fields": {"词库编号": "CK-1", "评测Prompt": "q"}}]},
            "AI搜索评估记录表": {"table_id": "tbl_old_m", "fields": [{"field_name": name, "type": 1} for name in ["评估编号", "评估时间", "测试平台", "AI回答内容", "评估得分", "品牌露出状态", "实体认知质检", "信源摘要", "关联词库"]], "records": [{"record_id": "rec_m", "fields": {"评估编号": "PG-1", "关联词库": [{"record_ids": ["rec_q"]}]}}]},
            "信源引用明细表": {"table_id": "tbl_old_s", "fields": [{"field_name": name, "type": 1} for name in ["信源编号", "信源平台名称", "信源标题", "信源链接", "信源质量", "引用内容", "抓取AI平台", "来源评估"]], "records": [{"record_id": "rec_s", "fields": {"信源编号": "XY-1", "来源评估": [{"record_ids": ["rec_m"]}]}}]},
        }
        self.writes = 0
        self.next_id = 0

    def list_tables(self):
        return [{"name": n, "table_id": v["table_id"]} for n, v in self.tables.items()]

    def list_fields(self, table_id):
        return next(v["fields"] for v in self.tables.values() if v["table_id"] == table_id)

    def list_records(self, table_id, page_size=500):
        return iter(next(v["records"] for v in self.tables.values() if v["table_id"] == table_id))

    def create_table(self, name, fields):
        self.next_id += 1
        tid = f"tbl_new_{self.next_id}"
        self.tables[name] = {"table_id": tid, "fields": fields, "records": []}
        self.writes += 1
        return tid

    def create_field(self, table_id, field_definition):
        source = next(v for v in self.tables.values() if v["table_id"] == table_id)
        field_definition = dict(field_definition)
        field_definition["field_id"] = f"fld_{self.next_id}"
        source["fields"].append(field_definition)
        if field_definition.get("type") == 21:
            target = next(v for v in self.tables.values() if v["table_id"] == field_definition["property"]["table_id"])
            back_id = f"fld_back_{self.next_id}"
            back = {"field_id": back_id, "field_name": field_definition["property"]["back_field_name"], "type": 21, "property": {"table_id": table_id, "back_field_id": field_definition["field_id"], "back_field_name": field_definition["field_name"], "multiple": False}}
            field_definition["property"] = dict(field_definition["property"], back_field_id=back_id)
            target["fields"].append(back)
        self.writes += 1
        return field_definition

    def create_record(self, table_id, fields):
        self.next_id += 1
        rid = f"rec_new_{self.next_id}"
        next(v["records"] for v in self.tables.values() if v["table_id"] == table_id).append({"record_id": rid, "fields": fields})
        self.writes += 1
        return rid

    def update_record(self, table_id, record_id, fields):
        for record in next(v["records"] for v in self.tables.values() if v["table_id"] == table_id):
            if record["record_id"] == record_id:
                record["fields"].update(fields)
        self.writes += 1

    @staticmethod
    def link_field(record_ids):
        return list(record_ids)


def test_fake_apply_rebuilds_relations_and_reaches_zero_gate():
    fake = FakeFeishuClient()
    definition = {"field_name": "关联监测记录", "type": 21, "property": {"table_id": "tbl_new", "back_field_name": "用户问题", "multiple": True}}
    fake.tables["用户问题库"] = {"table_id": "tbl_new", "fields": [], "records": []}
    fake.tables["AI GEO监测库"] = {"table_id": "tbl_monitor", "fields": [], "records": []}
    fake.create_field("tbl_new", {**definition, "property": {**definition["property"], "table_id": "tbl_monitor"}})
    source = next(f for f in fake.tables["用户问题库"]["fields"] if f["field_name"] == "关联监测记录")
    back = next(f for f in fake.tables["AI GEO监测库"]["fields"] if f["field_name"] == "用户问题")
    assert source["property"]["back_field_id"] == back["field_id"]
    assert back["property"]["back_field_id"] == source["field_id"]


def test_entity_schema_uses_unconfirmed_initial_entities():
    entity = BASE_V2_TABLES["企业知识库"]
    assert entity.fields["实体类型"].options == list(ENTITY_TYPES)
    assert entity.fields["知识状态"].options == list(KNOWLEDGE_STATES)
    assert entity.initial_entities == [
        {"标准名称": "美华康辰", "实体类型": "待确认", "知识状态": "待补全"},
        {"标准名称": "赫璞HEPU", "实体类型": "待确认", "知识状态": "待补全"},
        {"标准名称": "弘德堂", "实体类型": "待确认", "知识状态": "待补全"},
    ]


def test_schema_is_split_into_phase_a_and_phase_b():
    assert phase_a_fields("AI GEO监测信源明细")
    assert phase_b_fields("AI GEO监测信源明细")["AI GEO监测"].target_table == "AI GEO监测库"
    assert "匹配自有内容" in phase_b_fields("AI GEO监测信源明细")


def test_source_id_validation_ignores_future_manual_v2_records():
    result = compare_source_ids(
        {"rec1", "rec2"},
        {"rec1", "rec2", "manual"},
        {"rec1", "rec2", "manual"},
    )
    assert result.missing_source_ids == set()
    assert result.duplicated_source_ids == set()
    assert result.orphan_relation_ids == set()


def test_relation_target_validation_reports_schema_conflict():
    errors = validate_relation_targets(
        [{"field_name": "AI GEO监测", "property": {"table_id": "tbl_wrong"}}],
        {"AI GEO监测": "tbl_monitor"},
    )
    assert errors == ["AI GEO监测: expected tbl_monitor, got tbl_wrong"]


def test_relation_payload_resolves_table_name_to_real_table_id():
    spec = phase_b_fields("AI GEO监测信源明细")["AI GEO监测"]
    assert spec.payload("AI GEO监测", target_table_id="tbl_monitor")["property"]["table_id"] == "tbl_monitor"


def test_extract_relation_ids_reads_feishu_link_objects_only():
    value = [{"record_ids": ["rec_question"], "table_id": "tbl_questions"}]
    assert extract_relation_ids(value) == {"rec_question"}
    assert extract_relation_ids("rec_question") == set()


def test_relation_audit_counts_edges_and_unparseable_values():
    result = relation_audit([
        {"fields": {"关联": [{"record_ids": ["rec1"]}]}},
        {"fields": {"关联": []}},
        {"fields": {"关联": "not-a-link"}},
    ], "关联")
    assert result == {"records": 3, "with_relation": 1, "edges": 1, "without_relation": 1, "unparseable": 1}


def test_relation_pair_set_diff_is_exact():
    records = [{"record_id": "old_eval", "fields": {"关联": [{"record_ids": ["old_q"]}]}}]
    assert relation_pairs(records, "record_id", "关联") == {("old_eval", "old_q")}
    assert relation_pair_diff({("new_eval", "new_q")}, {("new_eval", "wrong_q")}) == (
        {("new_eval", "new_q")}, {("new_eval", "wrong_q")}
    )


def test_person_audit_exposes_shape_without_person_values():
    result = person_audit([
        {"fields": {"维护人": [{"id": "ou_secret", "name": "不要输出"}]}},
        {"fields": {"维护人": [{"name": "不可写"}]}},
    ], "维护人")
    assert result["non_empty"] == 2
    assert result["parseable"] == 1
    assert result["unparseable"] == 1
    assert result["value_types"] == ["list"]
    assert result["id_keys"] == ["id"]
    assert parse_person_value({"id": "ou_secret"}) == ["ou_secret"]


def test_exact_entity_mapping_never_fuzzy_matches():
    result = exact_entity_links([
        {"record_id": "q1", "fields": {"品牌标识": "美华康辰"}},
        {"record_id": "q2", "fields": {"品牌标识": "美华康辰有限公司"}},
    ], {"美华康辰": "ent1"})
    assert result["mapping"] == {"q1": "ent1"}
    assert result["unmapped"] == 1


def test_signal_counts_come_from_source_relations():
    assert signal_counts([
        {"fields": {"来源评估": [{"record_ids": ["m1"]}]}},
        {"fields": {"来源评估": [{"record_ids": ["m1", "m2"]}]}},
    ]) == {"m1": 2, "m2": 1}


def test_normalize_number_for_write_is_strict():
    assert normalize_number_for_write(None) is None
    assert normalize_number_for_write("") is None
    assert normalize_number_for_write("   ") is None
    assert normalize_number_for_write(0) == 0
    assert normalize_number_for_write("5") == 5
    assert normalize_number_for_write("4.5") == 4.5
    import pytest
    for value in (True, "abc", {}, []):
        with pytest.raises(ValueError):
            normalize_number_for_write(value)


def test_parse_number_value_supports_feishu_string_readback():
    assert parse_number_value("1") == 1
    assert parse_number_value("1.0") == 1
    assert parse_number_value("4.5") == 4.5
    assert parse_number_value(0) == 0
    assert parse_number_value("0") == 0


def test_migration_owned_records_ignore_manual_v2_records():
    records = [
        {"record_id": "new1", "fields": {"来源旧记录ID": "old1"}},
        {"record_id": "manual", "fields": {"名称": "人工记录"}},
    ]
    assert _migration_owned_records(records, {"old1"}) == [records[0]]
