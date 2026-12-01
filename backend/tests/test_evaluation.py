"""评测从数据集到真实会话的闭环与账号边界。"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from src.api.models.evaluation import EvalDataset
from src.api.models.skill import Skill, SkillRevision
from src.api.routes import evaluation as routes
from src.api.schemas.agent_scenario import ScenarioPayload
from src.api.services import evaluation_service as module
from src.api.services.scenario_service import scenario_service

pytest_plugins = ("test_session_switch",)


@pytest.mark.asyncio
async def test_dataset_run_snapshots_published_version_and_owner(env, monkeypatch):
    monkeypatch.setattr(module, "SessionFactory", env["sessions"])
    owner = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="admin")))
    stranger = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="other")))
    case = routes.EvalCaseInput(input="分析需求", expectedOutcome="解释关键风险", mustContain=["分析"])
    async with env["sessions"]() as db:
        dataset = (
            await routes.create_dataset(routes.DatasetInput(name="需求评审", cases=[case]), owner, db)
        ).data
        with pytest.raises(HTTPException) as forbidden:
            await routes.get_run(1, stranger, db)
        assert forbidden.value.status_code == 404
        with pytest.raises(HTTPException) as hidden:
            await routes.update_dataset(
                dataset["id"], routes.DatasetInput(name="改名", cases=[case]), stranger, db
            )
        assert hidden.value.status_code == 404
        scenario = await scenario_service.row(db, env["scenario"]["id"])
        scenario.status = "published"
        scenario.published_version = 1
        await db.commit()
        await scenario_service.update(
            db, "admin", scenario.id, ScenarioPayload(name="草稿", prompt_template="新草稿")
        )

    async def judge(*args, **kwargs):
        return [
            {
                "key": "task",
                "name": "任务达成",
                "score": 1.0,
                "threshold": 0.7,
                "passed": True,
                "reason": "说明了风险",
            }
        ]

    monkeypatch.setattr(module, "require_judge", lambda: judge)
    service = module.EvalService()
    started = await service.start(
        dataset["id"], "scenario", env["scenario"]["id"], env["models"]["chat"]["id"], None, "admin"
    )
    await service.tasks[started["id"]]
    async with env["sessions"]() as db:
        result = (await routes.get_run(started["id"], owner, db)).data
        assert result["scenarioVersion"] == 1
        assert result["status"] == "completed"
        assert result["results"][0]["status"] == "passed"
        assert result["results"][0]["metrics"][0]["key"] == "task"
        assert result["results"][0]["sessionId"]
        assert (await db.get(EvalDataset, dataset["id"])).cases[0]["input"] == "分析需求"
        changed = routes.DatasetInput(
            name="新数据", cases=[routes.EvalCaseInput(input="另一条", mustNotContain=["机密"])]
        )
        await routes.update_dataset(dataset["id"], changed, owner, db)
        assert (await routes.get_run(started["id"], owner, db)).data["cases"][0]["input"] == "分析需求"
        with pytest.raises(HTTPException) as hidden:
            await routes.get_run(started["id"], stranger, db)
        assert hidden.value.status_code == 404


@pytest.mark.asyncio
async def test_skill_eval_uses_published_revision_in_isolated_session(env, monkeypatch):
    monkeypatch.setattr(module, "SessionFactory", env["sessions"])
    async with env["sessions"]() as db:
        skill = Skill(name="分析 Skill", description="分析任务", space_id=1, status="published")
        db.add(skill)
        await db.flush()
        revision = SkillRevision(
            skill_id=skill.id,
            revision=1,
            published_version=1,
            content="---\nname: analysis-skill\ndescription: analysis\n---\n\n请分析需求风险。",
            content_hash="hash",
            reference_files=[],
        )
        db.add(revision)
        await db.flush()
        skill.published_revision_id = revision.id
        db.add(
            EvalDataset(
                owner_id="admin",
                name="基础案例",
                cases=[
                    {
                        "input": "分析需求",
                        "expectedOutcome": "风险",
                        "mustContain": [],
                        "mustNotContain": [],
                        "expectedTools": [],
                    }
                ],
            )
        )
        await db.commit()
        skill_id, revision_id = skill.id, revision.id

    async def judge(*args, **kwargs):
        return [
            {
                "key": "task",
                "name": "任务达成",
                "score": 0.8,
                "threshold": 0.7,
                "passed": True,
                "reason": "已完成",
            }
        ]

    monkeypatch.setattr(module, "require_judge", lambda: judge)
    service = module.EvalService()
    started = await service.start(1, "skill", skill_id, env["models"]["chat"]["id"], None, "admin", 1)
    await service.tasks[started["id"]]
    async with env["sessions"]() as db:
        run = await service.run(db, started["id"], "admin")
        assert run.skill_revision_id == revision_id
        assert run.scenario_id == 0
        assert run.results[0]["status"] == "passed"
        from src.api.models.agent_session import AgentSession

        session = await db.get(AgentSession, run.results[0]["sessionId"])
        assert session.bundle_snapshot["meta"]["skills"][0]["revisionId"] == revision_id
        assert session.bundle_snapshot["meta"]["mcpServers"] == []
        assert env["runner"].created_caps[0]["skills"][0]["revisionId"] == revision_id
        with pytest.raises(HTTPException):
            await service.start(1, "skill", skill_id, None, None, "another", 1)


@pytest.mark.asyncio
async def test_deepeval_scores_expectation_relevancy_and_tools(monkeypatch):
    async def fake_model(self, prompt, schema=None):
        values = {
            key: (
                ["核对任务"]
                if key == "steps"
                else ["回答相关"]
                if key == "statements"
                else []
                if key == "verdicts"
                else 10
                if key == "score"
                else "符合预期"
            )
            for key in schema.model_fields
        }
        return schema.model_construct(**values)

    deepeval_judge = pytest.importorskip("src.api.services.deepeval_judge")
    monkeypatch.setattr(deepeval_judge.ForgeJudge, "a_generate", fake_model)
    scores = await deepeval_judge.judge_case(
        {"input": "分析需求", "expectedOutcome": "给出风险", "expectedTools": ["read"]},
        "给出需求风险",
        2,
        ["read"],
    )
    assert [item["key"] for item in scores] == ["task", "relevancy", "tools"]
    assert all(item["passed"] for item in scores)


def test_missing_deepeval_does_not_break_api_import(monkeypatch):
    import builtins

    original_import = builtins.__import__

    def missing_judge(name, *args, **kwargs):
        if name == "deepeval_judge" and kwargs.get("level", args[4] if len(args) > 4 else 0) == 1:
            raise ModuleNotFoundError("No module named 'deepeval'")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", missing_judge)
    with pytest.raises(HTTPException) as error:
        module.require_judge()
    assert error.value.status_code == 503
    assert "pip install" in error.value.detail
