from collections import defaultdict

from core.base_v2_migration import extract_relation_ids
from core.base_v2_schema import BASE_V2_TABLES, phase_a_fields, relation_edges
from scripts.migrate_base_v2 import run


class MigrationFakeFeishuClient:
    """In-memory Feishu-like client for the apply happy path."""
    def __init__(self, fail_rule=None):
        self.tables = {}; self.create_counts_by_table = defaultdict(int); self.update_counts_by_table = defaultdict(int); self._next = 0
        self.fail_rule = fail_rule; self._fail_hits = 0
        self._sources(); self._schema()

    def disable_failure(self): self.fail_rule = None

    def _maybe_fail(self, operation, table_id):
        rule = self.fail_rule
        if not rule or rule.get("operation") != operation: return
        table = next(n for n,t in self.tables.items() if t["table_id"] == table_id)
        if rule.get("table") != table: return
        if self._fail_hits >= rule.get("after", 0):
            self._fail_hits += 1; self.fail_rule = None
            raise RuntimeError("injected failure")
        self._fail_hits += 1

    def _sources(self):
        q = ["词库编号","评测Prompt","品牌标识","适用场景","目标测试平台","启用状态","开启深度思考","开启联网搜索","调度参数","维护人"]
        m = ["评估编号","评估时间","测试平台","AI回答内容","评估得分","品牌露出状态","实体认知质检","信源摘要","关联词库"]
        s = ["信源编号","信源平台名称","信源标题","信源链接","信源质量","引用内容","抓取AI平台","来源评估","标记人","父记录"]
        self.tables={"评测词库表":{"table_id":"oldq","fields":[{"field_name":x,"type":1} for x in q],"records":[{"record_id":f"oq{i}","fields":{"词库编号":f"CK-{i}","评测Prompt":f"Q{i}","品牌标识":b,"维护人":[{"id":"u1"}] if i==1 else []}} for i,b in enumerate(("美华康辰","赫璞HEPU","弘德堂"),1)]},"AI搜索评估记录表":{"table_id":"oldm","fields":[{"field_name":x,"type":1} for x in m],"records":[{"record_id":f"om{i}","fields":{"评估编号":f"PG-{i}","关联词库":[{"record_ids":[f"oq{i}"]}] if i<4 else []}} for i in range(1,5)]},"信源引用明细表":{"table_id":"olds","fields":[{"field_name":x,"type":1} for x in s],"records":[{"record_id":f"os{i}","fields":{"信源编号":f"XY-{i}","来源评估":[{"record_ids":[f"om{1+(i%3)}"]}],"标记人":[],"父记录":[]}} for i in range(1,7)]}}

    def _schema(self):
        for name in BASE_V2_TABLES:
            fields=[]
            for fname,spec in phase_a_fields(name).items():
                prop=dict(spec.property)
                if spec.options: prop["options"]=[{"name":x} for x in spec.options]
                fields.append({"field_id":f"fld_{name}_{fname}","field_name":fname,"type":spec.type,"property":prop})
            self.tables[name]={"table_id":f"v2_{len(self.tables)}","fields":fields,"records":[]}
        ids={n:t["table_id"] for n,t in self.tables.items()}
        for e in relation_edges():
            sf={"field_id":f"fld_{e.source_table}_{e.source_field}","field_name":e.source_field,"type":21,"property":{"table_id":ids[e.target_table],"back_field_name":e.back_field_name,"multiple":e.source_multiple}}
            if e.source_table==e.target_table: sf["property"]["back_field_id"]="self-back"; self.tables[e.source_table]["fields"].append(sf); continue
            bf={"field_id":f"fld_{e.target_table}_{e.back_field_name}","field_name":e.back_field_name,"type":21,"property":{"table_id":ids[e.source_table],"back_field_id":sf["field_id"],"back_field_name":e.source_field,"multiple":e.source_multiple}}
            sf["property"]["back_field_id"]=bf["field_id"]; self.tables[e.source_table]["fields"].append(sf); self.tables[e.target_table]["fields"].append(bf)

    def list_tables(self): return [{"name":n,"table_id":t["table_id"]} for n,t in self.tables.items()]
    def list_fields(self,tid): return next(t["fields"] for t in self.tables.values() if t["table_id"]==tid)
    def list_records(self,tid,page_size=500):
        t=next(t for t in self.tables.values() if t["table_id"]==tid); out=[]
        for record in t["records"]:
            fields=dict(record["fields"])
            for f in t["fields"]:
                if f.get("type") == 2 and isinstance(fields.get(f["field_name"]), (int,float)) and not isinstance(fields.get(f["field_name"]), bool):
                    fields[f["field_name"]]=str(fields[f["field_name"]])
            out.append({"record_id":record["record_id"],"fields":fields})
        return iter(out)
    def create_table(self,*a,**k): raise AssertionError("prebuilt schema")
    def create_field(self,*a,**k): raise AssertionError("prebuilt schema")
    def create_record(self,tid,fields):
        self._maybe_fail("create_record", tid)
        t=next(t for t in self.tables.values() if t["table_id"]==tid); self._next+=1; rid=f"new_{self._next}"; stored={}
        for key,value in fields.items():
            field=next((f for f in t["fields"] if f["field_name"]==key), None)
            stored[key]=self._normalize_field_value(field, value)
        t["records"].append({"record_id":rid,"fields":stored}); self.create_counts_by_table[tid]+=1; return rid

    @staticmethod
    def _normalize_field_value(field, value):
        if field and field.get("type") == 2:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise RuntimeError("NumberFieldConvFail")
            return value
        if field and field.get("type") == 11 and isinstance(value, list):
            return [{"id": item} if isinstance(item, str) else item for item in value]
        return value
    def update_record(self,tid,rid,fields):
        self._maybe_fail("update_record", tid)
        t=next(t for t in self.tables.values() if t["table_id"]==tid); r=next(r for r in t["records"] if r["record_id"]==rid)
        for name,value in fields.items():
            f=next((f for f in self.list_fields(tid) if f["field_name"]==name),None)
            if f and f["type"]==21: self._relation(tid,rid,f,value)
            else: r["fields"][name]=self._normalize_field_value(f, value)
        self.update_counts_by_table[tid]+=1
    def _relation(self,tid,rid,f,value):
        r=next(r for t in self.tables.values() for r in t["records"] if r["record_id"]==rid); old=extract_relation_ids(r["fields"].get(f["field_name"],[])); new=extract_relation_ids(value); r["fields"][f["field_name"]]=[{"record_ids":sorted(new)}] if new else []
        bid=f["property"].get("back_field_id");
        if not bid:return
        target=next(t for t in self.tables.values() if t["table_id"]==f["property"]["table_id"]); back=next(x for x in target["fields"] if x["field_id"]==bid)
        for tr in target["records"]:
            ids=extract_relation_ids(tr["fields"].get(back["field_name"],[])); ids.discard(rid)
            if tr["record_id"] in new: ids.add(rid)
            tr["fields"][back["field_name"]]=[{"record_ids":sorted(ids)}] if ids else []
    @staticmethod
    def link_field(ids): return [{"record_ids":list(ids)}] if ids else []

    @staticmethod
    def person_field(ids): return [{"id": person_id} for person_id in ids]


def test_full_apply_happy_path_and_second_run_idempotence():
    fake=MigrationFakeFeishuClient(); first=run(apply=True,client=fake)
    before={n:len(list(fake.list_records(t["table_id"]))) for n,t in fake.tables.items()}
    second=run(apply=True,client=fake)
    after={n:len(list(fake.list_records(t["table_id"]))) for n,t in fake.tables.items()}
    assert first["writes_performed"] and second["writes_performed"] and before==after
    for n in ("用户问题库","AI GEO监测库","AI GEO监测信源明细"):
        rs=list(fake.list_records(fake.tables[n]["table_id"])); ids=[r["fields"].get("来源旧记录ID") for r in rs]; assert len(ids)==len(set(ids))


def _owned_count(fake, name):
    tid = fake.tables[name]["table_id"]
    return len(list(fake.list_records(tid)))


def test_partial_questions_resume_keeps_partial_records():
    fake = MigrationFakeFeishuClient({"operation": "create_record", "table": "用户问题库", "after": 1})
    try:
        run(apply=True, client=fake)
    except RuntimeError as exc:
        assert str(exc) == "injected failure"
    assert _owned_count(fake, "用户问题库") == 1
    fake.disable_failure()
    report = run(apply=True, client=fake)
    assert _owned_count(fake, "用户问题库") == 3
    assert not any(report["duplicated_source_ids"].values())


def test_partial_monitors_resume_keeps_partial_records():
    fake = MigrationFakeFeishuClient({"operation": "create_record", "table": "AI GEO监测库", "after": 1})
    try:
        run(apply=True, client=fake)
    except RuntimeError as exc:
        assert str(exc) == "injected failure"
    assert _owned_count(fake, "AI GEO监测库") == 1
    fake.disable_failure()
    run(apply=True, client=fake)
    assert _owned_count(fake, "AI GEO监测库") == 4


def test_partial_sources_resume_keeps_partial_records():
    fake = MigrationFakeFeishuClient({"operation": "create_record", "table": "AI GEO监测信源明细", "after": 2})
    try:
        run(apply=True, client=fake)
    except RuntimeError as exc:
        assert str(exc) == "injected failure"
    assert _owned_count(fake, "AI GEO监测信源明细") == 2
    fake.disable_failure()
    run(apply=True, client=fake)
    assert _owned_count(fake, "AI GEO监测信源明细") == 6
