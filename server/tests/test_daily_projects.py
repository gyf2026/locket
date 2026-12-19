from datetime import timedelta

import pytest

from locket_server.context.organizer import ContextOrganizer
from locket_server.context.project_review import JOB, review_daily
from locket_server.context.review import decide_project, review_queue, suggest_project
from locket_server.llm import LLMError
from test_context_organizer import A, NOW, FakeChat, svc  # noqa: F401


def create(svc, name):
    with svc.store._tx() as c:
        return svc.repo.create_entity(c, kind="project", name=name, now=NOW)


def report(svc, pid, workspace, text, **kwargs):
    return svc.report(A, items=[dict(type="progress", statement=text,
                                     topic_key="stage:" + text, entities=[{"kind": "project", "id": pid}])],
                      workspace_path=workspace, device_id="device", **kwargs)


def test_daily_merge_receipt_and_undo(svc):
    a, b = create(svc, "River"), create(svc, "River Desktop")
    x, y = report(svc, a, "/one", "交付导出"), report(svc, b, "/two", "继续导出测试")
    chat = FakeChat({"merges":[dict(keep=a, drop=b, materials=[x["material_id"], y["material_id"]],
                                     reason="同一交付")],"splits":[]})
    org = ContextOrganizer(svc, chat)
    review_daily(org, NOW - timedelta(hours=10))
    assert not chat.calls
    review_daily(org, NOW)
    review_daily(org, NOW)
    assert len(chat.calls) == 1 and "/two" not in str(chat.calls)
    assert svc.repo.entity(b)["id"] == a
    assert not review_queue(svc, org.principal)["projects"]
    followup = report(svc, b, "/two", "导出已发布")
    assert followup["project_id"] == a and followup["previous_project_id"] == b
    assert followup["organize"] == "done"
    review = svc.repo.one("SELECT * FROM ctx_project_reviews WHERE status='merged'")
    decide_project(svc, org.principal, review["id"], "undo")
    assert svc.repo.entity(b)["id"] == b
    assert svc.repo.one("SELECT project_id FROM ctx_material_projects WHERE material_id=?", (y["material_id"],))[0] == b
    review_daily(org, NOW + timedelta(days=1))
    assert svc.repo.entity(b)["id"] == b


def test_split_keeps_raw_and_redirects_only_moved_workspace(svc):
    parent = create(svc, "River")
    left = report(svc, parent, "/one", "导出文件")
    right = report(svc, parent, "/two", "编写校园课程", session_id="two")
    mid = right["material_id"]
    body = svc.repo.material(mid)["body"]
    chat = FakeChat({"merges":[],"splits":[dict(parent=parent,name="校园课程",materials=[mid],reason="独立交付")]})
    org = ContextOrganizer(svc,chat)
    review_daily(org,NOW)
    child = svc.repo.one("SELECT child FROM ctx_project_splits")[0]
    assert svc.repo.material(mid)["body"] == body
    assert svc.repo.fact_entity_ids(left["items"][0]["fact_id"]) == [parent]
    assert svc.repo.fact_entity_ids(right["items"][0]["fact_id"]) == [child]
    moved = report(svc,parent,"/two","课程已提交")
    assert moved["project_id"] == child and moved["previous_project_id"] == parent
    assert svc.repo.fact_entity_ids(moved["items"][0]["fact_id"]) == [child]
    assert report(svc,parent,"/one","导出文件完成")["project_id"] == parent
    turn = svc.report(A, report_kind="conversation", session_id="two", entity_id=parent,
                      turn={"source":"original","user":"课程还需要核对"})
    assert turn["project_id"] == child and turn["previous_project_id"] == parent
    assert not svc.store._query("PRAGMA foreign_key_check")


@pytest.mark.parametrize("blocked", ["scoped","rejected","unknown","edited","private"])
def test_invalid_or_protected_daily_operations(svc,blocked):
    a, b = create(svc, "One"), create(svc, "Two")
    x, y = report(svc, a, "/one", "第一份资料"), report(svc, b, "/two", "第二份资料")
    mids = [x["material_id"],y["material_id"]]
    if blocked == "scoped":
        svc.store.add_token("reader", ["work:read"], projects={str(a):"read"})
    if blocked == "private":
        with svc.store._tx() as c:
            c.execute("UPDATE ctx_facts SET sensitivity='sensitive' WHERE id=?", (x["items"][0]["fact_id"],))
    if blocked == "unknown":
        mids.append(123456)
    if blocked == "rejected":
        with svc.store._tx() as c:
            c.execute("INSERT INTO ctx_project_reviews(keep_id,drop_id,status,reason,created_at) VALUES(?,?,'rejected','no','now')",(b,a))
            suggest_project(c,a,b,"相同交付",NOW)
    class Model(FakeChat):
        def chat(self,messages):
            if blocked == "edited":
                with svc.store._tx() as c:
                    c.execute("UPDATE ctx_facts SET statement='已变更' WHERE id=?", (x["items"][0]["fact_id"],))
            return super().chat(messages)
    chat = Model({"merges":[dict(keep=a,drop=b,materials=mids,reason="同一交付")],"splits":[]})
    org = ContextOrganizer(svc, chat)
    review_daily(org,NOW)
    if blocked in ("private","scoped"):
        assert "第一份资料" not in str(chat.calls)
    assert svc.repo.entity(b)["id"] == b
    assert not review_queue(svc,org.principal)["projects"]


def test_name_similarity_alone_never_prompts(svc):
    create(svc, "Cloud Atlas")
    svc.report(A, text="Cloud Atlas V2 单独交付")
    org = ContextOrganizer(svc, FakeChat({"items":[{"type":"goal","statement":"单独交付",
        "entities":[{"kind":"project","name":"Cloud Atlas V2"}]}]}))
    assert org.run_once()["organized"] == 1
    assert not svc.repo.q("SELECT * FROM ctx_project_reviews")


@pytest.mark.parametrize("action", ["existing", "defer", "invalid"])
def test_model_decides_before_creating_another_project(svc,action):
    pid = create(svc,"River")
    item = dict(type="progress",statement="完成导出测试",entities=[dict(kind="project",name="临时工作目录")])
    result = svc.report(A,items=[item],workspace_path="/one",device_id="one")
    chat = FakeChat({"items":[dict(item, snippet=item["statement"], project_action=action if action!="invalid" else "existing",
                                entities=[dict(kind="project",id=pid if action!="invalid" else 123456)])]})
    org = ContextOrganizer(svc,chat)
    assert org.run_once()["organized"] == 1
    assert len(svc.repo.q("SELECT * FROM ctx_entities WHERE kind='project'"))==1
    row = svc.repo.one("SELECT project_id FROM ctx_material_projects WHERE material_id=?", (result["material_id"],))
    assert row[0] == (pid if action=="existing" else None)
    assert not review_queue(svc,org.principal)["projects"]


def test_failed_gateway_once_per_day_across_restarts(svc):
    pid = create(svc, "River")
    report(svc, pid, "/one", "已交付")
    chat = FakeChat(LLMError("POST /chat/completions 返回 HTTP 503"))
    with pytest.raises(LLMError):
        review_daily(ContextOrganizer(svc, chat), NOW)
    review_daily(ContextOrganizer(svc, chat), NOW)
    assert len(chat.calls) == 1 and svc.store.get_job(JOB).cursor
    chat.payload = {"merges": [], "splits": []}
    review_daily(ContextOrganizer(svc, chat), NOW + timedelta(days=1))
    assert len(chat.calls) == 2


@pytest.mark.asyncio
async def test_shared_workspace_mcp_receipt(svc):
    from test_context_mcp import call, payload

    parent = create(svc, "River")
    report(svc, parent, "/shared", "导出文件", session_id="mixed")
    moved = report(svc, parent, "/shared", "课程", session_id="mixed")
    chat = FakeChat({"merges": [], "splits": [
        dict(parent=parent, name="校园课程", materials=[moved["material_id"]], reason="独立交付")
    ]})
    review_daily(ContextOrganizer(svc, chat), NOW)
    child = svc.repo.one("SELECT child FROM ctx_project_splits")[0]
    turn = svc.report(A, report_kind="conversation", session_id="mixed", entity_id=parent,
                      turn={"source": "original", "user": "继续整理"})
    assert turn.get("previous_project_id") is None
    item = dict(type="progress", statement="已交付课程", topic_key="stage:课程",
                entities=[{"kind": "project", "id": parent}])
    args = dict(workspace_path="/shared", device_id="device", items=[item])
    receipt = payload(await call(svc.store, A, "report", args))
    assert receipt["previous_project_id"] == parent and receipt["project_id"] == child
    item["entities"][0]["id"] = child
    item["statement"] = "已验收课程"
    receipt = payload(await call(svc.store, A, "report", args))
    assert "previous_project_id" not in receipt and receipt["project_id"] == child


def test_branch_guidance_in_both_model_requests(svc):
    pid = create(svc, "River")
    report(svc, pid, "/main", "主线导出")
    r = svc.report(A, items=[dict(type="progress", statement="River 功能分支已验证导出",
                                   entities=[dict(kind="project", name="River 测试目录")])],
                   workspace_path="/test", device_id="device")
    chat = FakeChat({"items": [dict(type="progress", statement="已验证导出", snippet="功能分支已验证导出",
                                    project_action="existing", entities=[dict(kind="project", id=pid)])]})
    org = ContextOrganizer(svc, chat)
    assert org.run_once()["organized"] == 1
    assert "分支" in chat.calls[0][0]["content"] and "共用项目 ID" in chat.calls[0][0]["content"]
    chat.payload = {"merges": [], "splits": []}
    review_daily(org, NOW)
    assert len(chat.calls) == 2
    assert "分支" in chat.calls[1][0]["content"] and "共用项目 ID" in chat.calls[1][0]["content"]
    assert svc.repo.one("SELECT project_id FROM ctx_material_projects WHERE material_id=?", (r["material_id"],))[0] == pid
    assert len(svc.repo.q("SELECT id FROM ctx_entities WHERE kind='project'")) == 1
