"""Skill / 场景评测：真实 DSH 会话执行，DeepEval 评判并关联会话轨迹。"""

import asyncio
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import select
from .scenario_service import scenario_service, iso
from .session_service import session_service
from .settings_service import resolve_session_connection
from .space_service import is_visible
from ..core.database import SessionFactory
from ..models.evaluation import EvalDataset, EvalRun
from ..models.approval_ticket import ApprovalTicket
from ..models.skill import Skill, SkillRevision

MAX_CASES = 30
CASE_TIMEOUT = 180


def require_judge():
    """仅运行评测时加载 DeepEval；缺少可选运行依赖不影响其他 API 启动。"""
    try:
        from .deepeval_judge import judge_case
    except (ImportError, TypeError) as exc:
        raise HTTPException(
            503,
            "DeepEval 未安装或版本不兼容。请在项目根目录使用当前虚拟环境执行：python -m pip install -e ./backend",
        ) from exc
    return judge_case


def dataset_view(row):
    return {
        "id": row.id,
        "name": row.name,
        "cases": row.cases,
        "createdAt": iso(row.created_at),
        "updatedAt": iso(row.updated_at),
    }


def run_view(row):
    results = row.results or []
    return {
        "id": row.id,
        "datasetId": row.dataset_id,
        "datasetName": row.dataset_name,
        "scenarioId": row.scenario_id,
        "scenarioName": row.scenario_name,
        "scenarioVersion": row.scenario_version,
        "targetType": row.target_type or "scenario",
        "targetId": row.skill_id if row.target_type == "skill" else row.scenario_id,
        "targetName": row.scenario_name,
        "targetVersion": row.scenario_version,
        "skillRevisionId": row.skill_revision_id,
        "modelId": row.model_id,
        "judgeModelId": row.judge_model_id,
        "status": row.status,
        "cases": row.cases,
        "results": results,
        "passed": sum(item.get("status") == "passed" for item in results),
        "failed": sum(item.get("status") == "failed" for item in results),
        "errors": sum(item.get("status") in ("error", "blocked") for item in results),
        "total": len(row.cases),
        "createdAt": iso(row.created_at),
        "finishedAt": iso(row.finished_at),
    }


def checks(case: dict, answer: str) -> list[str]:
    """确定性断言：必要内容不得缺失，禁止内容不得出现。"""
    missing = [word for word in case.get("mustContain", []) if word.casefold() not in answer.casefold()]
    forbidden = [word for word in case.get("mustNotContain", []) if word.casefold() in answer.casefold()]
    return [*(f"缺少：{word}" for word in missing), *(f"包含禁止内容：{word}" for word in forbidden)]


class EvalService:
    def __init__(self):
        self.tasks: dict[int, asyncio.Task] = {}

    async def dataset(self, db, dataset_id: int, owner: str):
        row = await db.get(EvalDataset, dataset_id)
        if not row or row.owner_id != owner:
            raise HTTPException(404, "数据集不存在")
        return row

    async def run(self, db, run_id: int, owner: str):
        row = await db.get(EvalRun, run_id)
        if not row or row.owner_id != owner:
            raise HTTPException(404, "评测不存在")
        return row

    async def start(
        self,
        dataset_id: int,
        target_type: str,
        target_id: int,
        model_id: int | None,
        judge_model_id: int | None,
        owner: str,
        space_id: int | None = None,
    ):
        require_judge()  # 先检查依赖，避免创建会立即失败的评测批次。
        async with SessionFactory() as db:
            dataset = await self.dataset(db, dataset_id, owner)
            skill_id = skill_revision_id = None
            if target_type == "skill":
                skill = await db.get(Skill, target_id)
                if not skill or not is_visible(skill.space_id, space_id):
                    raise HTTPException(404, "Skill 不存在")
                if not skill.published_revision_id:
                    raise HTTPException(409, "请选择已发布 Skill")
                revision = await db.get(SkillRevision, skill.published_revision_id)
                if not revision:
                    raise HTTPException(409, "Skill 发布版本不存在")
                skill_id, skill_revision_id = skill.id, revision.id
                target_name, target_version, scenario_id = skill.name, revision.published_version, 0
            else:
                scenario = await scenario_service.row(db, target_id)
                if not is_visible(scenario.space_id, space_id):
                    raise HTTPException(404, "场景不存在")
                if scenario.status not in ("published", "template") and not scenario.published_version:
                    raise HTTPException(409, "请选择已发布场景；草稿请先在场景页试运行并发布")
                target_name = scenario.name
                target_version = scenario.published_version or scenario.current_version
                scenario_id = scenario.id
            if await db.scalar(
                select(EvalRun.id).where(EvalRun.owner_id == owner, EvalRun.status == "running").limit(1)
            ):
                raise HTTPException(409, "已有评测在运行，请等待完成后再发起")
            model = await resolve_session_connection(db, model_id)
            judge = await resolve_session_connection(db, judge_model_id)
            row = EvalRun(
                owner_id=owner,
                dataset_id=dataset.id,
                dataset_name=dataset.name,
                scenario_id=scenario_id,
                scenario_name=target_name,
                scenario_version=target_version,
                target_type=target_type,
                skill_id=skill_id,
                skill_revision_id=skill_revision_id,
                model_id=model["id"],
                judge_model_id=judge["id"],
                cases=[dict(case) for case in dataset.cases],
                results=[{"status": "queued"} for _ in dataset.cases],
            )
            db.add(row)
            await db.commit()
            await db.refresh(row)
            result = run_view(row)
        task = asyncio.create_task(self.execute(row.id, space_id=space_id))
        self.tasks[row.id] = task
        task.add_done_callback(lambda _: self.tasks.pop(row.id, None))
        return result

    async def save_result(self, run_id: int, index: int, result: dict):
        async with SessionFactory() as db:
            row = await db.get(EvalRun, run_id)
            if row.status != "running":
                return
            results = list(row.results)
            results[index] = result
            row.results = results
            await db.commit()

    async def execute_case(self, run: dict, case: dict, space_id: int | None = None) -> dict:
        session_id = None
        try:
            if run["targetType"] == "skill":
                created = await session_service.create_skill_eval(
                    run["skillId"],
                    run["skillRevisionId"],
                    user_id=run["ownerId"],
                    model_id=run["modelId"],
                    space_id=space_id,
                )
            else:
                created = await session_service.create(
                    run["scenarioId"],
                    user_id=run["ownerId"],
                    model_id=run["modelId"],
                    is_test=True,
                    scenario_version=run["scenarioVersion"],
                    space_id=space_id,
                )
            session_id = created["id"]
            if created["scenarioVersion"] != run["scenarioVersion"]:
                return {
                    "status": "error",
                    "sessionId": session_id,
                    "reason": "场景版本在评测过程中变化，请重新发起评测",
                }
            await session_service.start(session_id, case["input"])
            task = session_service.tasks.get(session_id)
            if task:
                for _ in range(CASE_TIMEOUT):
                    if task.done():
                        await task
                        break
                    async with SessionFactory() as db:
                        pending = await db.scalar(
                            select(ApprovalTicket.id)
                            .where(
                                ApprovalTicket.session_id == session_id, ApprovalTicket.status == "pending"
                            )
                            .limit(1)
                        )
                    if pending:
                        await session_service.interrupt(session_id)
                        return {
                            "status": "blocked",
                            "sessionId": session_id,
                            "reason": "执行需要人工确认或回答；评测不会自动代替用户操作",
                        }
                    await asyncio.sleep(1)
                else:
                    await session_service.interrupt(session_id)
                    return {"status": "error", "sessionId": session_id, "reason": "单条案例执行超时"}
            detail = await session_service.detail(session_id)
            answer = "\n".join(
                str(message["content"])
                for message in detail["messages"]
                if message["role"] == "assistant" and not message.get("meta", {}).get("partial")
            ).strip()
            if detail["status"] != "idle" or not answer:
                return {
                    "status": "error",
                    "sessionId": session_id,
                    "answer": answer[:8000],
                    "reason": "执行失败或没有完整回复",
                }
            problems = checks(case, answer)
            try:
                tools = [
                    message.get("meta", {}).get("tool")
                    for message in detail["messages"]
                    if message["role"] == "tool" and message.get("meta", {}).get("tool")
                ]
                scores = await require_judge()(case, answer, run["judgeModelId"] or run["modelId"], tools)
            except Exception as exc:
                return {
                    "status": "error",
                    "sessionId": session_id,
                    "answer": answer[:8000],
                    "reason": "DeepEval 评判失败：" + str(exc)[:160],
                }
            primary = next((score for score in scores if score["key"] == "task"), None)
            if primary and not primary["passed"]:
                problems.append(primary["reason"] or "未达到预期结果")
            tool_score = next((score for score in scores if score["key"] == "tools"), None)
            if tool_score and not tool_score["passed"]:
                problems.append(tool_score["reason"] or "工具调用不符合预期")
            return {
                "status": "failed" if problems else "passed",
                "sessionId": session_id,
                "answer": answer[:8000],
                "reason": "；".join(problems) if problems else "预期与检查规则通过",
                "metrics": scores,
                "tokensIn": detail.get("tokensIn", 0),
                "tokensOut": detail.get("tokensOut", 0),
            }
        except Exception as exc:
            return {
                "status": "error",
                "sessionId": session_id,
                "reason": str(getattr(exc, "detail", exc))[:250],
            }

    async def execute(self, run_id: int, space_id: int | None = None):
        try:
            async with SessionFactory() as db:
                row = await db.get(EvalRun, run_id)
                run = {**run_view(row), "ownerId": row.owner_id, "skillId": row.skill_id}
            for index, case in enumerate(run["cases"]):
                await self.save_result(run_id, index, {"status": "running"})
                result = await self.execute_case(run, case, space_id)
                await self.save_result(run_id, index, result)
            async with SessionFactory() as db:
                row = await db.get(EvalRun, run_id)
                row.status = "completed"
                row.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
                await db.commit()
        except Exception:
            # 若控制面重启，启动时会把尚未结算的批次标记为 interrupted。
            async with SessionFactory() as db:
                row = await db.get(EvalRun, run_id)
                if row and row.status == "running":
                    row.status = "interrupted"
                    row.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    await db.commit()

    async def reconcile(self):
        async with SessionFactory() as db:
            for row in (await db.scalars(select(EvalRun).where(EvalRun.status == "running"))).all():
                row.status = "interrupted"
                row.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
            await db.commit()


eval_service = EvalService()
