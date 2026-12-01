"""评测 API：数据集和运行记录按创建账号隔离。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from typing import Literal
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..core.database import get_session
from ..models.evaluation import EvalDataset, EvalRun
from ..services.evaluation_service import eval_service, dataset_view, run_view, MAX_CASES
from ..utils.response import ResponseUtil
from ..services.space_service import current_space

router = APIRouter()


class EvalCaseInput(BaseModel):
    input: str = Field(min_length=1, max_length=12000)
    expectedOutcome: str = Field(default="", max_length=4000)
    mustContain: list[str] = Field(default_factory=list, max_length=12)
    mustNotContain: list[str] = Field(default_factory=list, max_length=12)
    expectedTools: list[str] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def validate_case(self):
        self.input = self.input.strip()
        self.expectedOutcome = self.expectedOutcome.strip()
        self.mustContain = [item.strip() for item in self.mustContain if item.strip()]
        self.mustNotContain = [item.strip() for item in self.mustNotContain if item.strip()]
        self.expectedTools = [item.strip() for item in self.expectedTools if item.strip()]
        if not self.input or not (
            self.expectedOutcome or self.mustContain or self.mustNotContain or self.expectedTools
        ):
            raise ValueError("每条案例都需要任务及至少一项预期结果或检查规则")
        if any(len(item) > 100 for item in [*self.mustContain, *self.mustNotContain, *self.expectedTools]):
            raise ValueError("检查词不能超过 100 字")
        return self


class DatasetInput(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    cases: list[EvalCaseInput] = Field(min_length=1, max_length=MAX_CASES)


class StartInput(BaseModel):
    datasetId: int = Field(gt=0)
    targetType: Literal["scenario", "skill"] = "scenario"
    targetId: int | None = Field(default=None, gt=0)
    scenarioId: int | None = Field(default=None, gt=0)  # 旧客户端兼容
    modelId: int | None = Field(default=None, gt=0)
    judgeModelId: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def target(self):
        if not (self.targetId or (self.targetType == "scenario" and self.scenarioId)):
            raise ValueError("请选择评测对象")
        return self


@router.get("/datasets")
async def datasets(request: Request, db: AsyncSession = Depends(get_session)):
    rows = (
        await db.scalars(
            select(EvalDataset)
            .where(EvalDataset.owner_id == request.state.user.id)
            .order_by(EvalDataset.id.desc())
        )
    ).all()
    return ResponseUtil.ok({"items": [dataset_view(row) for row in rows]})


@router.post("/datasets")
async def create_dataset(payload: DatasetInput, request: Request, db: AsyncSession = Depends(get_session)):
    name = payload.name.strip()
    if not name:
        raise HTTPException(422, "请输入数据集名称")
    row = EvalDataset(
        owner_id=request.state.user.id, name=name, cases=[case.model_dump() for case in payload.cases]
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return ResponseUtil.ok(dataset_view(row))


@router.put("/datasets/{dataset_id}")
async def update_dataset(
    dataset_id: int, payload: DatasetInput, request: Request, db: AsyncSession = Depends(get_session)
):
    row = await eval_service.dataset(db, dataset_id, request.state.user.id)
    row.name = payload.name.strip()
    row.cases = [case.model_dump() for case in payload.cases]
    await db.commit()
    await db.refresh(row)
    return ResponseUtil.ok(dataset_view(row))


@router.get("/runs")
async def runs(request: Request, db: AsyncSession = Depends(get_session)):
    rows = (
        await db.scalars(
            select(EvalRun)
            .where(EvalRun.owner_id == request.state.user.id)
            .order_by(EvalRun.id.desc())
            .limit(30)
        )
    ).all()
    return ResponseUtil.ok({"items": [run_view(row) for row in rows]})


@router.post("/runs")
async def start_run(payload: StartInput, request: Request, space_id: int | None = Depends(current_space)):
    return ResponseUtil.ok(
        await eval_service.start(
            payload.datasetId,
            payload.targetType,
            payload.targetId or payload.scenarioId,
            payload.modelId,
            payload.judgeModelId,
            request.state.user.id,
            space_id,
        )
    )


@router.get("/runs/{run_id}")
async def get_run(run_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    return ResponseUtil.ok(run_view(await eval_service.run(db, run_id, request.state.user.id)))
