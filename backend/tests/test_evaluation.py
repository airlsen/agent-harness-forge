"""评测从数据集到真实会话的闭环与账号边界。"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from src.api.models.evaluation import EvalDataset
from src.api.routes import evaluation as routes
from src.api.schemas.agent_scenario import ScenarioPayload
from src.api.services import evaluation_service as module
from src.api.services.scenario_service import scenario_service
from test_session_switch import env, fake_crypto  # noqa: F401


@pytest.mark.asyncio
async def test_dataset_run_snapshots_published_version_and_owner(env, monkeypatch):
    monkeypatch.setattr(module, "SessionFactory", env["sessions"])
    owner = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="admin")))
    stranger = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id="other")))
    case = routes.EvalCaseInput(input="分析需求", expectedOutcome="解释关键风险", mustContain=["分析"])
    async with env["sessions"]() as db:
        dataset = (await routes.create_dataset(
            routes.DatasetInput(name="需求评审", cases=[case]), owner, db
        )).data
        with pytest.raises(HTTPException) as forbidden:
            await routes.get_run(1, stranger, db)
        assert forbidden.value.status_code == 404
        with pytest.raises(HTTPException) as hidden:
            await routes.update_dataset(dataset["id"], routes.DatasetInput(name="改名", cases=[case]), stranger, db)
        assert hidden.value.status_code == 404
        scenario = await scenario_service.row(db, env["scenario"]["id"])
        scenario.status = "published"
        scenario.published_version = 1
        await db.commit()
        await scenario_service.update(
            db, "admin", scenario.id, ScenarioPayload(name="草稿", prompt_template="新草稿")
        )

    async def judge(*args, **kwargs):
        return {"passed": True, "reason": "说明了风险"}, None
    monkeypatch.setattr(module, "complete_json", judge)
    service = module.EvalService()
    started = await service.start(dataset["id"], env["scenario"]["id"], env["models"]["chat"]["id"], "admin")
    await service.tasks[started["id"]]
    async with env["sessions"]() as db:
        result = (await routes.get_run(started["id"], owner, db)).data
        assert result["scenarioVersion"] == 1
        assert result["status"] == "completed"
        assert result["results"][0]["status"] == "passed"
        assert result["results"][0]["sessionId"]
        assert (await db.get(EvalDataset, dataset["id"])).cases[0]["input"] == "分析需求"
        changed = routes.DatasetInput(name="新数据", cases=[
            routes.EvalCaseInput(input="另一条", mustNotContain=["机密"])
        ])
        await routes.update_dataset(dataset["id"], changed, owner, db)
        assert (await routes.get_run(started["id"], owner, db)).data["cases"][0]["input"] == "分析需求"
        with pytest.raises(HTTPException) as hidden:
            await routes.get_run(started["id"], stranger, db)
        assert hidden.value.status_code == 404
