# Build real prompts per Oracle batch stage. Read-only SQL.
import json, os, random, sys
import psycopg
from psycopg.rows import dict_row
sys.path.insert(0, ".")
from pathlib import Path
from brain.intake import gate
from brain.extract import flat, relations as rel
from brain import contradictions as con, process_pass as pp
P = Path("brain/prompts")
OUT = sys.argv[1]; N = 10
random.seed(7)
c = psycopg.connect(os.environ["DB"], row_factory=dict_row, autocommit=False)
c.execute("set transaction read only")
q = lambda s, *a: c.execute(s, a).fetchall()
items = []
def add(stage, i, prompt, json_mode=True, extra=None):
    items.append({"stage": stage, "id": f"{stage}-{i}", "prompt": prompt, "json": json_mode, **(extra or {})})

# 1 intake_gate: threads already gated by gpt-6-luna (mix kept/dropped)
th = q("(select * from cmap.intake_thread where gate_model='openai/gpt-6-luna' and verdict='kept' order by random() limit 6) union all (select * from cmap.intake_thread where gate_model='openai/gpt-6-luna' and verdict='dropped' order by random() limit 4)")
for i, t in enumerate(th):
    its = q("select body_text, raw, author_ref from cmap.intake_item where origin=%s and thread_key=%s and drop_reason is null order by sent_at limit 40", t["origin"], t["thread_key"])
    hdr = gate.thread_metadata_header(t["origin"], t["title"], its)
    msgs = [x["body_text"] or "" for x in its]
    sl = gate.gate_slices(msgs)
    add("intake_gate", i, gate.build_gate_prompt(hdr, sl), extra={"prod_verdict": t["verdict"], "snap_state": json.dumps(hdr)+"\n\n"+"\n\n---\n\n".join(sl)[:60000]})

# 2 flat: random document/message chunks
ch = q("select c.id, c.text from cmap.chunk c join cmap.source s on s.id=c.source_id where length(c.text) between 400 and 6000 order by random() limit %s", N)
tmpl = flat.load_flat_prompt()
for i, r in enumerate(ch): add("flat", i, tmpl.replace("{{chunk_text}}", r["text"]))

# 3/4 relations (document) and relations_messages (email/chat)
def rel_items(stage, where, builder):
    rows = q(f"select c.id, c.text from cmap.chunk c join cmap.source s on s.id=c.source_id where {where} and length(c.text) between 500 and 6000 and (select count(*) from cmap.mention m where m.chunk_id=c.id) between 3 and 25 order by random() limit %s", N)
    for i, r in enumerate(rows):
        ms = q("select id, entity_type, surface_name, normalized_name from cmap.mention where chunk_id=%s", r["id"])
        known = [rel.KnownMention(key=f"m{j+1}", mention_id=str(m["id"]), entity_type=m["entity_type"], name=m["surface_name"], normalized_name=m["normalized_name"] or "") for j, m in enumerate(ms)]
        add(stage, i, builder(r["text"], known, ""))
rel_items("relations", "coalesce(s.origin,'') not in ('email','teams_chat')", rel.build_prompt)
rel_items("relations_messages", "s.origin in ('email','teams_chat')", rel.build_message_prompt)

# 5 resolve_judge: mentions with decisions, up to 5 candidates
jt = (P/"resolve_judge.md").read_text()
ms = q("select m.id, m.surface_name, m.entity_type, m.quote, s.title from cmap.mention m join cmap.chunk c on c.id=m.chunk_id join cmap.source s on s.id=c.source_id where m.id in (select mention_id from cmap.resolve_decision group by mention_id having count(*) between 2 and 5 order by random() limit %s)", N)
for i, m in enumerate(ms):
    cands = q("select e.id, e.canonical_name, e.description from cmap.resolve_decision d join cmap.entity e on e.id=d.candidate_entity_id where d.mention_id=%s", m["id"])
    cj = []
    for e in cands:
        qs = [x["quote"] for x in q("select quote from cmap.mention where entity_id=%s and quote is not null limit 3", e["id"])]
        cj.append({"id": str(e["id"]), "canonical_name": e["canonical_name"], "description": e["description"] or "", "sample_quotes": qs})
    mj = json.dumps({"name": m["surface_name"], "type": m["entity_type"], "quote": m["quote"], "source_title": m["title"]}, ensure_ascii=False)
    add("resolve", i, jt.replace("{{mention_json}}", mj).replace("{{candidates_json}}", json.dumps(cj, ensure_ascii=False)))

# 6 contradictions: stored pairs
pairs = q("select relation_a, relation_b from cmap.contradiction order by random() limit %s", N)
def relrow(rid):
    return q("select r.rel_type, r.stance, r.description, r.quote, s.title source_title, s.effective_date from cmap.relation r join cmap.chunk c on c.id=r.chunk_id join cmap.source s on s.id=c.source_id where r.id=%s", rid)[0]
for i, p in enumerate(pairs): add("contradictions", i, con.build_prompt(relrow(p["relation_a"]), relrow(p["relation_b"])))

# 7 process_pass: document sources with relations
srcs = q("select s.id, s.title from cmap.source s where exists (select 1 from cmap.chunk c join cmap.relation r on r.chunk_id=c.id where c.source_id=s.id) order by random() limit %s", N)
for i, s in enumerate(srcs):
    chs = q("select id, text from cmap.chunk where source_id=%s order by ordinal limit 12", s["id"])
    outline = "\n".join(f"[{j+1}] {x['text'][:1500]}" for j, x in enumerate(chs))
    ids = [x["id"] for x in chs]
    ms = q("select id, entity_type, surface_name from cmap.mention where chunk_id = any(%s) limit 60", ids)
    rs = q("select id, rel_type, description, quote from cmap.relation where chunk_id = any(%s) limit 60", ids)
    ents = [{"key": f"m{j+1}", "type": m["entity_type"], "name": m["surface_name"]} for j, m in enumerate(ms)]
    ev = [{"key": f"r{j+1}", "rel_type": r["rel_type"], "description": r["description"], "quote": r["quote"]} for j, r in enumerate(rs)] + [{"key": e["key"], "mention": e["name"]} for e in ents]
    add("process", i, pp.build_prompt(s["title"] or "", outline, json.dumps(ents, ensure_ascii=False), json.dumps(ev, ensure_ascii=False)))

# 8 community reports: rebuild context from entities + relations
rt = (P/"community_report.md").read_text()
coms = q("select id, title, entity_ids, report_md from cmap.community where level=0 and array_length(entity_ids,1) between 5 and 60 order by random() limit %s", N)
for i, cm in enumerate(coms):
    es = q("select canonical_name, entity_type, description from cmap.entity where id = any(%s)", cm["entity_ids"])
    rs = q("select r.rel_type, r.description, r.quote from cmap.relation r join cmap.mention a on a.id=r.from_mention_id where a.entity_id = any(%s) limit 80", cm["entity_ids"])
    ctx = "ENTITIES:\n" + "\n".join(f"- {e['canonical_name']} ({e['entity_type']}): {e['description'] or ''}" for e in es) + "\nRELATIONSHIPS:\n" + "\n".join(f"- [{r['rel_type']}] {r['description']} \"{r['quote'] or ''}\"" for r in rs)
    add("reports", i, rt.replace("{{scope}}", "one area of the company").replace("{{extra_instructions}}", "").replace("{{context}}", ctx))

# 9 recommend: problem findings from community reports
rc = (P/"recommend.md").read_text()
coms = q("select id, title, findings, report_md from cmap.community where findings::text ilike '%%problem%%' order by random() limit %s", N)
for i, cm in enumerate(coms):
    f = next((x for x in (cm["findings"] or []) if isinstance(x, dict) and x.get("kind") == "problem"), (cm["findings"] or [{}])[0])
    ctx = f"FINDING:\n[{f.get('kind')}] {f.get('text')} ({f.get('stance','')})\nAREA REPORT ({cm['title']}):\n{(cm['report_md'] or '')[:8000]}"
    add("recommend", i, rc.replace("{{framing}}", "").replace("{{context}}", ctx).replace("{{existing_problems}}", "none"))

# 10 grade: latest eval run answers
gt = (P/"grade.md").read_text()
run = q("select results from cmap.eval_run order by created_at desc limit 1")
res = run[0]["results"] if run else []
res = res if isinstance(res, list) else list(res.values())
for i, r in enumerate([x for x in res if isinstance(x, dict) and x.get("answer")][:N]):
    pts = r.get("expected_points") or []
    add("grade", i, gt.replace("{{question}}", r.get("question", "")).replace("{{points}}", json.dumps(pts, ensure_ascii=False)).replace("{{answer}}", r["answer"]))
c.rollback()
json.dump(items, open(OUT, "w"))
from collections import Counter; print(Counter(x["stage"] for x in items))
