"""评测数据集和批次。案例与运行结果保存快照，避免编辑数据集影响历史报告。"""

from datetime import datetime
from sqlalchemy import JSON, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column
from ..core.database import Base


class EvalDataset(Base):
    __tablename__ = "eval_dataset"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(128))
    cases: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class EvalRun(Base):
    __tablename__ = "eval_run"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    dataset_id: Mapped[int] = mapped_column(Integer, index=True)
    dataset_name: Mapped[str] = mapped_column(String(128))
    scenario_id: Mapped[int] = mapped_column(Integer, index=True)
    scenario_name: Mapped[str] = mapped_column(String(128))
    scenario_version: Mapped[int] = mapped_column(Integer)
    target_type: Mapped[str] = mapped_column(String(16), default="scenario", server_default="scenario")
    skill_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    skill_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    judge_model_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="running", index=True)
    cases: Mapped[list] = mapped_column(JSON)
    results: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
